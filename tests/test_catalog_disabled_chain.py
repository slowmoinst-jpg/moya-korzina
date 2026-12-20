"""Отключённая сеть не участвует в работе, но её старые данные остаются."""
from __future__ import annotations

import pytest

from app import chains, config, repo
from app.catalog import checkup, crawlers, link, photos, refresh, store, vprokfind, worker, x5
from app.catalog.model import ChainProduct, CrawlBlocked
from app.db import init_db
from app.models import Product


REAL_LINK_SOON = link.link_soon


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "path", lambda: str(tmp_path / "catalog.db"))
    store.init()


def test_disabled_chain_cannot_be_scheduled_or_crawled(monkeypatch):
    monkeypatch.setattr(config, "get", lambda name, *args: ["vprok", "lenta"]
                        if name == "catalog.chains" else None)
    assert worker.chains() == ["lenta"]
    assert "vprok" not in crawlers.registry()
    with pytest.raises(KeyError):
        crawlers.make("vprok")

    class DisabledCrawler:
        code = "vprok"

        def crawl(self, progress):
            raise AssertionError("отключённую сеть вызвали")

    assert refresh.run_chain(DisabledCrawler())["status"] == "disabled"
    monkeypatch.setattr(worker.places, "points", lambda *_: pytest.fail("подбор точек отключённой сети"))
    assert worker._prepare("vprok") is None


def test_disabled_search_and_photo_job_never_access_the_source(monkeypatch):
    from app.catalog.crawlers.vprok import VprokCrawler

    monkeypatch.setattr(vprokfind.repo, "get_store", lambda *_: pytest.fail("доступ к базе"))
    assert vprokfind.fill(force=True)["blocked"] == "сеть отключена"
    with pytest.raises(CrawlBlocked, match="сеть отключена"):
        vprokfind.Shop().search("молоко")
    assert list(VprokCrawler().crawl()) == []
    monkeypatch.setattr(store, "connect", lambda: pytest.fail("очередь фотографий не должна читаться"))
    assert photos._batch("vprok") == 300


def test_background_link_does_not_start_vprok_search(monkeypatch):
    from app import users

    class InlineThread:
        def __init__(self, *, target, **kwargs):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(link.threading, "Thread", InlineThread)
    monkeypatch.setattr(users, "open_workspace", lambda *_: None)
    monkeypatch.setattr(users, "deactivate", lambda: None)
    monkeypatch.setattr(link, "link_products", lambda **_: None)
    monkeypatch.setattr(vprokfind, "fill", lambda **_: pytest.fail("поиск отключённой сети запущен"))
    monkeypatch.setattr(config, "get", lambda name, default=None: default)
    assert REAL_LINK_SOON("79990000001")


def test_live_catalog_hides_disabled_only_items_and_keeps_shared_ones(catalog, monkeypatch):
    store.upsert_products("vprok", [
        ChainProduct("1", "Молоко Ромашка 930 мл", price=50, in_stock=True),
        ChainProduct("2", "Гречка Ясная 900 г", price=40, in_stock=True),
    ])
    store.upsert_products("lenta", [
        ChainProduct("3", "Гречка Ясная 900 г", price=70, in_stock=True),
        ChainProduct("4", "Кефир Ромашка 930 мл", price=80, in_stock=True),
    ])
    inactive = chains.INACTIVE
    monkeypatch.setattr(chains, "INACTIVE", frozenset())
    refresh.match_all()
    monkeypatch.setattr(chains, "INACTIVE", inactive)
    with store.connect() as conn:
        old = conn.execute("SELECT item_id FROM chain_products WHERE chain='vprok' AND sku='1'").fetchone()[0]
        shared = conn.execute("SELECT item_id FROM chain_products WHERE chain='lenta' AND sku='3'").fetchone()[0]
    assert store.search_items("молоко") == []
    assert store.search_items("гречка", chain="vprok") == []
    assert store.search_items("гречка", chains={"vprok"}) == []
    hits = store.search_items("гречка", chains={"vprok", "lenta"}, purchased=set())
    assert len(hits) == 1 and hits[0]["chain_codes"] == "lenta"
    assert {row["chain"] for row in store.item_rows(shared)} == {"lenta"}
    assert {row["chain"] for row in store.item_rows(shared, include_disabled=True)} == {"lenta", "vprok"}
    assert store.item_rows(old) == []
    with pytest.raises(KeyError):
        refresh.adopt(old)
    assert len(store.products_of_chain("vprok")) == 2
    assert store.item_count()["multi"] == 0
    snapshot = checkup.snapshot()
    assert "vprok" not in snapshot["chains"]
    assert snapshot["products_total"] == 2
    assert not any("vprok" in note for note in checkup.complaints(snapshot, None))


def test_late_phone_data_does_not_update_disabled_chain(catalog):
    store.upsert_products("vprok", [ChainProduct("1", "Молоко", price=50, in_stock=True)])
    before = store.products_of_chain("vprok")
    assert refresh.learn_device_rows("vprok", [{"sku": "2", "name": "Молоко"}]) == 0
    assert refresh.note_device_prices("vprok", [{"sku": "1", "ok": True, "price": 100}]) == 0
    assert refresh.note_device_stock("vprok", [{"sku": "1", "in_stock": False}]) == 0
    assert store.products_of_chain("vprok") == before


def test_new_product_is_not_matched_by_disabled_chain(catalog, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "db_path", lambda: str(tmp_path / "user.db"))
    init_db()
    code = "4600000000015"
    store.upsert_products("vprok", [
        ChainProduct("1", "Молоко Ромашка 930 мл", barcode=code, weight_g=930),
    ])
    inactive = chains.INACTIVE
    monkeypatch.setattr(chains, "INACTIVE", frozenset())
    refresh.match_all()
    monkeypatch.setattr(chains, "INACTIVE", inactive)
    product = Product(id=None, name="Молоко Ромашка 930 мл", barcode=code, weight_g=930)
    product.id = repo.upsert_product(product)
    with store.connect() as conn:
        assert link.find_master(product, [], [], conn) is None


@pytest.mark.parametrize("sku", ["1", "vprok-old"])
def test_existing_disabled_mapping_survives_recheck(catalog, tmp_path, monkeypatch, sku):
    monkeypatch.setattr(config, "db_path", lambda: str(tmp_path / "user.db"))
    init_db()
    code = "4600000000015"
    store.upsert_products("vprok", [
        ChainProduct(sku, "Молоко Ромашка 930 мл", barcode=code, weight_g=930),
    ])
    inactive = chains.INACTIVE
    monkeypatch.setattr(chains, "INACTIVE", frozenset())
    refresh.match_all()
    monkeypatch.setattr(chains, "INACTIVE", inactive)
    with store.connect() as conn:
        item_id = conn.execute("SELECT item_id FROM chain_products WHERE chain='vprok'").fetchone()[0]
    product_id = repo.upsert_product(Product(id=None, name="Молоко Ромашка 930 мл", barcode=code, weight_g=930))
    with repo.get_conn() as conn:
        store_id = conn.execute("INSERT INTO stores (code, name) VALUES ('vprok', 'Впрок')").lastrowid
        conn.commit()
    store_product_id = repo.upsert_store_product(store_id, sku, "Молоко Ромашка 930 мл", ean=code)
    repo.confirm_mapping(product_id, store_product_id, method="master")
    repo.set_master(product_id, item_id, "barcode")

    link.link_products(sync=True)

    with repo.get_conn() as conn:
        saved = conn.execute("SELECT confirmed, method FROM product_mapping"
                             " WHERE product_id=? AND store_product_id=?",
                             (product_id, store_product_id)).fetchone()
    assert tuple(saved) == (1, "master")
    assert repo.master_of(product_id)["master_id"] == item_id


def test_rebuild_uses_active_description_but_preserves_ids_and_prices(catalog, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "db_path", lambda: str(tmp_path / "user.db"))
    init_db()
    store.upsert_products("lenta", [
        ChainProduct("L1", "Молоко Ромашка 930 мл", barcode="4600000000015",
                     weight_g=930, price=99, in_stock=True),
    ])
    store.upsert_products("vprok", [
        ChainProduct("V1", "Молоко Ромашка пастеризованное 930 мл", barcode="4600000000015",
                     weight_g=930, category="архивная категория", price=19, in_stock=True),
        ChainProduct("V2", "Печенье Ясное 300 г", weight_g=300, price=45, in_stock=True),
    ])
    # Снимок прежней версии: Впрок ещё участвовал и мог стать общим названием.
    inactive = chains.INACTIVE
    monkeypatch.setattr(chains, "INACTIVE", frozenset())
    refresh.match_all()
    with store.connect() as conn:
        before = {r["sku"]: r["item_id"] for r in conn.execute("SELECT sku, item_id FROM chain_products")}
        old_name = conn.execute("SELECT name FROM catalog_items WHERE id=?", (before["L1"],)).fetchone()[0]
    assert before["L1"] == before["V1"] != before["V2"]
    assert old_name == "Молоко Ромашка пастеризованное 930 мл"

    monkeypatch.setattr(chains, "INACTIVE", inactive)
    refresh.match_all()
    with store.connect() as conn:
        after = {r["sku"]: (r["item_id"], r["price"]) for r in conn.execute(
            "SELECT sku, item_id, price FROM chain_products")}
        archived_name = conn.execute("SELECT name FROM catalog_items WHERE id=?", (before["V2"],)).fetchone()[0]
    assert {sku: row[0] for sku, row in after.items()} == before
    assert {sku: row[1] for sku, row in after.items()} == {"L1": 99, "V1": 19, "V2": 45}
    assert archived_name == "Печенье Ясное 300 г"
    hit = store.search_items("молоко ромашка", by_name=True, purchased=set())[0]
    assert hit["id"] == before["L1"]
    assert hit["name"] == "Молоко Ромашка 930 мл"
    assert "пастеризованное" not in hit["norm"] and hit["category"] is None
    assert store.search_items("печенье ясное") == []

    product_id = refresh.adopt(hit["id"])
    assert repo.get_product(product_id).name == "Молоко Ромашка 930 мл"
    with repo.get_conn() as conn:
        prices = [tuple(r) for r in conn.execute(
            "SELECT s.code, sp.sku, m.confirmed, p.price FROM product_mapping m"
            " JOIN store_products sp ON sp.id=m.store_product_id JOIN stores s ON s.id=sp.store_id"
            " JOIN store_prices p ON p.store_product_id=sp.id WHERE m.product_id=?", (product_id,))]
    assert prices == [("lenta", "L1", 1, 99)]


def test_archived_row_cannot_join_different_active_products(catalog, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "db_path", lambda: str(tmp_path / "user.db"))
    init_db()
    code = "4600000000015"
    store.upsert_products("lenta", [ChainProduct("L1", "Кофе Бодро 930 г", barcode=code,
                                                 weight_g=930, price=55, in_stock=True)])
    store.upsert_products("vprok", [
        ChainProduct("V1", "Молоко Ромашка 930 мл", barcode=code, weight_g=930, price=19),
        ChainProduct("V2", "Печенье Ясное 300 г", weight_g=300, price=45),
    ])
    store.upsert_products("magnit", [ChainProduct("M1", "Молоко Ромашка 930 мл",
                                                  weight_g=930, price=99, in_stock=True)])
    inactive = chains.INACTIVE
    monkeypatch.setattr(chains, "INACTIVE", frozenset())
    refresh.match_all()
    with store.connect() as conn:
        old = {r["sku"]: r["item_id"] for r in conn.execute("SELECT sku, item_id FROM chain_products")}
    assert old["L1"] == old["M1"] == old["V1"] != old["V2"]
    # У товара человека уже была старая связь с Впроком и тем общим номером.
    historic = repo.upsert_product(Product(id=None, name="Молоко Ромашка 930 мл", weight_g=930))
    with repo.get_conn() as conn:
        vprok_id = conn.execute("INSERT INTO stores (code, name) VALUES ('vprok', 'Впрок')").lastrowid
        conn.commit()
    sp_id = repo.upsert_store_product(vprok_id, "V1", "Молоко Ромашка 930 мл", ean=code)
    repo.confirm_mapping(historic, sp_id, method="vprok")
    wrong_sp = repo.upsert_store_product(repo.get_store("lenta").id, "L1", "Кофе Бодро 930 г", ean=code)
    repo.confirm_mapping(historic, wrong_sp, method="master")
    repo.set_master(historic, old["V1"], "words")

    monkeypatch.setattr(chains, "INACTIVE", inactive)
    refresh.match_all()
    with store.connect() as conn:
        new = {r["sku"]: (r["item_id"], r["price"]) for r in conn.execute(
            "SELECT sku, item_id, price FROM chain_products")}
    assert new["L1"][0] != new["M1"][0]
    assert old["L1"] in {new["L1"][0], new["M1"][0]}
    assert new["V1"][0] == old["V1"] and new["V2"][0] == old["V2"]
    assert {sku: row[1] for sku, row in new.items()} == {"L1": 55, "M1": 99, "V1": 19, "V2": 45}
    assert {r["chain"] for r in store.item(new["L1"][0])["chains"]} == {"lenta"}
    assert {r["chain"] for r in store.item(new["M1"][0])["chains"]} == {"magnit"}
    assert store.item_count()["multi"] == 0
    link.link_products(product_ids=[historic], sync=True)
    assert repo.master_of(historic)["master_id"] == new["M1"][0]
    with repo.get_conn() as conn:
        archived = conn.execute("SELECT confirmed, method FROM product_mapping"
                                " WHERE product_id=? AND store_product_id=?", (historic, sp_id)).fetchone()
        wrong = conn.execute("SELECT confirmed FROM product_mapping"
                             " WHERE product_id=? AND store_product_id=?", (historic, wrong_sp)).fetchone()
        retained = conn.execute("SELECT sku FROM store_products WHERE id=?", (wrong_sp,)).fetchone()
    assert tuple(archived) == (1, "vprok")
    assert wrong is None or wrong["confirmed"] == 0
    assert retained["sku"] == "L1"

    for sku, chain, name, price in (("L1", "lenta", "Кофе Бодро 930 г", 55),
                                    ("M1", "magnit", "Молоко Ромашка 930 мл", 99)):
        product_id = refresh.adopt(new[sku][0])
        mappings = repo.product_mappings(product_id)
        assert repo.get_product(product_id).name == name
        assert [(r["store_code"], r["sku"]) for r in mappings] == [(chain, sku)]
        assert repo.latest_price(mappings[0]["store_product_id"])["price"] == price

    refresh.match_all()
    with store.connect() as conn:
        again = {r["sku"]: r["item_id"] for r in conn.execute("SELECT sku, item_id FROM chain_products")}
    assert again == {sku: row[0] for sku, row in new.items()}


def test_archived_rows_follow_the_existing_alias_when_active_groups_merge(catalog, monkeypatch):
    code = "4600000000015"
    store.upsert_products("lenta", [ChainProduct("L1", "Молоко Ромашка 930 мл", barcode=code, weight_g=930)])
    store.upsert_products("vprok", [ChainProduct("V1", "Молоко Ромашка 930 мл", barcode=code, weight_g=930)])
    store.upsert_products("magnit", [ChainProduct("M1", "Кефир Ромашка 930 мл", weight_g=930)])
    store.upsert_products("vkusvill", [ChainProduct("VV1", "Кефир Ромашка 930 мл", weight_g=930)])
    inactive = chains.INACTIVE
    monkeypatch.setattr(chains, "INACTIVE", frozenset())
    refresh.match_all()
    with store.connect() as conn:
        old = {r["sku"]: r["item_id"] for r in conn.execute("SELECT sku, item_id FROM chain_products")}
        # Имитация изменения правил группировки: у Ленты остаётся прежний живой номер.
        conn.execute("UPDATE chain_products SET name='Кефир Ромашка 930 мл', barcode=NULL WHERE sku='L1'")
        conn.commit()
    assert old["L1"] == old["V1"] != old["M1"] == old["VV1"]

    monkeypatch.setattr(chains, "INACTIVE", inactive)
    refresh.match_all()
    with store.connect() as conn:
        rows = {r["sku"]: (r["item_id"], r["prev_item_id"]) for r in conn.execute(
            "SELECT sku, item_id, prev_item_id FROM chain_products")}
    assert rows["L1"][0] == rows["M1"][0] == rows["VV1"][0] == old["M1"]
    assert rows["V1"] == (old["M1"], old["V1"])
    assert store.resolve_alias(old["V1"]) == old["M1"]


def test_archive_only_brand_does_not_change_live_matching_vocabulary(catalog, monkeypatch):
    store.upsert_products("lenta", [ChainProduct("L1", "Хлопья activobrand 300 г",
                                                 brand="activobrand", weight_g=300)])
    store.upsert_products("vprok", [ChainProduct("V1", "Кофе archivobrand 300 г",
                                                 brand="archivobrand", weight_g=300)])
    inactive = chains.INACTIVE
    monkeypatch.setattr(chains, "INACTIVE", frozenset())
    refresh.match_all()
    monkeypatch.setattr(chains, "INACTIVE", inactive)
    refresh.match_all()
    with store.connect() as conn:
        vocab = x5.build_index(conn).brand_vocab
        items = x5._brand_items(conn, {"activobrand", "archivobrand"})
    assert "activobrand" in vocab and "archivobrand" not in vocab
    assert items.get("activobrand") and not items.get("archivobrand")


def test_archived_spellings_are_kept_but_not_used_as_new_matching_evidence(catalog):
    store.upsert_products("lenta", [ChainProduct("L1", "Кофе Бодро 930 г", weight_g=930)])
    refresh.match_all()
    with store.connect() as conn:
        item_id = conn.execute("SELECT item_id FROM chain_products WHERE sku='L1'").fetchone()[0]
    for source in ("chain", "receipt", "human"):
        store.remember_variant(item_id, "Молоко Ромашка 930 мл", source, "vprok")
    store.remember_variant(item_id, "Молоко Ромашка 930 мл", "human", "lenta")

    found = store.search_variants(store.folded_variant("Молоко Ромашка 930 мл").split())

    assert [(r["source"], r["chain"]) for r in found] == [("human", "lenta")]
    with store.connect() as conn:
        count = conn.execute("SELECT COUNT(*) FROM name_variants WHERE item_id=? AND chain='vprok'",
                             (item_id,)).fetchone()[0]
    assert count == 3


@pytest.mark.parametrize("state", ["active", "removed", "previous", "asleep"])
def test_archived_row_preserves_its_old_number(catalog, tmp_path, monkeypatch, state):
    monkeypatch.setattr(config, "db_path", lambda: str(tmp_path / "user.db"))
    init_db()
    store.upsert_products("vprok", [ChainProduct("V1", "Молоко Ромашка 930 мл")])
    inactive = chains.INACTIVE
    monkeypatch.setattr(chains, "INACTIVE", frozenset())
    refresh.match_all()
    with store.connect() as conn:
        old = conn.execute("SELECT item_id FROM chain_products WHERE sku='V1'").fetchone()[0]
        if state != "active":
            conn.execute("UPDATE chain_products SET active=0 WHERE sku='V1'")
        if state != "removed":
            conn.execute("UPDATE chain_products SET prev_item_id=item_id, item_id=NULL WHERE sku='V1'")
        if state == "asleep":
            conn.execute("DELETE FROM catalog_items WHERE id=?", (old,))
            monkeypatch.setattr(store, "asleep_since", lambda *args: "2001-01-01")
        conn.commit()
    monkeypatch.setattr(chains, "INACTIVE", inactive)

    refresh.match_all()

    with store.connect() as conn:
        saved = conn.execute("SELECT item_id, prev_item_id FROM chain_products WHERE sku='V1'").fetchone()
    assert tuple(saved) == ((old, None) if state == "removed" else (None, old))
    assert store.resolve_alias(old) == old
    assert store.search_items("молоко ромашка") == []
    with pytest.raises(KeyError):
        refresh.adopt(old)
    historic = repo.upsert_product(Product(id=None, name="Молоко Ромашка 930 мл"))
    with repo.get_conn() as conn:
        vprok_id = conn.execute("INSERT INTO stores (code, name) VALUES ('vprok', 'Впрок')").lastrowid
        conn.commit()
    sp_id = repo.upsert_store_product(vprok_id, "V1", "Молоко Ромашка 930 мл")
    repo.confirm_mapping(historic, sp_id, method="vprok")
    repo.set_master(historic, old, "words")
    link.link_products(product_ids=[historic], sync=True)
    assert repo.master_of(historic)["master_id"] == old
    with repo.get_conn() as conn:
        saved = conn.execute("SELECT confirmed, method FROM product_mapping"
                             " WHERE product_id=? AND store_product_id=?", (historic, sp_id)).fetchone()
    assert tuple(saved) == (1, "vprok")


def test_archived_only_master_can_move_to_an_active_match(catalog, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "db_path", lambda: str(tmp_path / "user.db"))
    init_db()
    inactive = chains.INACTIVE
    monkeypatch.setattr(chains, "INACTIVE", frozenset())
    store.upsert_products("vprok", [ChainProduct("V1", "Молоко Ромашка 930 мл", weight_g=930)])
    refresh.match_all()
    with store.connect() as conn:
        old = conn.execute("SELECT item_id FROM chain_products WHERE sku='V1'").fetchone()[0]
    historic = repo.upsert_product(Product(id=None, name="Молоко Ромашка 930 мл", weight_g=930))
    with repo.get_conn() as conn:
        vprok_id = conn.execute("INSERT INTO stores (code, name) VALUES ('vprok', 'Впрок')").lastrowid
        conn.commit()
    sp_id = repo.upsert_store_product(vprok_id, "V1", "Молоко Ромашка 930 мл")
    repo.confirm_mapping(historic, sp_id, method="vprok")
    repo.set_master(historic, old, "words")

    monkeypatch.setattr(chains, "INACTIVE", inactive)
    store.upsert_products("lenta", [ChainProduct("L1", "Молоко Ромашка 930 мл", weight_g=930,
                                                 price=99, in_stock=True)])
    refresh.match_all()
    with store.connect() as conn:
        current = conn.execute("SELECT item_id FROM chain_products WHERE sku='L1'").fetchone()[0]
    assert current != old

    link.link_products(product_ids=[historic], sync=True)

    assert repo.master_of(historic)["master_id"] == current
    assert [(m["store_code"], m["sku"]) for m in repo.product_mappings(historic)] == [("lenta", "L1")]
    with repo.get_conn() as conn:
        saved = conn.execute("SELECT confirmed, method FROM product_mapping"
                             " WHERE product_id=? AND store_product_id=?", (historic, sp_id)).fetchone()
    assert tuple(saved) == (1, "vprok")
