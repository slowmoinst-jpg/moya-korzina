"""Смена пользователя не переносит отложенную запись в следующую корзину."""

from app import config, repo, users
from app.web import create_app


def test_pending_write_from_another_profile_preserves_the_new_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'ROOT', str(tmp_path))
    monkeypatch.setattr(users, 'USERS_DIR', str(tmp_path / 'users'))
    monkeypatch.setattr(users, 'PIN_FILE', str(tmp_path / 'pin'))
    client = create_app().test_client()
    phone = "79990192042"
    login = client.post("/api/auth/login", json={"phone": phone}).get_json()
    headers = {"Authorization": "Bearer " + login["token"]}
    users.open_workspace(phone)
    try:
        bid = repo.create_basket("Личный список")
    finally:
        users.deactivate()
    write = {"workspacePhone": "79990192043", "baskets": [], "basketItems": {}}
    response = client.post("/api/sync", json=write, headers=headers)
    assert response.status_code == 409
    fresh = client.get("/api/sync", headers=headers).get_json()["snapshot"]
    assert [(b["id"], b["name"]) for b in fresh["baskets"]] == [(bid, "Личный список")]
    write["workspacePhone"] = phone
    assert client.post("/api/sync", json=write, headers=headers).status_code == 200
    assert not client.get("/api/sync", headers=headers).get_json()["snapshot"]["baskets"]



def test_unresolved_catalog_item_does_not_remove_saved_basket_lines(tmp_path, monkeypatch):
    from app.models import Product
    monkeypatch.setattr(config, 'ROOT', str(tmp_path))
    monkeypatch.setattr(users, 'USERS_DIR', str(tmp_path / 'users'))
    monkeypatch.setattr(users, 'PIN_FILE', str(tmp_path / 'pin'))
    client = create_app().test_client()
    phone = "79990192044"
    auth = client.post("/api/auth/login", json={"phone": phone}).get_json()
    headers = {"Authorization": "Bearer " + auth["token"]}
    users.open_workspace(phone)
    try:
        bid = repo.create_basket("Продукты")
        pid = repo.upsert_product(Product(id=None, name="Молоко", unit="pcs"))
        repo.set_basket_item(bid, pid, 2)
    finally:
        users.deactivate()
    result = client.post("/api/sync", headers=headers, json={
        "workspacePhone": phone,
        "baskets": [{"id": bid, "name": "Переименовано"}],
        "basketItems": {str(bid): [{"product_id": -501, "qty": 1}]}})
    assert result.status_code == 422
    saved = client.get("/api/sync", headers=headers).get_json()["snapshot"]
    assert saved["baskets"][0]["name"] == "Продукты"
    assert [(r["product_id"], r["qty"]) for r in saved["basketItems"][str(bid)]] == [(pid, 2)]
