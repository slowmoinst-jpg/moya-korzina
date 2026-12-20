"""Поиск и выбор товара с ценой только за килограмм без обращения к сети."""
from __future__ import annotations

import pytest

from app import config, location, repo, service, users
from app.catalog import store as catalog_store
from app.models import Product
from app.web import create_app, spa_api
from app.web.search_price import search_price


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    phone = "79990101010"
    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(users, "USERS_DIR", str(tmp_path / "users"))
    monkeypatch.setattr(catalog_store, "path", lambda: str(tmp_path / "catalog.db"))
    monkeypatch.setattr(location, "point_key", lambda: None)
    monkeypatch.setattr(location, "moved_at", lambda: None)
    monkeypatch.setattr(spa_api, "current_spa_phone", lambda: phone)
    monkeypatch.setattr(spa_api, "_auto_start_server_carts", lambda *args: [])
    users.open_workspace(phone)
    catalog_store.init()
    yield create_app().test_client(), phone
    users.deactivate()


def _mapped(name, sku, unit, price, per_kg, weight=None):
    store = repo.get_store("magnit")
    pid = repo.upsert_product(Product(id=None, name=name, unit="kg"))
    sid = repo.upsert_store_product(store.id, sku, name, unit=unit, weight_g=weight)
    repo.confirm_mapping(pid, sid, confirmed=True)
    repo.save_price(sid, price, price_per_kg=per_kg, in_stock=True, source="live")
    return pid, store


def test_search_keeps_weight_price_and_does_not_invent_pack_price(workspace):
    client, phone = workspace
    loose, _ = _mapped("Сыр весовой", "101", "kg", 0, 750)
    packed, _ = _mapped("Сыр в упаковке", "102", "pcs", 300, 750, 400)
    no_pack_price, _ = _mapped("Сыр без цены упаковки", "103", "pcs", 0, 750, 400)
    response = client.get("/api/search", query_string={"q": "сыр", "store": "magnit"})
    assert response.status_code == 200
    rows = {r["product"]["id"]: r for r in response.get_json()["results"]}
    assert loose in rows and packed in rows and no_pack_price not in rows
    assert rows[loose]["chainsCount"] == rows[packed]["chainsCount"] == 1
    assert "в 1 сети" in rows[loose]["small"]
    assert rows[loose]["prices"]["magnit"]["price"] == 0
    assert rows[loose]["prices"]["magnit"]["price_per_kg"] == 750
    assert rows[packed]["prices"]["magnit"]["price"] == 300
    assert search_price(rows[packed]["prices"]["magnit"]) == 300
    users.open_workspace(phone)
    assert any(r["product"]["id"] == loose for r in spa_api._search_products("сыр", chains={"magnit"}))


def test_selected_weight_price_survives_sync_and_calculates_quantity(workspace):
    client, phone = workspace
    pid, store = _mapped("Бананы весовые", "104", "kg", 0, 750)
    found = client.get("/api/search", query_string={"q": "бананы", "store": "magnit"}).get_json()["results"][0]
    response = client.post("/api/sync", json={
        "workspacePhone": phone, "products": [found["product"]],
        "baskets": [{"id": 1, "name": "Покупки"}], "lastBasketId": 1,
        "basketItems": {"1": [{"product_id": pid, "qty": 0.7, "preferred_store": "magnit"}]},
    })
    assert response.status_code == 200
    users.open_workspace(phone)
    line = repo.basket_items(1)[0]
    assert (line["product_id"], line["qty"], line["preferred_store"]) == (pid, 0.7, "magnit")
    assert service.line_price(pid, store, 0.7, "kg", weighed=True)["value"] == 525


def test_weighted_replacement_retains_per_kg_price_after_confirmation(workspace):
    client, phone = workspace
    old, _ = _mapped("Груши весовые", "105", "kg", 100, None)
    candidate, store = _mapped("Бананы весовые", "106", "kg", 0, 750)
    packed, _ = _mapped("Бананы в упаковке", "107", "pcs", 300, 750, 400)
    params = {"q": "бананы", "store": "magnit", "unit": "kg", "exclude": old}
    response = client.get("/api/replacements", query_string=params)
    assert response.status_code == 200
    rows = {item["product"]["id"]: item for item in response.get_json()["results"]}
    row = rows[candidate]
    snap = row["prices"]["magnit"]
    assert (snap["price"], snap["price_per_kg"], snap["unit"]) == (0, 750, "kg")
    assert snap["expires_at_ms"] is not None
    pack = rows[packed]["prices"]["magnit"]
    assert (pack["price"], pack["price_per_kg"], pack["unit"], pack["weight_g"]) == (300, 750, "pcs", 400)
    confirmed = client.post("/api/replacements", query_string={**params, "product": candidate, "sku": "106"})
    assert confirmed.status_code == 200
    assert confirmed.get_json()["item"]["prices"]["magnit"]["price_per_kg"] == 750
    users.open_workspace(phone)
    assert service.line_price(candidate, store, 0.7, "kg", weighed=True)["value"] == 525
    assert service.line_price(packed, store, 0.7, "kg", weighed=True)["value"] == 600
