"""Изолированная проверка цен SPA; сеть и рабочие базы не используются."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app import config, freshness, location, repo, service, users
from app.models import Product
from app.web import create_app, spa_api


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(users, "USERS_DIR", str(tmp_path / "users"))
    users.open_workspace("79990000333")
    monkeypatch.setattr(location, "point_key", lambda: None)
    monkeypatch.setattr(location, "moved_at", lambda: None)
    monkeypatch.setattr(config, "get", lambda name, default=None: 2 if name == "prices.fresh_hours" else default)
    yield
    users.deactivate()


def mapped(name, price, *, source=None, fetched_at=None, unit="pcs", weight=None, per_kg=None):
    store = repo.get_store("magnit")
    pid = repo.upsert_product(Product(id=None, name=name, unit=unit))
    sp = repo.upsert_store_product(store.id, name, name, unit=unit, weight_g=weight)
    repo.confirm_mapping(pid, sp, confirmed=True)
    repo.save_price(sp, price, price_per_kg=per_kg, fetched_at=fetched_at, source=source)
    return pid, store


def test_real_prices_filter_reference_stale_and_zero_but_demo_keeps_examples(workspace):
    now = datetime.now()
    stale, _ = mapped("Старая цена", 100, fetched_at=(now - timedelta(hours=3)).isoformat())
    reference, _ = mapped("Справочная цена", 120, source="fallback")
    zero, _ = mapped("Нет цены", 0)
    valid, _ = mapped("Свежая цена", 130, fetched_at=(now - timedelta(hours=1)).isoformat())
    kg, store = mapped("Весовой сыр", 0, unit="kg", per_kg=750)
    actual = spa_api._bulk_latest_prices(calculation_only=True)
    assert str(stale) not in actual and str(reference) not in actual and str(zero) not in actual
    assert actual[str(valid)]["magnit"]["price"] == 130
    assert actual[str(valid)]["magnit"]["expires_at_ms"] == freshness.expires_at_ms((now - timedelta(hours=1)).isoformat())
    assert actual[str(kg)]["magnit"]["price_per_kg"] == 750
    assert service.line_price(kg, store, 0.7, "kg", weighed=True)["value"] == 525
    assert service.line_price(zero, store, 1, "pcs", weighed=False) is None
    # Поиск и демо не теряют ранее доступные демонстрационные/справочные сведения.
    permissive = spa_api._bulk_latest_prices(calculation_only=False)
    assert permissive[str(stale)]["magnit"]["price"] == 100
    assert permissive[str(reference)]["magnit"]["source"] == "fallback"


def test_price_before_address_change_is_not_returned_to_calculation(workspace, monkeypatch):
    now = datetime.now()
    pid, _ = mapped("Цена до переезда", 100, fetched_at=(now - timedelta(minutes=10)).isoformat())
    monkeypatch.setattr(location, "moved_at", lambda: (now - timedelta(minutes=5)).isoformat())
    assert str(pid) not in spa_api._bulk_latest_prices(calculation_only=True)
    assert str(pid) in spa_api._bulk_latest_prices(calculation_only=False)


def test_runs_clears_disappeared_prices_for_every_basket_product(workspace, monkeypatch):
    valid, _ = mapped("Свежая цена", 100)
    absent, _ = mapped("Цена устарела", 70, fetched_at="2020-01-01T00:00:00")
    basket = repo.create_basket("Проверка")
    repo.set_basket_item(basket, valid, 1)
    repo.set_basket_item(basket, absent, 1)
    repo.set_setting(spa_api.SETTING_LAST_BASKET, str(basket))
    monkeypatch.setattr(spa_api, "current_spa_phone", lambda: "79990000333")
    app = create_app()
    app.config["TESTING"] = True
    data = app.test_client().get("/api/runs", query_string={"basket": basket}).get_json()
    assert data["prices"][str(valid)]["magnit"]["price"] == 100
    assert data["prices"][str(absent)] == {}
    cached = app.test_client().get("/api/runs", query_string={"basket": basket, "pv": data["pricesVersion"]}).get_json()
    assert cached["prices"] is None


def test_catalog_import_never_turns_first_seen_into_a_price_observation(workspace, tmp_path, monkeypatch):
    from app.catalog import refresh, store
    from app.catalog.model import ChainProduct

    monkeypatch.setattr(store, "path", lambda: str(tmp_path / "catalog.db"))
    store.init()
    store.upsert_products("magnit", [
        ChainProduct("101", "Сыр Гауда", unit=None, price=300, in_stock=True),
        ChainProduct("102", "Сыр Рикотта", unit=None, price=200, in_stock=True, price_from_base=True),
    ])
    refresh.match_all()
    results = spa_api._search_products("сыр")
    first = next(row for row in results if row["prices"].get("magnit", {}).get("sku") == "101")
    unconfirmed = next(row for row in results if row["prices"].get("magnit", {}).get("sku") == "102")
    assert first["prices"]["magnit"]["unit"] is None
    assert first["prices"]["magnit"]["expires_at_ms"] is not None
    assert unconfirmed["prices"]["magnit"]["expires_at_ms"] is None

    imported = spa_api._import_catalog_product(-first["product"]["id"], first["product"])
    imported_unconfirmed = spa_api._import_catalog_product(-unconfirmed["product"]["id"], unconfirmed["product"])
    actual = spa_api._bulk_latest_prices(calculation_only=True)
    assert actual[str(imported)]["magnit"]["price"] == 300
    assert actual[str(imported)]["magnit"]["unit"] is None
    assert str(imported_unconfirmed) not in actual


def test_quote_expiration_is_earlier_of_network_total_and_items(workspace, monkeypatch):
    from app import cartrun, store_accounts
    from app.carttotal import Total

    now = datetime.now()
    item_time = now.isoformat(timespec="seconds")
    total_time = (now - timedelta(minutes=30)).isoformat(timespec="seconds")
    row = cartrun.Row(code="magnit", state=cartrun.DONE, planned=1, landed=["Молоко"],
                      finished_at=item_time, stamp="abc123",
                      total=Total(sum=100, source=cartrun.NETWORK, at=total_time))
    monkeypatch.setattr(cartrun, "_all", lambda: {"magnit": row.as_dict()})
    monkeypatch.setattr(store_accounts, "connections", lambda: [])
    store = repo.get_store("magnit")
    result = spa_api._serialize_quotes([store], None)["magnit"]
    assert result["totals_usable"] is True and result["items_confirmed"] is True
    assert result["expires_at_ms"] == freshness.expires_at_ms(total_time)
    row.total = None
    result = spa_api._serialize_quotes([store], None)["magnit"]
    assert result["expires_at_ms"] == freshness.expires_at_ms(item_time)
