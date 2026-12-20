"""После обновления сохранённая сеть не участвует в новых покупках."""

import json

import pytest

from app import chains, config, db, phonecart, repo, store_accounts, users
from app.catalog import store
from app.models import Product
from app.web import create_app, spa_api


PHONE = "79990192048"


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(users, "USERS_DIR", str(tmp_path / "users"))
    monkeypatch.setattr(users, "PIN_FILE", str(tmp_path / "pin"))
    monkeypatch.setattr(store, "path", lambda: str(tmp_path / "catalog.db"))
    monkeypatch.setattr(spa_api, "_auto_start_server_carts", lambda *args: [])
    store.init()
    client = create_app().test_client()
    auth = client.post("/api/auth/login", json={"phone": PHONE}).get_json()
    users.open_workspace(PHONE)
    try:
        yield client, {"Authorization": "Bearer " + auth["token"]}
    finally:
        users.deactivate()


def legacy_data():
    name = "Кефир Речной 1 л"
    bid = repo.create_basket("Продукты")
    pid = repo.upsert_product(Product(id=None, name=name, unit="pcs"))
    repo.set_basket_item(bid, pid, 2)
    repo.set_setting(spa_api.SETTING_LAST_BASKET, str(bid))
    with db.get_conn() as conn:
        conn.execute("INSERT INTO stores(id,code,name) VALUES(10,'vprok','Впрок')")
        conn.execute("UPDATE basket_items SET preferred_store='vprok' WHERE basket_id=?", (bid,))
        conn.execute("INSERT INTO cards(id,bank,name) VALUES(1,'Банк','Карта')")
        conn.execute("INSERT INTO offers(card_id,store_id,percent,cap_rub) VALUES(1,10,50,500)")
        conn.commit()
    repo.add_history_row("2026-11-08", 10, pid, name, 2, 98, 196)
    repo.set_setting(store_accounts.KEY, json.dumps({"vprok": {"connected": True, "device": True}}))
    repo.set_setting(spa_api.SETTING_STORE_PERKS, json.dumps({"vprok": {"bonusBalanceRub": 500}}))
    for sid, price in [(10, 1), (11, 120)]:
        sku = repo.upsert_store_product(sid, f"90000{sid}", name, unit="pcs")
        repo.confirm_mapping(pid, sku, method="master")
        repo.save_price(sku, price, in_stock=True)
    db.init_db()
    return bid, pid


def test_new_profile_and_stale_clients_cannot_target_retired_store(profile, monkeypatch):
    client, headers = profile
    assert len(repo.list_stores()) == 10
    assert repo.get_store("monetka").id == 11
    assert not db.query("SELECT id FROM stores WHERE code='vprok'")
    get = config.get
    monkeypatch.setattr(config, "get", lambda k, *a: ["monetka", "vprok", " VPROK "]
                        if k == "orders.chains" else get(k, *a))
    assert chains.orderable() == {"monetka"}
    with pytest.raises(ValueError, match="не открывает"):
        phonecart.plan({"store": "VPROK"})
    with pytest.raises(ValueError):
        store_accounts.mark_connected("vprok", device=True)
    assert client.post("/api/cart-link", json={"store": "vprok"}, headers=headers).status_code == 400
    assert client.get("/api/replacements?store=vprok&unit=pcs&exclude=1&q=сок", headers=headers).status_code == 400
    assert client.get("/api/search?store=vprok&q=сок", headers=headers).get_json()["results"] == []


def test_archived_store_history_keeps_name_but_cheap_price_never_wins(profile):
    client, headers = profile
    bid, pid = legacy_data()
    assert not repo.get_store(10) and not repo.get_store("vprok")
    assert not store_accounts.connection("vprok").connected
    assert not repo.latest_price_for(pid, 10)
    assert repo.real_pairs([pid]) == {(pid, 11)}
    assert [r["store_code"] for r in repo.product_mappings(pid)] == ["monetka"]
    assert not repo.offers_for_store(10)
    snap = client.get("/api/sync", headers=headers).get_json()["snapshot"]
    runs = client.get(f"/api/runs?basket={bid}", headers=headers).get_json()
    assert len(snap["stores"]) == 10
    assert not snap["offers"]
    for response in (snap, runs):
        for key in ("storePerks", "connections", "storeQuotes"):
            assert "vprok" not in response[key]
        assert set(response["prices"][str(pid)]) == {"monetka"}
    line = snap["basketItems"][str(bid)][0]
    assert line["preferred_store"] is None and line["qty"] == 2
    assert [(r["store_name"], r["total"], r["recommendable"]) for r in snap["history"]] == [
        ("Впрок", 196, True),
    ]
    hits = client.get("/api/search?q=Кефир", headers=headers).get_json()["results"]
    assert set(hits[0]["prices"]) == {"monetka"}
    assert client.get("/api/search?store=vprok&q=Кефир", headers=headers).get_json()["results"] == []


def test_sync_keeps_archive_and_accepts_replacement_in_active_store(profile):
    client, headers = profile
    bid, pid = legacy_data()
    snap = client.get("/api/sync", headers=headers).get_json()["snapshot"]
    body = {key: snap[key] for key in ("basketItems", "baskets", "cards", "offers")}
    body["offers"].append({"card_id": 1, "store_id": 11, "percent": 5, "cap_rub": 300})
    body["storePerks"] = {"monetka": {"bonusBalanceRub": 50}, "vprok": {"bonusBalanceRub": 5}}
    for preferred in (None, "monetka"):
        body["basketItems"][str(bid)][0]["preferred_store"] = preferred
        assert client.post("/api/sync", headers=headers, json=body).status_code == 200
        snap = client.get("/api/sync", headers=headers).get_json()["snapshot"]
        assert snap["basketItems"][str(bid)][0]["preferred_store"] == preferred
        assert [(o["store_id"], o["percent"]) for o in snap["offers"]] == [(11, 5)]
        assert snap["storePerks"] == {"monetka": {"bonusBalanceRub": 50}}
    users.open_workspace(PHONE)
    assert db.query("SELECT percent FROM offers WHERE store_id=10")[0][0] == 50
    assert json.loads(repo.get_setting(spa_api.SETTING_STORE_PERKS))["vprok"]["bonusBalanceRub"] == 500
    assert repo.list_history()[0]["store_name"] == "Впрок"
    repo.drop_base_links(pid)
    assert [r[0] for r in db.query("SELECT sp.store_id FROM product_mapping m "
                                  "JOIN store_products sp ON sp.id=m.store_product_id WHERE m.product_id=?", (pid,))] == [10]
    assert client.post("/api/sync", headers=headers, json={"cards": [], "offers": []}).status_code == 200
    users.open_workspace(PHONE)
    assert not db.query("SELECT * FROM offers")



def test_old_mobile_batch_does_not_drop_the_last_active_store(monkeypatch):
    codes = [code for code in phonecart.CHAINS if code != "monetka"] + ["vprok", "monetka"]
    monkeypatch.setattr(phonecart, "plan", lambda body, shared: {"ok": True, "store": body["store"]})
    plans = phonecart.plans({"stores": codes})["plans"]
    assert set(plans) == set(phonecart.CHAINS)
    assert len(plans) == 10 and "monetka" in plans and "vprok" not in plans
