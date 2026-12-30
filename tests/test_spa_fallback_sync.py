"""Регрессии сохранения и выдачи запасного товара в SPA.

Контракт для новой версии:
  snapshot.fallbacks и /api/runs.fallbacks:
  {"basketId": int, "items": {"<основной id>": {
      "<сеть>": {"productId": <запасной id>, "sku": <реальный sku или null>} | null
  }}}

null в сети означает, что исходную строку там не заменяют. Только строки
с назначенным fallback попадают в items. Файл пока намеренно проверяет ещё не
реализованный контракт и не должен считаться прошедшим до настоящего прогона.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
import socket

import pytest

from app import cartrun, config, location, repo, users
from app.catalog import link, store
from app.models import Product
from app.web import create_app, spa_api


PHONE = "79990001936"


@pytest.fixture
def case(tmp_path, monkeypatch):
    """Только временная база и Flask test_client; сетевые подключения запрещены."""
    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(users, "USERS_DIR", str(tmp_path / "users"))
    monkeypatch.setattr(users, "PIN_FILE", str(tmp_path / "install.pin"))
    monkeypatch.setattr(store, "path", lambda: str(tmp_path / "catalog.db"))
    monkeypatch.setattr(store, "enqueue_address", lambda *a, **kw: False)
    monkeypatch.setattr(link, "link_soon", lambda *a, **kw: False)
    monkeypatch.setattr(cartrun, "attach_link_bg", lambda *a, **kw: False)
    monkeypatch.setattr(cartrun, "start", lambda *a, **kw: [])
    monkeypatch.setattr(spa_api, "_auto_start_server_carts", lambda *a, **kw: [])

    def no_network(*args, **kwargs):
        raise AssertionError("Сетевые соединения в этом тесте запрещены")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket.socket, "connect_ex", no_network)
    app = create_app()
    app.config["TESTING"] = True
    client = app.test_client()
    login = client.post("/api/auth/login", json={"phone": PHONE})
    assert login.status_code == 200
    headers = {"Authorization": "Bearer " + login.get_json()["token"]}

    users.open_workspace(PHONE)
    try:
        original = repo.upsert_product(Product(id=None, name="Молоко исходное", unit="pcs"))
        spare = repo.upsert_product(Product(id=None, name="Молоко запасное", unit="pcs"))
        other = repo.upsert_product(Product(id=None, name="Молоко другое", unit="pcs"))
        unrelated = repo.upsert_product(Product(id=None, name="Товар другой корзины", unit="pcs"))
        basket = repo.create_basket("Основная")
        repo.set_setting(spa_api.SETTING_LAST_BASKET, str(basket))
        repo.set_basket_item(basket, original, 3)
        # Запасной одновременно может лежать в корзине отдельной строкой.
        repo.set_basket_item(basket, spare, 2)

        def mapped(pid, code, sku, *, price=None, in_stock=True, point=None, at=None, unit="pcs"):
            chain = repo.get_store(code)
            assert chain is not None
            spid = repo.upsert_store_product(chain.id, sku, "Карточка " + sku, unit=unit)
            repo.confirm_mapping(pid, spid, confirmed=True)
            if price is not None:
                repo.save_price(spid, price, in_stock=in_stock, point_key=point, fetched_at=at)
            return spid

        # HAVE исходного: подмена не нужна.
        mapped(original, "magnit", "11001", price=100)
        mapped(spare, "magnit", "11002", price=95)
        # GONE исходного: запасной выбран.
        original_lenta = mapped(original, "lenta", "12001", price=100, in_stock=False)
        mapped(spare, "lenta", "12002", price=95)
        # NO_DATA исходного: подменять нельзя даже при доступном запасном.
        mapped(original, "dixy", "13001")
        mapped(spare, "dixy", "13002", price=95)
        # NOT_KNOWN исходного: доступный запасной можно применить.
        mapped(spare, "pyaterochka", "14002", price=95)
        # При NO_DATA запасного fallback_in всё ещё разрешает подстановку.
        mapped(original, "vkusvill", "15001", price=100, in_stock=False)
        mapped(spare, "vkusvill", "15002")
        mapped(other, "lenta", "12003", price=110)
        mapped(unrelated, "lenta", "12004", price=111, in_stock=False)
    finally:
        users.deactivate()

    yield SimpleNamespace(
        client=client, headers=headers, original=original, spare=spare, other=other,
        unrelated=unrelated, basket=basket, mapped=mapped, original_lenta=original_lenta,
    )
    users.deactivate()


def sync(case, rows, *, products=None, address=None, point=None):
    body = {
        "workspacePhone": PHONE,
        "baskets": [{"id": case.basket, "name": "Основная", "source": "manual"}],
        "basketItems": {str(case.basket): rows},
        "lastBasketId": case.basket,
    }
    if products is not None:
        body["products"] = products
    if address is not None:
        body["address"] = address
    if point is not None:
        body["point"] = point
    response = case.client.post("/api/sync", headers=case.headers, json=body)
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()


def rows(case, fallback):
    return [
        {"product_id": case.original, "qty": 3, "fallback_product_id": fallback},
        {"product_id": case.spare, "qty": 2},
    ]


def snapshot(case):
    response = case.client.get("/api/sync", headers=case.headers)
    assert response.status_code == 200
    return response.get_json()["snapshot"]


def runs(case, *, basket=None, pv=None):
    params = {"basket": case.basket if basket is None else basket}
    if pv is not None:
        params["pv"] = pv
    response = case.client.get("/api/runs", headers=case.headers, query_string=params)
    assert response.status_code == 200
    return response.get_json()


def decisions(payload, basket, original):
    fallback = payload["fallbacks"]
    assert fallback["basketId"] == basket
    return fallback["items"][str(original)]


def test_sync_keeps_original_qty_and_separate_spare_and_clears_fallback(case):
    before = snapshot(case)["basketStamp"]
    saved = sync(case, rows(case, case.spare))
    current = snapshot(case)
    by_id = {row["product_id"]: row for row in current["basketItems"][str(case.basket)]}
    assert set(by_id) == {case.original, case.spare}
    assert by_id[case.original]["qty"] == 3
    assert by_id[case.original]["fallback_product_id"] == case.spare
    assert by_id[case.spare]["qty"] == 2
    assert by_id[case.spare]["fallback_product_id"] is None
    assert saved["basketStamp"] != before

    cleared = sync(case, rows(case, None))
    current = snapshot(case)
    by_id = {row["product_id"]: row for row in current["basketItems"][str(case.basket)]}
    assert by_id[case.original]["qty"] == 3
    assert by_id[case.original]["fallback_product_id"] is None
    assert by_id[case.spare]["qty"] == 2
    assert cleared["basketStamp"] != saved["basketStamp"]
    result = current.get("fallbacks")
    assert not result or str(case.original) not in result.get("items", {})


def test_old_snapshot_without_alternative_preserves_selection_and_does_not_start_stores(case, monkeypatch):
    lines = rows(case, case.spare)
    lines[0]["preferred_store"] = "lenta"
    saved = sync(case, lines)
    started = []
    monkeypatch.setattr(spa_api, "_auto_start_server_carts", lambda *args: started.append(True) or [])
    # В старом клиенте у строки нет поля для аналога, а при сохранении
    # настроек он проставляет null для незнакомой ему привязки сети.
    lines[0].pop("fallback_product_id")
    lines[0]["preferred_store"] = None
    reply = sync(case, lines)
    actual = snapshot(case)
    item = next(row for row in actual["basketItems"][str(case.basket)] if row["product_id"] == case.original)
    assert item["fallback_product_id"] == case.spare
    assert item["preferred_store"] == "lenta"
    assert reply["basketStamp"] == actual["basketStamp"] == saved["basketStamp"]
    assert not started
    # Явный отказ в новой версии должен по-прежнему работать.
    lines[0]["fallback_product_id"] = None
    assert sync(case, lines)["basketStamp"] != saved["basketStamp"]
    assert started == [True]
    item = next(row for row in snapshot(case)["basketItems"][str(case.basket)] if row["product_id"] == case.original)
    assert item["fallback_product_id"] is None and item["preferred_store"] is None


@pytest.mark.parametrize("bad", [True, 1.25, {}, "не число", -979797, 99999999, "same"])
def test_unresolved_alternative_does_not_erase_previously_saved_basket(case, bad, monkeypatch):
    saved = sync(case, rows(case, case.spare))
    before = snapshot(case)
    started = []
    monkeypatch.setattr(spa_api, "_auto_start_server_carts", lambda *args: started.append(True) or [])
    lines = rows(case, case.original if bad == "same" else bad)
    lines[1]["qty"] = 5
    response = case.client.post("/api/sync", headers=case.headers, json={
        "workspacePhone": PHONE, "baskets": before["baskets"], "lastBasketId": case.basket,
        "basketItems": {str(case.basket): lines},
    })
    assert response.status_code == 422
    assert "замен" in response.get_json()["error"].lower()
    actual = snapshot(case)
    assert actual["basketStamp"] == saved["basketStamp"]
    assert actual["basketItems"] == before["basketItems"]
    assert not started


def test_snapshot_and_runs_use_authoritative_status_per_store(case):
    sync(case, rows(case, case.spare))
    snap = snapshot(case)
    live = runs(case)
    for payload in (snap, live):
        by_store = decisions(payload, case.basket, case.original)
        assert by_store["magnit"] is None       # HAVE исходного
        assert by_store["dixy"] is None         # NO_DATA исходного
        assert by_store["lenta"] == {"productId": case.spare, "sku": "12002"}
        assert by_store["pyaterochka"] == {"productId": case.spare, "sku": "14002"}
        assert by_store["vkusvill"] == {"productId": case.spare, "sku": "15002"}
    # NO_DATA запасного не означает наличие цены; старая цена не выдумывается.
    assert "vkusvill" not in live["prices"].get(str(case.spare), {})


def test_negative_catalog_id_is_materialized_once_and_attached_to_original(case, monkeypatch):
    master_id = 913601
    now = datetime.now().isoformat(timespec="seconds")
    catalog_item = {"name": "Каталожный запасной", "unit": "pcs"}
    catalog_rows = [{
        "chain": "lenta", "sku": "91601", "name": "Каталожный запасной",
        "unit": "pcs", "price": 77, "price_seen": now, "in_stock": True,
    }]
    monkeypatch.setattr(store, "item", lambda mid: catalog_item if mid == master_id else None)
    monkeypatch.setattr(store, "item_rows", lambda mid, *a, **kw: catalog_rows if mid == master_id else [])
    sent = rows(case, -master_id)
    product = {"id": -master_id, "name": catalog_item["name"], "unit": "pcs"}
    result = sync(case, sent, products=[product])
    assert "snapshot" in result  # клиенту нужен настоящий id
    snap = result["snapshot"]
    line = next(r for r in snap["basketItems"][str(case.basket)] if r["product_id"] == case.original)
    imported = line["fallback_product_id"]
    assert isinstance(imported, int) and imported > 0
    assert line["qty"] == 3
    assert decisions(snap, case.basket, case.original)["lenta"] == {"productId": imported, "sku": "91601"}
    assert next(p for p in snap["products"] if p["id"] == imported)["unit"] == "pcs"

    # Повтор отложенного sync с тем же временным id не создаёт дубль.
    again = sync(case, sent, products=[product])
    line2 = next(r for r in again["snapshot"]["basketItems"][str(case.basket)]
                 if r["product_id"] == case.original)
    assert line2["fallback_product_id"] == imported
    assert line2["qty"] == 3


def test_same_price_version_after_fallback_change_returns_scoped_original_and_spare(case, monkeypatch):
    first = runs(case)
    old_pv = first["pricesVersion"]
    sync(case, rows(case, case.other))

    actual_bulk = spa_api._bulk_latest_prices
    calls = []

    def checked_bulk(product_ids=None, **kwargs):
        calls.append(product_ids)
        assert product_ids is not None, "Нельзя запрашивать все цены ради одной корзины"
        assert case.unrelated not in product_ids
        return actual_bulk(product_ids, **kwargs)

    monkeypatch.setattr(spa_api, "_bulk_latest_prices", checked_bulk)
    update = runs(case, pv=old_pv)
    assert update["pricesVersion"] == old_pv
    assert decisions(update, case.basket, case.original)["lenta"] == {
        "productId": case.other, "sku": "12003"
    }
    assert update["prices"][str(case.original)]["lenta"]["in_stock"] is False
    assert update["prices"][str(case.other)]["lenta"]["price"] == 110
    assert str(case.unrelated) not in update["prices"]
    assert any({case.original, case.other}.issubset(set(ids)) for ids in calls)


def test_new_price_changes_decision_and_refreshed_basket_prices(case):
    sync(case, rows(case, case.spare))
    before = runs(case)
    assert decisions(before, case.basket, case.original)["lenta"]["productId"] == case.spare

    users.open_workspace(PHONE)
    try:
        repo.save_price(case.original_lenta, 103, in_stock=True)
    finally:
        users.deactivate()

    update = runs(case, pv=before["pricesVersion"])
    assert update["pricesVersion"] > before["pricesVersion"]
    assert update["prices"][str(case.original)]["lenta"]["price"] == 103
    assert update["prices"][str(case.spare)]["lenta"]["price"] == 95
    assert decisions(update, case.basket, case.original)["lenta"] is None


def test_runs_respects_requested_basket_and_does_not_expose_other_basket(case):
    sync(case, rows(case, case.spare))
    users.open_workspace(PHONE)
    try:
        second = repo.create_basket("Вторая")
        repo.set_basket_item(second, case.unrelated, 4)
        repo.set_basket_fallback(second, case.unrelated, case.other)
    finally:
        users.deactivate()

    update = runs(case, basket=second)
    assert decisions(update, second, case.unrelated)["lenta"] == {
        "productId": case.other, "sku": "12003"
    }
    assert str(case.original) not in update["fallbacks"]["items"]
    assert str(case.original) not in update["prices"]
    assert update["prices"][str(case.unrelated)]["lenta"]["price"] == 111
    assert update["prices"][str(case.other)]["lenta"]["price"] == 110


def test_address_change_with_same_price_version_discards_old_point(case):
    users.open_workspace(PHONE)
    try:
        old_original = repo.upsert_product(Product(id=None, name="Старый адрес исходный", unit="pcs"))
        old_spare = repo.upsert_product(Product(id=None, name="Старый адрес запасной", unit="pcs"))
        repo.set_setting(location.KEY_ADDRESS, "Первый тестовый адрес")
        location.save_point(55.75, 37.61)
        old_point = location.point_key()
        older = (datetime.now() - timedelta(minutes=2)).isoformat(timespec="seconds")
        case.mapped(old_original, "lenta", "16001", price=100, in_stock=False, point=old_point, at=older)
        case.mapped(old_spare, "lenta", "16002", price=80, point=old_point, at=older)
    finally:
        users.deactivate()

    position = [
        {"product_id": old_original, "qty": 2, "fallback_product_id": old_spare},
    ]
    sync(case, position)
    before = runs(case)
    assert before["prices"][str(old_spare)]["lenta"]["price"] == 80
    assert decisions(before, case.basket, old_original)["lenta"]["productId"] == old_spare

    sync(case, position, address="Другой тестовый адрес", point=[59.93, 30.31])
    update = runs(case, pv=before["pricesVersion"])
    assert update["pricesVersion"] == before["pricesVersion"]
    assert update["prices"][str(old_original)] == {}
    assert update["prices"][str(old_spare)] == {}
    assert decisions(update, case.basket, old_original)["lenta"] is None

def test_weighed_fallback_preserves_fraction_and_rejects_different_unit(case):
    users.open_workspace(PHONE)
    try:
        original = repo.upsert_product(Product(id=None, name="Яблоки развесные", unit="kg"))
        spare = repo.upsert_product(Product(id=None, name="Груши развесные", unit="kg"))
        case.mapped(original, "lenta", "17001", price=160, in_stock=False, unit="kg")
        case.mapped(spare, "lenta", "17002", price=180, unit="kg")
    finally:
        users.deactivate()

    sync(case, [{"product_id": original, "qty": 0.7, "fallback_product_id": spare}])
    snap = snapshot(case)
    line = next(r for r in snap["basketItems"][str(case.basket)] if r["product_id"] == original)
    assert line["qty"] == 0.7
    assert line["fallback_product_id"] == spare
    assert decisions(snap, case.basket, original)["lenta"] == {"productId": spare, "sku": "17002"}

    # Нельзя неявно трактовать 0,7 кг как 0,7 шт.
    sync(case, [{"product_id": original, "qty": 0.7, "fallback_product_id": case.spare}])
    assert decisions(runs(case), case.basket, original)["lenta"] is None


def test_placeholder_sku_is_not_exposed_as_real_product_code(case):
    users.open_workspace(PHONE)
    try:
        spare = repo.upsert_product(Product(id=None, name="Запасной без артикула", unit="pcs"))
        case.mapped(spare, "lenta", "hist-999", price=90)
    finally:
        users.deactivate()
    sync(case, rows(case, spare))
    choice = decisions(runs(case), case.basket, case.original)["lenta"]
    assert choice is None or choice == {"productId": spare, "sku": None}


def test_placeholder_status_does_not_claim_an_unavailable_real_sku(case):
    users.open_workspace(PHONE)
    try:
        spare = repo.upsert_product(Product(id=None, name="Запасной с двумя связями", unit="pcs"))
        # Старый реальный артикул недоступен; последнее подтверждение и цена
        # приходят от заглушки. Считать старый код доступным нельзя.
        case.mapped(spare, "lenta", "18001", price=90, in_stock=False)
        case.mapped(spare, "lenta", "hist-18002", price=90, in_stock=True)
    finally:
        users.deactivate()
    sync(case, rows(case, spare))
    choice = decisions(runs(case), case.basket, case.original)["lenta"]
    assert choice is None or choice == {"productId": spare, "sku": None}


def test_real_sku_with_only_stale_price_has_no_confirmed_price(case):
    users.open_workspace(PHONE)
    try:
        spare = repo.upsert_product(Product(id=None, name="Запасной со старой ценой", unit="pcs"))
        case.mapped(spare, "lenta", "19001", price=90, in_stock=True,
                    at="2020-01-01T00:00:00")
    finally:
        users.deactivate()

    sync(case, rows(case, spare))
    update = runs(case)
    # fallback_in допускает NO_DATA запасного, но старую цену нельзя
    # показывать как подтверждение текущего наличия или суммы.
    assert decisions(update, case.basket, case.original)["lenta"] == {
        "productId": spare, "sku": "19001"
    }
    assert update["prices"].get(str(spare), {}) == {}


def test_different_price_and_confirmed_skus_do_not_confirm_an_offer(case):
    users.open_workspace(PHONE)
    try:
        spare = repo.upsert_product(Product(id=None, name="Запасной с двумя артикулами", unit="pcs"))
        # Поиск цены отдаёт более дешёвый артикул; fallback_in проверяет
        # последнюю подтверждённую связь. Цена не подтверждает другой SKU.
        case.mapped(spare, "lenta", "20001", price=70)
        case.mapped(spare, "lenta", "20002", price=90)
    finally:
        users.deactivate()
    sync(case, rows(case, spare))
    for payload in (snapshot(case), runs(case)):
        assert payload["prices"][str(spare)]["lenta"]["sku"] == "20001"
        assert decisions(payload, case.basket, case.original)["lenta"] == {
            "productId": spare, "sku": None
        }


@pytest.mark.parametrize("latest_sku,latest_price,latest_stock", [
    ("21002", None, True),           # последняя связь есть, но цены нет
    ("21002", 120, False),           # другая действительная связь отсутствует
    ("hist-21002", 120, False),      # последняя связь — заглушка
])
def test_original_offer_must_match_current_real_mapping_with_fallback(
        case, latest_sku, latest_price, latest_stock):
    users.open_workspace(PHONE)
    try:
        # Старую доступную цену bulk-запрос может предпочесть последней связи.
        case.mapped(case.original, "lenta", "21001", price=70, in_stock=True)
        case.mapped(case.original, "lenta", latest_sku, price=latest_price, in_stock=latest_stock)
    finally:
        users.deactivate()

    # Строки без fallback и другие товары сохраняют прежний расчёт цен.
    first = runs(case)
    assert first["prices"][str(case.original)]["lenta"]["sku"] == "21001"
    assert snapshot(case)["prices"][str(case.original)]["lenta"]["sku"] == "21001"
    sync(case, rows(case, case.spare))
    for payload in (snapshot(case), runs(case), runs(case, pv=first["pricesVersion"])):
        assert "lenta" not in payload["prices"].get(str(case.original), {})
        assert payload["prices"][str(case.original)]["magnit"]["price"] == 100
        assert payload["prices"][str(case.spare)]["lenta"]["price"] == 95
