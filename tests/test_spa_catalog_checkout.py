"""После выбора из каталога Android передаёт в магазины постоянные номера и количества."""
from app import config, repo, users
from app.catalog import refresh, store
from app.catalog.model import ChainProduct
from app.web import create_app, spa_api

PHONE = "79990192019"


def test_first_catalog_order_uses_saved_product_id_and_preserves_quantities(tmp_path, monkeypatch):
    from app import service

    monkeypatch.setattr(config, 'ROOT', str(tmp_path))
    monkeypatch.setattr(users, 'USERS_DIR', str(tmp_path / "users"))
    monkeypatch.setattr(users, 'PIN_FILE', str(tmp_path / "pin.json"))
    monkeypatch.setattr(store, "path", lambda: str(tmp_path / "catalog.db"))
    monkeypatch.setattr(spa_api, "_auto_start_server_carts", lambda *args: [])
    store.init()
    store.upsert_products("lenta", [ChainProduct("770812", "Кефир Речной 1 л", unit="pcs", price=115, in_stock=True)])
    refresh.match_all()
    client = create_app().test_client()
    auth = client.post('/api/auth/login', json={"phone": PHONE}).get_json()
    headers = {"Authorization": "Bearer " + auth["token"]}
    result = client.get('/api/search', query_string={"q": "Кефир"}, headers=headers).get_json()["results"][0]
    temp = result["product"]["id"]
    assert temp < 0
    body = {"products": [result["product"]], "lastBasketId": 1,
            "baskets": [{"id": 1, "name": "Покупки"}],
            "basketItems": {"1": [{"basket_id": 1, "product_id": temp, "qty": 2, "preferred_store": "lenta"}]}}
    response = client.post('/api/sync', json=body, headers=headers).get_json()
    saved = response["snapshot"]
    line = saved["basketItems"]["1"][0]
    pid = line["product_id"]
    assert pid > 0 and line["qty"] == 2 and line["preferred_store"] == "lenta"
    assert saved["prices"][str(pid)]["lenta"]["sku"] == "770812"
    assert response["basketStamp"] == saved["basketStamp"]
    seen = []
    def builder(code):
        def build(items, place, **kwargs):
            seen.extend(items)
            return "https://lenta.com/basket/?share_id=test"
        return build
    monkeypatch.setattr(service, "_cart_builder", builder)
    link = client.post('/api/cart-link', headers=headers, json={"store": "lenta", "basket": 1,
            "stamp": saved["basketStamp"], "productIds": [pid]})
    assert link.status_code == 200 and seen == [(770812, 2.0, None)]
    again = client.get('/api/search', query_string={"q": "Кефир"}, headers=headers).get_json()["results"][0]
    assert again["product"]["id"] == pid
    body["products"] = saved["products"]
    body["basketItems"] = saved["basketItems"]
    unchanged = client.post('/api/sync', json=body, headers=headers).get_json()
    assert "snapshot" not in unchanged
    assert unchanged["basketStamp"] == saved["basketStamp"]

    # A second tap can happen before the client receives the first response.
    body["products"].append(result["product"])
    body["basketItems"]["1"].append({"basket_id": 1, "product_id": temp, "qty": 1})
    retry = client.post('/api/sync', json=body, headers=headers).get_json()
    merged = retry["snapshot"]["basketItems"]["1"]
    assert len(merged) == 1 and merged[0]["qty"] == 3 and merged[0]["preferred_store"] == "lenta"
    users.open_workspace(PHONE)
    try:
        assert len(repo.basket_items(1)) == 1
    finally:
        users.deactivate()
