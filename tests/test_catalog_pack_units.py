"""Сведения о фасовке сохраняются между каталогом, сопоставлением и личными ценами."""
from contextlib import closing

import pytest

from app import config, repo
from app.catalog import match, store
from app.catalog.crawlers.lenta import to_product
from app.catalog.model import ChainProduct
from app.db import init_db
from app.matcher.normalize import volume_only


def test_lenta_catalog_does_not_recreate_a_missing_weight_from_the_title(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "path", lambda: str(tmp_path / "catalog.db"))
    store.init()
    name = "Товар весовой 500 мл"
    store.upsert_products("lenta", [ChainProduct("10", name, unit="kg", weight_g=500)])
    # Короткая отметка из карты сайта ничего о размере порции не сообщает.
    store.upsert_products("lenta", [ChainProduct("10", name, seen_only=True)])

    def current():
        with closing(store.connect()) as conn:
            return dict(conn.execute("SELECT * FROM chain_products WHERE chain='lenta' AND sku='10'").fetchone())

    assert current()["weight_g"] == 500
    card = {"id": 10, "name": name, "isWeight": True, "price": 50}
    store.upsert_products("lenta", [to_product(card)])
    assert current()["weight_g"] is None
    assert match.prepare(current()).weight_g is None
    store.upsert_products("lenta", [to_product(dict(card, weightGrams=300))])
    assert match.prepare(current()).weight_g == 300


@pytest.mark.parametrize("measure,expected", [("500 мл", "500 мл"), ("0,5 л", "500 мл"), ("500 г", "")])
def test_common_name_keeps_the_unit_when_the_pack_was_taken_from_another_row(measure, expected):
    detail = match.prepare({"id": 1, "chain": "magnit", "name": "Соус томатный классический", "unit": "pcs"})
    size = match.prepare({"id": 2, "chain": "metro", "name": "Соус " + measure, "unit": "pcs"})
    common = match.canonical([(detail, "self", 1.0), (size, "self", 1.0)])
    assert common["weight_g"] == 500
    assert common["name"] == detail.name + (", " + expected if expected else "")
    assert volume_only(common["name"]) == bool(expected)


def test_refresh_of_a_card_keeps_the_origin_of_a_known_volume(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "db_path", lambda: str(tmp_path / "db.sqlite"))
    init_db()
    shop = repo.get_store("magnit")
    sid = repo.upsert_store_product(shop.id, "100", "Соус 500 мл", unit="pcs", weight_g=500)
    assert repo.upsert_store_product(shop.id, "100", "Соус", keep_known=True) == sid
    with repo.get_conn() as conn:
        row = conn.execute("SELECT raw_name, weight_g FROM store_products WHERE id=?", (sid,)).fetchone()
    assert row["weight_g"] == 500
    assert volume_only(row["raw_name"], size=row["weight_g"])
    # Новая полная карточка с явно заявленной массой может заменить старую.
    repo.upsert_store_product(shop.id, "100", "Соус 450 г", weight_g=450, keep_known=True)
    with repo.get_conn() as conn:
        row = conn.execute("SELECT raw_name, weight_g FROM store_products WHERE id=?", (sid,)).fetchone()
    assert row["raw_name"] == "Соус 450 г" and row["weight_g"] == 450
