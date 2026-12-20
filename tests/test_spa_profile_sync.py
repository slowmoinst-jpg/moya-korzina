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


def test_device_and_spa_requests_keep_their_own_profile_during_switch(tmp_path, monkeypatch):
    from app import phonecart

    monkeypatch.setattr(config, 'ROOT', str(tmp_path))
    monkeypatch.setattr(users, 'USERS_DIR', str(tmp_path / 'users'))
    monkeypatch.setattr(users, 'PIN_FILE', str(tmp_path / 'pin'))
    app = create_app()
    first, second = app.test_client(), app.test_client()
    a, b = "79990192045", "79990192046"
    token = first.post("/api/auth/login", json={"phone": a}).get_json()["token"]
    second.post("/api/auth/login", json={"phone": b})
    session_a = {"Authorization": "Bearer " + token}
    monkeypatch.setattr(phonecart, "plan", lambda body: {"ok": True, "profile": users.current()})
    assert second.get("/api/sync", headers=session_a).get_json()["snapshot"]["phone"] == a
    assert second.post("/api/device/cartplan", json={"store": "magnit"}, headers=session_a).get_json()["profile"] == a

    # Истёкший токен старого запроса не даёт выполнить действие в новом профиле.
    expired = {"Authorization": "Bearer expired"}
    assert second.get("/api/sync", headers=expired).status_code == 401
    assert second.post("/api/device/cartplan", json={"store": "magnit"}, headers=expired).status_code == 401
    # Старые ответы не меняют куку вошедшего вторым покупателя.
    assert second.get("/api/auth/me").get_json()["phone"] == b
    assert second.post("/api/device/cartplan", json={"store": "magnit"}).get_json()["profile"] == b
