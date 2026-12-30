"""Адрес относится к снимку корзины: старую ссылку и итог нельзя применять к новому месту."""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from app import cartrun, config, location, repo, users
from app.carttotal import NETWORK, Total
from app.catalog import store as catalog_store
from app.models import Product
from app.web import create_app, spa_api

ROOT = Path(__file__).resolve().parents[1]
PHONE = "79991709992"
ADDRESS = "Москва, Тверская улица, 7"
POINT = [55.758, 37.611]
LINK = "https://vkusvill.ru/cart?share=fixture"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """Flask, отдельная SQLite-база и сохранённый отчёт сети; внешних работ нет."""
    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(users, "USERS_DIR", str(tmp_path / "users"))
    monkeypatch.setattr(users, "PIN_FILE", str(tmp_path / "pin.json"))
    monkeypatch.setattr(catalog_store, "enqueue_address", lambda *_args, **_kwargs: False)
    started = []
    monkeypatch.setattr(spa_api, "_auto_start_server_carts",
                        lambda phone, basket, stamp: started.append((basket, stamp)) or [])
    app = create_app()
    app.config["TESTING"] = True
    client = app.test_client()
    response = client.post("/api/auth/login", json={"phone": PHONE})
    assert response.status_code == 200
    users.open_workspace(PHONE)
    basket = repo.create_basket("Тестовая корзина")
    ids = [repo.upsert_product(Product(id=None, name=name, unit="pcs"))
           for name in ("Молоко", "Хлеб")]
    for pid in ids:
        repo.set_basket_item(basket, pid, 1)
    repo.set_setting(spa_api.SETTING_LAST_BASKET, str(basket))
    repo.set_setting(location.KEY_ADDRESS, ADDRESS)
    assert location.save_point(*POINT)
    repo.set_setting(location.KEY_MOVED, (datetime.now() - timedelta(days=1)).isoformat(timespec="seconds"))
    stamp = cartrun.stamp_of(basket)
    now = datetime.now().isoformat(timespec="seconds")
    cartrun.save(cartrun.Row(
        code="vkusvill", name="ВкусВилл", road=cartrun.PHONE, state=cartrun.DONE,
        by=cartrun.DEVICE, basket_id=basket, stamp=stamp, planned=2,
        landed=["Молоко", "Хлеб"], link=LINK, finished_at=now,
        total=Total(sum=930, goods=1000, delivery=0, source=NETWORK, at=now),
    ))
    try:
        yield client, basket, ids, started
    finally:
        users.deactivate()


def runs(client):
    response = client.get("/api/runs")
    assert response.status_code == 200
    snapshot = client.get("/api/sync").get_json()["snapshot"]
    return {**response.get_json(), "lastBasketId": snapshot["lastBasketId"]}


def client_decisions(*snapshots):
    """Передать фактический ответ Flask в те же функции ссылки и расчёта, что использует SPA."""
    node = shutil.which("node")
    if not node or not (ROOT / "node_modules/tsx").exists():
        pytest.skip("Для проверки функций SPA нужны Node.js и зависимости проекта")
    script = r"""
import fs from 'node:fs';
import {currentLink, confirmedCart, quotesForBasket} from './client/utils/checkout.ts';
import {optimize} from './src/optimizer.ts';
const states = JSON.parse(fs.readFileSync(0, 'utf8'));
const store = {id: 1, code: 'vkusvill', name: 'ВкусВилл', delivery_fee: 0,
  free_delivery_from: 0, min_order: 0, connector_type: 'test'};
const results = states.map(state => {
  const lines = [600, 400].map((price, index) => ({product_id: index + 1,
    name: String(index + 1), title: String(index + 1), unit: 'pcs',
    qty: state.testQuantities?.[index] ?? 1,
    prices: {vkusvill: price * (state.testQuantities?.[index] ?? 1)},
    in_stock: {}, notes: {}, adjust: {}}));
  const storeQuotes = quotesForBasket(state.storeQuotes, state.lastBasketId, true);
  const quote = storeQuotes.vkusvill;
  const result = optimize({lines, stores: [store], offers: new Map(), cards: [],
    baseline: 0, handover: {}, penalty: 0, storeQuotes,
    basketStamp: state.basketStamp})[0];
  return {link: currentLink('vkusvill', quote, state.basketStamp, false, lines.length, state.lastBasketId),
    confirmed: confirmedCart(quote, state.basketStamp, 2),
    total: result.total, live: result.stores[0].live_verified};
});
process.stdout.write(JSON.stringify(results));
"""
    completed = subprocess.run(
        [node, "--import", "tsx", "--input-type=module", "--eval", script], cwd=ROOT,
        input=json.dumps(snapshots, ensure_ascii=False), capture_output=True,
        text=True, encoding="utf-8", timeout=20, check=True,
    )
    return json.loads(completed.stdout)


def assert_current(decision):
    assert decision == {"link": LINK, "confirmed": True, "total": 930, "live": True}


def assert_stale(decision, fallback_total=1000):
    assert decision == {"link": None, "confirmed": False, "total": fallback_total, "live": False}


@pytest.mark.parametrize("change", [
    {"address": "Москва, Садовая улица, 8", "point": POINT},
    {"address": ADDRESS, "point": [55.759, 37.611]},
    {"address": ADDRESS, "point": None},
    {"address": None, "point": POINT},
])
def test_destination_change_invalidates_report_and_restarts(workspace, change):
    client, basket, _ids, started = workspace
    before = runs(client)
    original = before["basketStamp"]
    assert before["storeQuotes"]["vkusvill"]["stamp"] == original
    response = client.post("/api/sync", json=change)
    assert response.status_code == 200
    current = runs(client)
    assert current["basketStamp"] != original
    assert response.get_json()["basketStamp"] == current["basketStamp"]
    assert started == [(basket, current["basketStamp"])]
    if "vkusvill" in current["storeQuotes"]:
        assert current["storeQuotes"]["vkusvill"]["stamp"] != current["basketStamp"]
    old_decision, new_decision = client_decisions(before, current)
    assert_current(old_decision)
    assert_stale(new_decision)


def test_same_destination_keeps_link_price_and_does_not_restart(workspace):
    client, _basket, _ids, started = workspace
    before = runs(client)
    response = client.post("/api/sync", json={"address": ADDRESS, "point": POINT})
    assert response.status_code == 200
    after = runs(client)
    assert after["basketStamp"] == before["basketStamp"] == response.get_json()["basketStamp"]
    assert not started
    for decision in client_decisions(before, after):
        assert_current(decision)


def test_same_address_with_different_case_keeps_cached_price(workspace):
    client, _basket, _ids, started = workspace
    before = runs(client)
    response = client.post("/api/sync", json={"address": ADDRESS.upper()})
    assert response.status_code == 200
    after = runs(client)
    assert after["basketStamp"] == before["basketStamp"]
    assert not started
    assert client.get("/api/sync").get_json()["snapshot"]["point"] == POINT
    for decision in client_decisions(before, after):
        assert_current(decision)


def test_small_actual_point_change_also_invalidates_report(workspace):
    client, basket, _ids, started = workspace
    before = runs(client)
    response = client.post("/api/sync", json={"address": ADDRESS,
                                              "point": [55.758001, 37.611001]})
    assert response.status_code == 200
    after = runs(client)
    assert after["basketStamp"] != before["basketStamp"]
    assert started == [(basket, after["basketStamp"])]
    current, stale = client_decisions(before, after)
    assert_current(current)
    assert_stale(stale)


@pytest.mark.parametrize("address", ["Москва, Садовая улица, 8", None])
def test_changed_or_cleared_address_drops_old_pin(workspace, address):
    client, _basket, _ids, _started = workspace
    response = client.post("/api/sync", json={"address": address})
    assert response.status_code == 200
    assert client.get("/api/sync").get_json()["snapshot"]["point"] is None


def test_changed_address_and_new_pin_are_saved_together(workspace):
    client, _basket, _ids, _started = workspace
    new_point = [55.765, 37.612]
    response = client.post("/api/sync", json={"address": "Москва, Садовая улица, 8", "point": new_point})
    assert response.status_code == 200
    snapshot = client.get("/api/sync").get_json()["snapshot"]
    assert snapshot["address"] == "Москва, Садовая улица, 8"
    assert snapshot["point"] == new_point


def test_invalid_or_repeated_point_does_not_change_destination_revision(workspace):
    client, _basket, _ids, started = workspace
    before = runs(client)
    for point in ([55.758, 37.611], [999, 37.611]):
        assert client.post("/api/sync", json={"point": point}).status_code == 200
        assert runs(client)["basketStamp"] == before["basketStamp"]
    assert not started
    assert client.post("/api/sync", json={"point": None}).status_code == 200
    cleared = runs(client)
    assert cleared["basketStamp"] != before["basketStamp"]
    assert client.post("/api/sync", json={"point": None}).status_code == 200
    assert runs(client)["basketStamp"] == cleared["basketStamp"]


def test_return_to_old_point_does_not_reuse_report_from_before_move(workspace):
    client, _basket, _ids, _started = workspace
    before = runs(client)
    assert client.post("/api/sync", json={"point": [55.759, 37.611]}).status_code == 200
    away = runs(client)
    assert client.post("/api/sync", json={"point": POINT}).status_code == 200
    returned = runs(client)
    assert away["basketStamp"] != before["basketStamp"]
    original, other_point, back_again = client_decisions(before, away, returned)
    assert_current(original)
    assert_stale(other_point)
    assert_stale(back_again)


def test_report_received_at_other_point_does_not_survive_return(workspace):
    client, _basket, _ids, _started = workspace
    assert client.post("/api/sync", json={"point": [55.759, 37.611]}).status_code == 200
    away = runs(client)
    users.open_workspace(PHONE)
    report = cartrun.get("vkusvill")
    assert report is not None
    report.stamp = away["basketStamp"]
    cartrun.save(report)
    valid_at_other_point = runs(client)
    assert client.post("/api/sync", json={"point": POINT}).status_code == 200
    returned = runs(client)
    current, stale = client_decisions(valid_at_other_point, returned)
    assert_current(current)
    assert_stale(stale)


def test_order_is_ignored_but_quantity_change_invalidates_report(workspace):
    client, basket, ids, started = workspace
    before = runs(client)
    users.open_workspace(PHONE)
    baskets = repo.list_baskets()
    items = repo.basket_items(basket)
    response = client.post("/api/sync", json={"baskets": baskets,
                           "basketItems": {str(basket): list(reversed(items))},
                           "lastBasketId": basket})
    assert response.status_code == 200
    reordered = runs(client)
    assert reordered["basketStamp"] == before["basketStamp"]
    assert not started
    items[0]["qty"] = 2
    response = client.post("/api/sync", json={"baskets": baskets,
                           "basketItems": {str(basket): items}, "lastBasketId": basket})
    assert response.status_code == 200
    changed = runs(client)
    assert changed["basketStamp"] != before["basketStamp"]
    assert started == [(basket, changed["basketStamp"])]
    snapshot = client.get("/api/sync").get_json()["snapshot"]
    qty_by_id = {it["product_id"]: it["qty"] for it in snapshot["basketItems"][str(basket)]}
    assert qty_by_id[items[0]["product_id"]] == 2
    changed["testQuantities"] = [qty_by_id[pid] for pid in ids]
    before_decision, reordered_decision, changed_decision = client_decisions(before, reordered, changed)
    assert_current(before_decision)
    assert_current(reordered_decision)
    assert_stale(changed_decision, fallback_total=600 * qty_by_id[ids[0]] + 400 * qty_by_id[ids[1]])


def test_new_profile_without_destination_preserves_legacy_stamp(workspace):
    client, basket, _ids, _started = workspace
    users.open_workspace(PHONE)
    for key in (location.KEY_ADDRESS, location.KEY_POINT, location.KEY_DESTINATION_REV):
        repo.set_setting(key, None)
    assert client.post("/api/sync", json={"address": None, "point": None}).status_code == 200
    current = runs(client)
    users.open_workspace(PHONE)
    assert current["basketStamp"] == cartrun._stamp(repo.basket_items(basket))


def test_return_to_empty_destination_does_not_reuse_original_report(workspace):
    client, basket, _ids, _started = workspace
    users.open_workspace(PHONE)
    for key in (location.KEY_ADDRESS, location.KEY_POINT, location.KEY_DESTINATION_REV):
        repo.set_setting(key, None)
    report = cartrun.get("vkusvill")
    assert report is not None
    report.stamp = cartrun.stamp_of(basket)
    cartrun.save(report)
    before = runs(client)
    assert client.post("/api/sync", json={"point": POINT}).status_code == 200
    assert client.post("/api/sync", json={"point": None}).status_code == 200
    returned = runs(client)
    assert returned["basketStamp"] != before["basketStamp"]
    current, stale = client_decisions(before, returned)
    assert_current(current)
    assert_stale(stale)
