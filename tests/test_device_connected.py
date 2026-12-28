"""Тесты для двери /api/device/connected (Концепция 2.0).

Регистрация факта входа сети с телефона без передачи секретов на сервер.
Токены и куки остаются зашифрованными в KeyStore на устройстве.
"""
from __future__ import annotations

import pytest

from app import api, store_accounts, users
from app.web import create_app

PHONE = "79991112233"


@pytest.fixture
def door(tmp_path, monkeypatch):
    monkeypatch.setattr("app.config.ROOT", str(tmp_path))
    monkeypatch.setattr(users, "USERS_DIR", str(tmp_path / "users"))
    users.open_workspace(PHONE)
    secret = api.workplace_secret()
    users.deactivate()

    application = create_app()
    application.config.update(TESTING=True)
    yield application, secret
    users.deactivate()


def signed(secret: str, **kw) -> dict:
    return {"workplace": PHONE, "secret": secret, **kw}


def test_device_connected_registers_store_without_secrets(door):
    application, secret = door
    with application.test_client() as client:
        res = client.post("/api/device/connected", json=signed(
            secret,
            store="dixy",
            connected=True,
            account="+7 999 111-22-33",
            points=120.0,
            gives=["prices", "cart"],
        ))
        assert res.status_code == 200, res.data
        data = res.get_json()
        assert data["ok"] is True
        assert data["store"] == "dixy"
        assert data["connected"] is True
        assert data["points"] == 120.0
        assert "cart" in data["gives"]

    # Проверяем в store_accounts под рабочим местом
    users.open_workspace(PHONE)
    try:
        conn = store_accounts.connection("dixy")
        assert conn.connected is True
        assert conn.points == 120.0
        assert "cart" in conn.gives
        assert store_accounts.can("dixy", "cart") is True
    finally:
        users.deactivate()


def test_device_connected_rejects_unknown_store(door):
    application, secret = door
    with application.test_client() as client:
        res = client.post("/api/device/connected", json=signed(
            secret,
            store="unknown_chain",
            connected=True,
        ))
        assert res.status_code == 200
        data = res.get_json()
        assert data["ok"] is False
        assert "неизвестная сеть" in data["why"]


def test_device_preflight_login_refusal_preserves_cart_and_can_be_cleared(door):
    from app import cartrun, repo
    from app.web.spa_api import _serialize_connections

    application, secret = door
    with application.test_client() as client:
        connected = client.post("/api/device/connected", json=signed(
            secret, store="pyaterochka", connected=True)).get_json()
        assert connected["ok"] is True and connected["connected"] is True
        assert connected["store"] == "pyaterochka"

        users.open_workspace(PHONE)
        before = cartrun.save(cartrun.Row(code="pyaterochka", state=cartrun.DONE,
                                          by=cartrun.DEVICE, planned=1, landed=["Молоко"],
                                          stamp="abcdef")).as_dict()
        users.deactivate()
        refusal = client.post("/api/device/login-required", json=signed(secret, store="pyaterochka"))
        assert refusal.status_code == 200 and refusal.get_json()["ok"] is True

        users.open_workspace(PHONE)
        assert cartrun.get("pyaterochka").as_dict() == before
        status = _serialize_connections([repo.get_store("pyaterochka")])["pyaterochka"]
        assert status["again"] and not status["connected"]
        users.deactivate()

        connected = client.post("/api/device/connected", json=signed(
            secret, store="pyaterochka", connected=True)).get_json()
        assert connected["ok"] is True and connected["connected"] is True
        assert connected["store"] == "pyaterochka"
        users.open_workspace(PHONE)
        assert cartrun.get("pyaterochka").as_dict() == before
        status = _serialize_connections([repo.get_store("pyaterochka")])["pyaterochka"]
        assert status["connected"] and not status["again"]


@pytest.mark.parametrize("code", ["pyaterochka", "vprok", "unknown_chain"])
def test_device_preflight_login_refusal_requires_active_phone_connection(door, code):
    from app import cartrun

    application, secret = door
    with application.test_client() as client:
        assert client.post("/api/device/login-required", json={"store": code}).status_code == 401
        result = client.post("/api/device/login-required", json=signed(secret, store=code))
        assert result.status_code == 400
        assert result.get_json()["ok"] is False
        users.open_workspace(PHONE)
        assert cartrun.get(code) is None


def test_device_preflight_refuses_a_server_only_connection(door):
    application, secret = door
    users.open_workspace(PHONE)
    store_accounts.mark_connected("pyaterochka")
    users.deactivate()
    with application.test_client() as client:
        result = client.post("/api/device/login-required", json=signed(secret, store="pyaterochka"))
        assert result.status_code == 400 and result.get_json()["ok"] is False
    users.open_workspace(PHONE)
    assert store_accounts.connection("pyaterochka").connected
    assert not store_accounts.connection("pyaterochka").device_login_required


def test_device_preflight_does_not_change_legacy_vprok_connection(door):
    import json

    from app import repo

    application, secret = door
    users.open_workspace(PHONE)
    legacy = {"vprok": {"connected": True, "device": True}}
    repo.set_setting(store_accounts.KEY, json.dumps(legacy))
    users.deactivate()
    with application.test_client() as client:
        result = client.post("/api/device/login-required", json=signed(secret, store="vprok"))
        assert result.status_code == 400 and result.get_json()["ok"] is False
    users.open_workspace(PHONE)
    assert json.loads(repo.get_setting(store_accounts.KEY)) == legacy
    assert repo.get_setting(store_accounts.DEVICE_LOGIN_REQUIRED + "vprok") is None
