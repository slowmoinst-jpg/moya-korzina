"""Контракт отчёта о части корзины между сервером и клиентом."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import shutil
import subprocess
import threading
from types import SimpleNamespace

import pytest

from app import api, cartstatus, cartrun, db, phonecart, repo
from app.carttotal import NETWORK, Total
from app.models import Product
from app.web import spa_api


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def prepared_basket(tmp_path, monkeypatch):
    monkeypatch.setattr("app.config.ROOT", str(tmp_path))
    db.init_db()
    basket = repo.create_basket("Тест")
    milk = repo.upsert_product(Product(id=None, name="Молоко", unit="pcs"))
    apples = repo.upsert_product(Product(id=None, name="Яблоки", unit="kg"))
    repo.set_basket_item(basket, milk, 2)
    repo.set_basket_item(basket, apples, 0.7)
    monkeypatch.setattr(api, "_priced", lambda lines, _store: lines)
    monkeypatch.setattr(repo, "confirmed_mapping", lambda pid, sid, real_only=False: {
        "id": pid, "sku": f"SKU-{pid}", "raw_name": f"Товар {pid}", "unit": "pcs",
    })
    lines = [
        {"product_id": milk, "name": "Молоко", "unit": "pcs", "qty": 2},
        {"product_id": apples, "name": "Яблоки", "unit": "kg", "qty": 0.7},
    ]
    return basket, milk, apples, lines, cartrun.stamp_of(basket)


@pytest.mark.parametrize("change", [
    "none", "reordered", "partial", "quantity", "weight", "unit", "duplicate",
    "missing_expected", "stale_expected", "swapped",
])
def test_plan_confirms_only_unchanged_full_basket(prepared_basket, monkeypatch, change):
    from dataclasses import replace

    basket, _milk, _apples, original, full_stamp = prepared_basket
    lines = [dict(line) for line in original]
    expected = full_stamp
    if change == "reordered":
        lines.reverse()
    elif change == "partial":
        lines.pop()
    elif change == "quantity":
        lines[0]["qty"] = 1
    elif change == "weight":
        lines[1]["qty"] = 0.8
    elif change == "unit":
        lines[1]["unit"] = "pcs"
    elif change == "duplicate":
        lines.append(dict(lines[0]))
    elif change == "missing_expected":
        expected = None
    elif change == "stale_expected":
        expected = "f" * 12
    elif change == "swapped":
        monkeypatch.setattr(cartstatus, "swap_lines", lambda rows, *_a, **_k: [
            replace(rows[0], product_id=999999), *rows[1:],
        ])
    body = {
        "store": "magnit", "background": True, "basket": basket,
        "lines": lines,
    }
    if expected is not None:
        body["basket_stamp"] = expected
    if change == "stale_expected":
        with pytest.raises(ValueError, match="Корзина изменилась"):
            phonecart.plan(body)
        return
    plan = phonecart.plan(body)
    assert bool(plan.get("basket_complete")) is (change in ("none", "reordered"))
    if change in ("none", "reordered"):
        assert plan["stamp"] == full_stamp
    else:
        assert plan["stamp"] != full_stamp


def test_plan_does_not_confirm_if_basket_changes_during_check(prepared_basket, monkeypatch):
    basket, milk, _apples, lines, full_stamp = prepared_basket
    original = cartrun.stamp_of
    calls = 0

    def changing_stamp(basket_id):
        nonlocal calls
        calls += 1
        if calls == 2:
            repo.set_basket_item(basket, milk, 3)
        return original(basket_id)

    monkeypatch.setattr(cartrun, "stamp_of", changing_stamp)
    with pytest.raises(ValueError, match="Корзина изменилась"):
        phonecart.plan({
            "store": "magnit", "background": True, "basket": basket,
            "basket_stamp": full_stamp, "lines": lines,
        })
    assert calls >= 2


def test_late_report_and_progress_do_not_replace_another_basket(prepared_basket, monkeypatch):
    basket, milk, apples, _lines, stamp = prepared_basket
    newer = repo.create_basket("Вторая")
    repo.set_basket_item(newer, milk, 2)
    repo.set_basket_item(newer, apples, 0.7)
    assert cartrun.stamp_of(newer) == stamp
    repo.set_setting("basket:last", str(newer))
    monkeypatch.setattr(cartrun, "networks", lambda: ["magnit"])
    current = cartrun.Row(
        code="magnit", state=cartrun.DONE, by=cartrun.DEVICE,
        basket_id=newer, stamp=stamp, landed=["Молоко"],
        link="https://magnit.ru/cart?share=new",
        total=Total(sum=123, source=NETWORK),
    )
    cartrun.save(current)
    repo.set_setting(phonecart.REPORT_KEY + "magnit", "new report")
    old = {"store": "magnit", "basket": basket, "basket_stamp": stamp,
           "stamp": stamp, "items": [{"name": "Молоко", "ok": True}]}
    assert phonecart.accept_report(old)["stale"] is True
    assert phonecart.progress(old)["stale"] is True
    assert repo.get_setting(phonecart.REPORT_KEY + "magnit") == "new report"
    actual = cartrun.get("magnit")
    assert actual.basket_id == newer and actual.link == current.link
    assert actual.total.sum == 123
    with pytest.raises(cartrun.StaleBasket):
        cartrun.accept({"store": "magnit", "basket": basket, "basket_stamp": stamp,
                        "stamp": stamp, "landed": ["Молоко"]})
    assert cartrun.get("magnit").basket_id == newer


def test_stale_report_of_changed_quantity_is_ignored(prepared_basket, monkeypatch):
    basket, milk, _apples, _lines, old_stamp = prepared_basket
    repo.set_setting("basket:last", str(basket))
    repo.set_basket_item(basket, milk, 3)
    new_stamp = cartrun.stamp_of(basket)
    monkeypatch.setattr(cartrun, "networks", lambda: ["magnit"])
    current = cartrun.Row(code="magnit", state=cartrun.DONE, by=cartrun.DEVICE,
                          basket_id=basket, stamp=new_stamp, landed=["Новое"],
                          total=Total(sum=200, source=NETWORK))
    cartrun.save(current)
    report = {"store": "magnit", "basket": basket, "basket_stamp": old_stamp,
              "stamp": old_stamp, "items": [{"name": "Старое", "ok": True}]}
    assert phonecart.accept_report(report)["stale"] is True
    assert phonecart.progress(report)["stale"] is True
    assert cartrun.get("magnit").stamp == new_stamp
    assert cartrun.get("magnit").total.sum == 200


def test_current_report_preserves_same_basket_link_and_new_total(prepared_basket, monkeypatch):
    from app.catalog import store as catalog_store

    basket, _milk, _apples, _lines, stamp = prepared_basket
    repo.set_setting("basket:last", str(basket))
    monkeypatch.setattr(cartrun, "networks", lambda: ["magnit"])
    for name in ("_learn", "_stock", "_cart_prices"):
        monkeypatch.setattr(phonecart, name, lambda *_a, **_kw: None)
    monkeypatch.setattr(phonecart, "_bind", lambda *_a, **_kw: 0)
    monkeypatch.setattr(catalog_store, "mark_device", lambda *_a, **_kw: None)
    link = "https://magnit.ru/cart?share=preserved"
    cartrun.save(cartrun.Row(code="magnit", by=cartrun.DEVICE, basket_id=basket,
                             stamp=stamp, link=link))
    run = {"install": "f1" * 16, "selection": 1, "run": 1}
    progress = {"store": "magnit", "basket": basket, "basket_stamp": stamp, "stamp": stamp,
                "order_run": {**run, "initial": True}}
    assert not phonecart.progress(progress).get("stale")
    assert cartrun.get("magnit").link == link
    report = {"store": "magnit", "basket": basket, "basket_stamp": stamp, "order_run": run,
              "stamp": stamp, "items": [{"name": "Молоко", "ok": True, "how": "kept"}],
              "page_totals": [{"kind": "total", "label": "Итого", "amount": 345}]}
    assert not phonecart.accept_report(report).get("stale")
    current = cartrun.get("magnit")
    assert current.link == link
    assert current.total and current.total.sum == 345


@pytest.fixture
def order_basket(prepared_basket, monkeypatch):
    basket, _milk, _apples, lines, stamp = prepared_basket
    repo.set_setting("basket:last", str(basket))
    monkeypatch.setattr(cartrun, "networks", lambda: ["magnit", "vkusvill"])
    return basket, lines, stamp


def order_message(basket, stamp, install, selection, run, store="magnit", initial=False):
    order_run = {"install": install, "selection": selection, "run": run}
    if initial:
        order_run["initial"] = True
    return {"store": store, "basket": basket, "basket_stamp": stamp,
            "stamp": stamp, "order_run": order_run}


def test_old_selection_and_delayed_initial_cannot_replace_new(order_basket):
    basket, lines, stamp = order_basket
    install = "a" * 32
    old = order_message(basket, stamp, install, 1, 1)
    new = order_message(basket, stamp, install, 2, 2)
    assert not phonecart.progress(order_message(basket, stamp, install, 1, 1, initial=True)).get("stale")
    assert not phonecart.progress(order_message(basket, stamp, install, 2, 2, initial=True)).get("stale")
    repo.set_setting(phonecart.REPORT_KEY + "magnit", "new report")
    assert phonecart.progress(order_message(basket, stamp, install, 1, 1, initial=True))["stale"]
    assert phonecart.progress(old)["stale"]
    assert phonecart.accept_report({**old, "items": [{"name": "Старое", "ok": True}]})["stale"]
    assert repo.get_setting(phonecart.REPORT_KEY + "magnit") == "new report"
    with pytest.raises(cartrun.StaleBasket):
        cartrun.accept({**old, "landed": ["Старое"]})
    with pytest.raises(ValueError, match="Корзина изменилась"):
        phonecart.plan({**old, "background": True, "lines": lines})
    assert phonecart.plan({**new, "background": True, "lines": lines})["basket_complete"]


def test_retry_is_ordered_per_store_and_old_run_is_rejected(order_basket):
    basket, _lines, stamp = order_basket
    install = "b" * 32
    for store, run in (("magnit", 1), ("vkusvill", 2), ("magnit", 3)):
        assert not phonecart.progress(order_message(basket, stamp, install, 4, run, store, True)).get("stale")
    assert phonecart.progress(order_message(basket, stamp, install, 4, 1, initial=True))["stale"]
    assert phonecart.accept_report({**order_message(basket, stamp, install, 4, 1),
                                    "items": [{"name": "Старое", "ok": True}]})["stale"]
    assert not phonecart.progress(order_message(basket, stamp, install, 4, 2, "vkusvill")).get("stale")
    assert not phonecart.progress(order_message(basket, stamp, install, 4, 3)).get("stale")
    # Новый выбор начинает свои попытки заново, даже если их число меньше старого.
    assert not phonecart.progress(order_message(basket, stamp, install, 5, 1, initial=True)).get("stale")


def test_malformed_order_identity_cannot_register_or_replace_current(order_basket):
    basket, _lines, stamp = order_basket
    valid = order_message(basket, stamp, "f" * 32, 1, 1, initial=True)
    assert not phonecart.progress(valid).get("stale")
    for identity in (
        {"install": "x", "selection": 2, "run": 2, "initial": True},
        {"install": "f" * 32, "selection": True, "run": 2, "initial": True},
        {"install": "f" * 32, "selection": 2, "run": 0, "initial": True},
        None,
    ):
        assert phonecart.progress({**valid, "order_run": identity})["stale"]
    assert not phonecart.progress(order_message(basket, stamp, "f" * 32, 1, 1)).get("stale")


def test_other_install_and_legacy_client_are_not_blocked(order_basket):
    basket, _lines, stamp = order_basket
    first, second = "c" * 32, "d" * 32
    assert not phonecart.progress(order_message(basket, stamp, first, 900, 1, initial=True)).get("stale")
    assert not phonecart.progress(order_message(basket, stamp, second, 1, 1, initial=True)).get("stale")
    assert phonecart.progress(order_message(basket, stamp, first, 900, 1, initial=True))["stale"]
    assert not phonecart.progress(order_message(basket, stamp, first, 901, 2, initial=True)).get("stale")
    assert not phonecart.progress({"store": "magnit", "basket": basket, "stamp": stamp}).get("stale")


def test_new_selection_waits_for_already_started_report(order_basket, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from app.catalog import store as catalog_store

    basket, _lines, stamp = order_basket
    install = "e" * 32
    assert not phonecart.progress(order_message(basket, stamp, install, 1, 1, initial=True)).get("stale")
    entered, release = threading.Event(), threading.Event()

    def slow_learn(_report):
        entered.set()
        assert release.wait(5)

    monkeypatch.setattr(phonecart, "_learn", slow_learn)
    monkeypatch.setattr(phonecart, "_bind", lambda *_a, **_kw: 0)
    monkeypatch.setattr(phonecart, "_stock", lambda *_a, **_kw: None)
    monkeypatch.setattr(phonecart, "_cart_prices", lambda *_a, **_kw: None)
    monkeypatch.setattr(catalog_store, "mark_device", lambda *_a, **_kw: None)
    old = {**order_message(basket, stamp, install, 1, 1),
           "items": [{"name": "Молоко", "ok": True, "how": "kept"}]}
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(phonecart.accept_report, old)
        assert entered.wait(5)
        newer = pool.submit(phonecart.progress, order_message(basket, stamp, install, 2, 2, initial=True))
        assert not newer.done()
        release.set()
        assert not first.result(timeout=10).get("stale")
        assert not newer.result(timeout=10).get("stale")
    assert phonecart.accept_report(old)["stale"]


def test_parallel_manual_retries_leave_only_newest_run_current(order_basket):
    from concurrent.futures import ThreadPoolExecutor

    basket, _lines, stamp = order_basket
    install = "a1" * 16
    first = order_message(basket, stamp, install, 1, 1, initial=True)
    second = order_message(basket, stamp, install, 1, 2, initial=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(phonecart.progress, [first, second]))
    assert any(not result.get("stale") for result in results)
    assert phonecart.progress(first)["stale"]
    assert phonecart.accept_report({
        **order_message(basket, stamp, install, 1, 1),
        "items": [{"name": "Старая попытка", "ok": True}],
    })["stale"]
    assert not phonecart.progress(order_message(basket, stamp, install, 1, 2)).get("stale")


def test_plan_twins_do_not_mix_different_orders_with_same_ask(order_basket, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    basket, _lines, stamp = order_basket
    install = "a2" * 16
    entered, release = threading.Event(), threading.Event()

    def plan(body):
        selection = body["order_run"]["selection"]
        if selection == 1:
            entered.set()
            assert release.wait(5)
        return {"selection": selection}

    monkeypatch.setattr(phonecart, "_plan", plan)
    old = {**order_message(basket, stamp, install, 1, 1), "ask": 123}
    new = {**order_message(basket, stamp, install, 2, 2), "ask": 123}
    with ThreadPoolExecutor(max_workers=2) as pool:
        old_result = pool.submit(phonecart.plan, old)
        try:
            assert entered.wait(5)
            assert pool.submit(phonecart.plan, new).result(timeout=2) == {"selection": 2}
        finally:
            release.set()
        assert old_result.result(timeout=5) == {"selection": 1}


def test_partial_report_cannot_confirm_full_basket(monkeypatch):
    node = shutil.which("node")
    if not node or not (ROOT / "node_modules/tsx").exists():
        pytest.skip("Нужны Node.js и зависимости проекта")

    items = [{"product_id": 1, "qty": 1}, {"product_id": 2, "qty": 1}]
    full_stamp = cartrun._stamp(items)
    share_stamp = phonecart._stamp(None, custom_lines=[
        {"product_id": 1, "name": "Молоко", "qty": 1, "unit": "pcs"},
    ])
    assert share_stamp != full_stamp
    now = datetime.now().isoformat(timespec="seconds")
    row = cartrun.Row(
        code="vkusvill", state=cartrun.DONE, by=cartrun.DEVICE,
        stamp=share_stamp, basket_id=1, planned=1, landed=["Молоко"],
        finished_at=now, total=Total(sum=123, source=NETWORK, at=now),
        link="https://vkusvill.ru/cart/?share=test",
    )
    monkeypatch.setattr(cartrun, "_all", lambda: {"vkusvill": row.as_dict()})
    monkeypatch.setattr(spa_api.store_accounts, "connections", lambda: [])
    monkeypatch.setattr(spa_api.location, "moved_at", lambda: None)
    quote = spa_api._serialize_quotes([SimpleNamespace(code="vkusvill")], None)["vkusvill"]
    assert quote["items_confirmed"] and quote["totals_usable"]
    assert quote["stamp"] == share_stamp

    script = r"""
import fs from 'node:fs';
import { confirmedCart, currentLink } from './client/utils/checkout.ts';
import { optimize } from './src/optimizer.ts';
const {quote, full, part} = JSON.parse(fs.readFileSync(0, 'utf8'));
const store = {id: 1, code: 'vkusvill', name: 'ВкусВилл', delivery_fee: 0,
  free_delivery_from: 0, min_order: 0, connector_type: 'test'};
const lines = [{product_id: 1, name: 'Молоко', title: 'Молоко', unit: 'pcs', qty: 1,
  prices: {vkusvill: 200}, in_stock: {}, notes: {}, adjust: {}}];
const total = stamp => optimize({lines, stores: [store], offers: new Map(), cards: [],
  baseline: 0, handover: {}, penalty: 0, storeQuotes: {vkusvill: quote},
  basketStamp: stamp})[0].total;
console.log(JSON.stringify({
  fullConfirmed: confirmedCart(quote, full, 1),
  partConfirmed: confirmedCart(quote, part, 1),
  fullLink: currentLink('vkusvill', quote, full, false, 1, 1),
  partLink: currentLink('vkusvill', quote, part, false, 1, 1),
  differentBasketLink: currentLink('vkusvill', quote, part, false, 1, 2),
  fullTotal: total(full),
  partTotal: total(part),
}));
"""
    result = subprocess.run(
        [node, "--import", "tsx", "--input-type=module", "--eval", script],
        cwd=ROOT, input=json.dumps({"quote": quote, "full": full_stamp, "part": share_stamp}),
        capture_output=True, text=True, encoding="utf-8", timeout=20, check=True,
    )
    assert json.loads(result.stdout) == {
        "fullConfirmed": False, "partConfirmed": True,
        "fullLink": None, "partLink": row.link, "differentBasketLink": None,
        "fullTotal": 200, "partTotal": 123,
    }
