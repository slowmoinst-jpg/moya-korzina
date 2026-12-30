"""Контракт телефонного наряда при выборе «если нет — беру это».

Запускать из корня проекта, с test module в tests/ или с проектом в PYTHONPATH.
Все данные создаются в pytest tmp_path, сетевые соединения запрещены.
"""
from __future__ import annotations

import socket
import sqlite3

import pytest

from app import api, cartrun, cartstatus, config, db, phonecart, repo, service
from app.catalog import refresh
from app import matcher
from app.models import Product


@pytest.fixture
def basket(tmp_path, monkeypatch):
    """A: исходное молоко, B: выбранное запасное, C: ещё один исходный товар."""
    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(config, "db_path", lambda: str(tmp_path / "basket.db"))
    # История цен каталога не нужна этим тестам и не должна открыть общую базу.
    monkeypatch.setattr(service, "price_suspect", lambda *_a, **_k: None)

    def no_network(*_args, **_kwargs):
        raise AssertionError("Тесту не нужна сеть")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket.socket, "connect_ex", no_network)
    db.init_db()

    names = {
        "a": "Молоко Простоквашино 2,5% 930 мл",
        "b": "Молоко Простоквашино 3,2% 930 мл",
        "c": "Молоко Домик в деревне 2,5% 930 мл",
    }
    pids = {
        key: repo.upsert_product(Product(None, name, unit="pcs"))
        for key, name in names.items()
    }
    # В Магните A и C отсутствуют, B есть. Во ВкусВилле все три в наличии.
    skus = {
        "magnit": {"a": "10001", "b": "10002", "c": "10003"},
        "vkusvill": {"a": "20001", "b": "20002", "c": "20003"},
    }
    store_products = {}
    for code, store_skus in skus.items():
        shop = repo.get_store(code)
        for key, sku in store_skus.items():
            sp = repo.upsert_store_product(shop.id, sku, names[key], unit="pcs")
            repo.confirm_mapping(pids[key], sp, confirmed=True)
            available = code != "magnit" or key == "b"
            repo.save_price(sp, 80.0 if key != "b" else 92.0, in_stock=available)
            store_products[code, key] = sp

    bid = repo.create_basket("Неделя")
    repo.set_basket_item(bid, pids["a"], 2)
    repo.set_basket_fallback(bid, pids["a"], pids["b"])
    repo.set_setting("basket:last", str(bid))
    return {"id": bid, "pid": pids, "name": names, "sku": skus, "sp": store_products}


def line(basket, key, qty, expected=None):
    item = {
        "product_id": basket["pid"][key],
        "name": basket["name"][key],
        "unit": "pcs",
        "qty": qty,
    }
    if expected is not None:
        item["expected_product_id"] = basket["pid"][expected]
    return item


def request_for(basket, code, lines):
    return {"store": code, "basket": basket["id"], "lines": lines, "background": True}


def assert_one_row(plan, sku, qty):
    assert plan["ok"] is True
    assert not plan["unknown"]
    assert len(plan["lines"]) == 1
    row = plan["lines"][0]
    assert row["sku"] == sku
    assert row["qty"] == pytest.approx(qty)
    assert row["clicks"] == qty


def assert_original_fallback(basket):
    rows = {row["product_id"]: row for row in repo.basket_items(basket["id"])}
    assert rows[basket["pid"]["a"]]["qty"] == 2
    assert rows[basket["pid"]["a"]]["fallback_product_id"] == basket["pid"]["b"]


@pytest.fixture
def guard_side_effects(monkeypatch):
    return _guard(monkeypatch)


@pytest.mark.parametrize("with_expected", [False, True], ids=["legacy", "expected-id"])
@pytest.mark.parametrize(
    "code,expected_key",
    [("magnit", "b"), ("vkusvill", "a")],
    ids=["missing-take-fallback", "available-keep-original"],
)
def test_original_line_gets_actual_product_sku(basket, code, expected_key, with_expected):
    """Один и тот же A: в Магните B, во ВкусВилле A; количество сохраняется."""
    raw = line(basket, "a", 2, expected_key if with_expected else None)
    plan = phonecart.plan(request_for(basket, code, [raw]))
    assert_one_row(plan, basket["sku"][code][expected_key], 2)
    assert plan["lines"][0]["product_id"] == basket["pid"][expected_key]
    assert plan.get("has_fallbacks") is True
    assert_original_fallback(basket)


@pytest.mark.parametrize("code,expected_key", [("magnit", "b"), ("vkusvill", "a")])
def test_whole_basket_flags_fallback_even_if_not_used(basket, monkeypatch, code, expected_key):
    """Без переданного списка тоже сообщаем о запасном, даже когда A есть."""
    monkeypatch.setattr(phonecart, "_link", lambda *_a, **_k: {
        "linked": 0, "recent": 0, "later": 0,
    })
    plan = phonecart.plan({"store": code, "basket": basket["id"], "background": True})
    assert_one_row(plan, basket["sku"][code][expected_key], 2)
    assert plan.get("has_fallbacks") is True


def test_two_network_shares_use_their_own_actual_products(basket):
    """Разбиение: A → B в Магните, C остаётся C во ВкусВилле."""
    repo.set_basket_item(basket["id"], basket["pid"]["c"], 1)
    repo.set_basket_fallback(basket["id"], basket["pid"]["c"], basket["pid"]["b"])
    result = phonecart.plans({
        "basket": basket["id"],
        "stores": ["magnit", "vkusvill"],
        "background": True,
        "lines_by_store": {
            "magnit": [line(basket, "a", 2, "b")],
            "vkusvill": [line(basket, "c", 1, "c")],
        },
    })
    magnit = result["plans"]["magnit"]
    vkusvill = result["plans"]["vkusvill"]
    assert_one_row(magnit, basket["sku"]["magnit"]["b"], 2)
    assert_one_row(vkusvill, basket["sku"]["vkusvill"]["c"], 1)
    assert magnit.get("has_fallbacks") is True
    assert vkusvill.get("has_fallbacks") is True
    assert_original_fallback(basket)


@pytest.mark.parametrize(
    "initial_stock,changed_stock,previous",
    [(False, True, "b"), (True, False, "a")],
    ids=["original-returns", "original-disappears"],
)
def test_stale_expected_product_refuses_before_write_or_search(
    basket, monkeypatch, initial_stock, changed_stock, previous
):
    """Повтор старого выбора после изменения наличия не выдаёт другой товар."""
    sp = basket["sp"]["magnit", "a"]
    repo.save_price(sp, 80.0, in_stock=initial_stock)
    body = request_for(basket, "magnit", [line(basket, "a", 2, previous)])
    initial = phonecart.plan(body)
    assert_one_row(initial, basket["sku"]["magnit"][previous], 2)

    repo.save_price(sp, 80.0, in_stock=changed_stock)
    assert cartstatus.status(basket["pid"]["a"], "magnit") == (
        cartstatus.HAVE if changed_stock else cartstatus.GONE
    )

    # Подключаем запрет только после подготовки и изменения тестовой базы.
    writes, searches = _guard(monkeypatch)
    with pytest.raises((ValueError, api.Refused)):
        phonecart.plan({**body, "background": False})
    assert writes == []
    assert searches == []


def _guard(monkeypatch):
    """Та же защита, что у фикстуры: удобна после смены тестового наличия."""
    writes = []
    searches = []
    original_connect = sqlite3.connect

    def guarded_connect(*args, **kwargs):
        conn = original_connect(*args, **kwargs)

        def authorize(operation, arg1, arg2, _database, _trigger):
            if operation in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
                writes.append((operation, arg1, arg2))
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        conn.set_authorizer(authorize)
        return conn

    def forbid_search(*_args, **_kwargs):
        searches.append(True)
        raise AssertionError("Поиск начался до отказа")

    monkeypatch.setattr(sqlite3, "connect", guarded_connect)
    monkeypatch.setattr(phonecart, "_link", forbid_search)
    monkeypatch.setattr(phonecart, "_search_lines", forbid_search)
    monkeypatch.setattr(phonecart, "_ask_later", forbid_search)
    monkeypatch.setattr(matcher, "auto_match", forbid_search)
    monkeypatch.setattr(refresh, "resolve", forbid_search)
    monkeypatch.setattr(refresh, "adopt", forbid_search)
    return writes, searches


def test_expected_mismatch_cannot_return_partial_plan_for_two_networks(
    basket, guard_side_effects
):
    """Ошибка одной доли не выдаёт неполный наряд этой сети и не ищет товары."""
    writes, searches = guard_side_effects
    body = {
        "basket": basket["id"],
        "stores": ["vkusvill", "magnit"],
        "background": True,
        "lines_by_store": {
            "vkusvill": [line(basket, "a", 2, "a")],
            # Сейчас фактически B, но клиент ещё ожидает A.
            "magnit": [line(basket, "a", 2, "a")],
        },
    }
    try:
        result = phonecart.plans(body)
    except (ValueError, api.Refused):
        result = None  # Допустим и отказ всего пакета.
    if result is not None:
        bad = result["plans"]["magnit"]
        assert bad.get("ok") is False
        assert not bad.get("lines")
        assert_one_row(result["plans"]["vkusvill"], basket["sku"]["vkusvill"]["a"], 2)
    assert writes == []
    assert searches == []


@pytest.mark.parametrize("second", ["b", "c"], ids=["fallback-already-in-basket", "two-fallbacks"])
def test_same_sku_adds_both_quantities_and_repeat_is_stable(basket, second):
    """A → B и B, либо A → B и C → B: один SKU с суммой, повтор без удвоения."""
    repo.set_basket_item(basket["id"], basket["pid"][second], 3)
    if second == "c":
        repo.set_basket_fallback(basket["id"], basket["pid"]["c"], basket["pid"]["b"])
    body = request_for(basket, "magnit", [
        line(basket, "a", 2, "b"),
        line(basket, second, 3, "b"),
    ])
    first = phonecart.plan(body)
    repeated = phonecart.plan(body)
    for plan in (first, repeated):
        assert_one_row(plan, basket["sku"]["magnit"]["b"], 5)
        assert plan.get("has_fallbacks") is True
        assert plan["lines"][0]["product_id"] == basket["pid"]["b"]
    assert first["stamp"] == repeated["stamp"]
    assert_original_fallback(basket)
    items = {row["product_id"]: row for row in repo.basket_items(basket["id"])}
    assert items[basket["pid"][second]]["qty"] == 3
    if second == "c":
        assert items[basket["pid"]["c"]]["fallback_product_id"] == basket["pid"]["b"]


def test_legacy_retry_rechecks_availability_and_retains_fallback_flag(basket):
    """Старый клиент без expected_product_id получает актуальный артикул."""
    body = request_for(basket, "magnit", [line(basket, "a", 2)])
    before = phonecart.plan(body)
    assert_one_row(before, basket["sku"]["magnit"]["b"], 2)
    repo.save_price(basket["sp"]["magnit", "a"], 80.0, in_stock=True)
    after = phonecart.plan(body)
    assert_one_row(after, basket["sku"]["magnit"]["a"], 2)
    assert after.get("has_fallbacks") is True
    assert_original_fallback(basket)


def test_mismatch_after_valid_line_never_returns_a_partial_single_store_plan(basket, monkeypatch):
    """Вторая строка устарела: не выдавать наряд только по первой."""
    repo.set_basket_item(basket["id"], basket["pid"]["b"], 3)
    body = request_for(basket, "magnit", [
        line(basket, "b", 3, "b"),
        line(basket, "a", 2, "a"),  # По актуальному наличию вместо A выбран B.
    ])
    writes, searches = _guard(monkeypatch)
    with pytest.raises((ValueError, api.Refused)):
        phonecart.plan({**body, "background": False})
    assert writes == []
    assert searches == []


@pytest.mark.parametrize("invalid", ["wrong_qty", "wrong_unit", "foreign", "duplicate", "no_basket",
                                    "fractional_basket", "boolean_expected", "nan_qty"])
def test_expected_id_requires_unchanged_original_rows(basket, monkeypatch, invalid):
    """Новый запрос не может заказать чужую строку или изменить её количество."""
    raw = line(basket, "a", 2, "a")
    body = request_for(basket, "vkusvill", [raw])
    if invalid == "wrong_qty":
        raw["qty"] = 3
    elif invalid == "wrong_unit":
        raw["unit"] = "kg"
    elif invalid == "foreign":
        body["lines"] = [line(basket, "b", 2, "b")]  # B есть в БД, но не в корзине.
    elif invalid == "duplicate":
        body["lines"].append(line(basket, "a", 2))  # Дубль без expected не должен обойти проверку.
    elif invalid == "no_basket":
        del body["basket"]
    elif invalid == "fractional_basket":
        body["basket"] = basket["id"] + 0.5
    elif invalid == "boolean_expected":
        raw["expected_product_id"] = True
    else:
        raw["qty"] = float("nan")
    writes, searches = _guard(monkeypatch)
    with pytest.raises((ValueError, api.Refused)):
        phonecart.plan({**body, "background": False})
    assert writes == []
    assert searches == []


def test_fallback_flag_also_covers_unselected_basket_row(basket):
    """У выбранной доли нет fallback, но он есть у другой строки той же корзины."""
    repo.set_basket_item(basket["id"], basket["pid"]["b"], 3)
    result = phonecart.plan(request_for(basket, "vkusvill", [line(basket, "b", 3, "b")]))
    assert_one_row(result, basket["sku"]["vkusvill"]["b"], 3)
    assert result.get("has_fallbacks") is True


def test_outdated_fallback_price_is_not_returned_as_fresh(basket):
    """Старый снимок B не запрещает известный SKU, но не становится новой ценой."""
    from datetime import datetime, timedelta

    old = (datetime.now() - timedelta(days=7)).isoformat(timespec="seconds")
    with repo.get_conn() as conn:
        conn.execute("UPDATE store_prices SET fetched_at=? WHERE store_product_id=?",
                     (old, basket["sp"]["magnit", "b"]))
        conn.commit()
    assert cartstatus.status(basket["pid"]["a"], "magnit") == cartstatus.GONE
    assert cartstatus.status(basket["pid"]["b"], "magnit") == cartstatus.NO_DATA
    plan = phonecart.plan(request_for(basket, "magnit", [line(basket, "a", 2, "b")]))
    assert_one_row(plan, basket["sku"]["magnit"]["b"], 2)
    assert plan["lines"][0]["price"] is None
    assert plan["total"] is None
    assert plan.get("has_fallbacks") is True


def test_an_unpriced_fallback_does_not_produce_a_partial_total(basket):
    from datetime import datetime, timedelta

    repo.set_basket_item(basket["id"], basket["pid"]["c"], 1)
    repo.save_price(basket["sp"]["magnit", "c"], 80.0, in_stock=True)
    old = (datetime.now() - timedelta(days=7)).isoformat(timespec="seconds")
    with repo.get_conn() as conn:
        conn.execute("UPDATE store_prices SET fetched_at=? WHERE store_product_id=?",
                     (old, basket["sp"]["magnit", "b"]))
        conn.commit()
    plan = phonecart.plan(request_for(basket, "magnit", [
        line(basket, "a", 2, "b"), line(basket, "c", 1, "c"),
    ]))
    assert plan["ok"] is True
    by_sku = {row["sku"]: row for row in plan["lines"]}
    assert by_sku[basket["sku"]["magnit"]["b"]]["price"] is None
    assert by_sku[basket["sku"]["magnit"]["c"]]["price"] is not None
    assert plan["total"] is None


def test_price_from_another_mapping_cannot_price_the_fallback_sku(basket):
    """Цена заглушки не относится к настоящему артикулу той же позиции."""
    shop = repo.get_store("magnit")
    stub = repo.upsert_store_product(shop.id, "hist-old-price", basket["name"]["b"], unit="pcs")
    repo.confirm_mapping(basket["pid"]["b"], stub, confirmed=True)
    repo.save_price(stub, 10.0, in_stock=True)
    assert repo.confirmed_mapping(basket["pid"]["b"], shop.id)["id"] == stub
    assert repo.confirmed_mapping(basket["pid"]["b"], shop.id, real_only=True)["id"] != stub
    # B как отдельная исходная строка, а не запасная для A.
    repo.set_basket_item(basket["id"], basket["pid"]["b"], 2)
    plan = phonecart.plan(request_for(basket, "magnit", [line(basket, "b", 2, "b")]))
    assert_one_row(plan, basket["sku"]["magnit"]["b"], 2)
    assert plan["lines"][0]["price"] is None
    assert plan["total"] is None


def test_fallback_known_only_through_another_sku_is_refused(basket, monkeypatch):
    """Наличие заглушки не подтверждает старую реальную карточку запасного."""
    shop = repo.get_store("magnit")
    stub = repo.upsert_store_product(shop.id, "hist-old-price", basket["name"]["b"], unit="pcs")
    repo.confirm_mapping(basket["pid"]["b"], stub, confirmed=True)
    repo.save_price(stub, 10.0, in_stock=True)
    assert repo.confirmed_mapping(basket["pid"]["b"], shop.id)["id"] == stub
    assert repo.confirmed_mapping(basket["pid"]["b"], shop.id, real_only=True)["id"] != stub
    writes, searches = _guard(monkeypatch)
    with pytest.raises((ValueError, api.Refused)):
        phonecart.plan(request_for(basket, "magnit", [line(basket, "a", 2, "b")]))
    assert writes == []
    assert searches == []


def test_changed_availability_during_plan_is_refused(basket, monkeypatch):
    """Пока рассчитывали наряд, A появился: старый выбор B нельзя выдавать."""
    priced = api._priced

    def appeared(lines, code):
        result = priced(lines, code)
        repo.save_price(basket["sp"]["magnit", "a"], 80.0, in_stock=True)
        return result

    monkeypatch.setattr(api, "_priced", appeared)
    body = request_for(basket, "magnit", [line(basket, "a", 2, "b")])
    with pytest.raises((ValueError, api.Refused)):
        phonecart.plan(body)


def test_no_fallback_flag_when_basket_has_none(basket):
    repo.set_basket_fallback(basket["id"], basket["pid"]["a"], None)
    plan = phonecart.plan(request_for(basket, "vkusvill", [line(basket, "a", 2, "a")]))
    assert_one_row(plan, basket["sku"]["vkusvill"]["a"], 2)
    assert plan.get("has_fallbacks") is False


@pytest.mark.parametrize("batched", [False, True], ids=["single", "batch"])
def test_device_door_returns_conflict_without_partial_plan_or_side_effects(
    basket, guard_side_effects, monkeypatch, batched
):
    from flask import Flask
    from app.web import api as web_api

    writes, searches = guard_side_effects
    app = Flask(__name__)
    app.register_blueprint(web_api.bp)
    # Замок отдельно проверяется существующими тестами API; здесь только наряд.
    monkeypatch.setattr(web_api, "_authenticate", lambda _body: "test-workspace")
    stale = line(basket, "a", 2, "a")  # В Магните сейчас фактически B.
    if batched:
        path = "/api/device/cartplans"
        body = {"basket": basket["id"], "stores": ["vkusvill", "magnit"],
                "lines_by_store": {"vkusvill": [line(basket, "a", 2, "a")],
                                   "magnit": [stale]}}
    else:
        path = "/api/device/cartplan"
        body = request_for(basket, "magnit", [stale])
    response = app.test_client().post(path, json=body)
    assert response.status_code == 409
    assert response.get_json()["ok"] is False
    assert not response.get_json().get("lines")
    assert writes == []
    assert searches == []


def test_batch_checks_all_expected_products_before_searching_first_store(basket, guard_side_effects):
    """Первая сеть запросила всю корзину, но вторая передала устаревший выбор."""
    writes, searches = guard_side_effects
    body = {"basket": basket["id"], "stores": ["vkusvill", "magnit"], "background": False,
            "lines_by_store": {"magnit": [line(basket, "a", 2, "a")]}}
    with pytest.raises((ValueError, api.Refused)):
        phonecart.plans(body)
    assert writes == []
    assert searches == []


def test_stale_unavailability_of_original_does_not_justify_fallback(basket, monkeypatch):
    """Старое «нет в наличии» не подтверждает, что сейчас надо брать B."""
    from datetime import datetime, timedelta

    old = (datetime.now() - timedelta(days=7)).isoformat(timespec="seconds")
    with repo.get_conn() as conn:
        conn.execute("UPDATE store_prices SET fetched_at=? WHERE store_product_id=?",
                     (old, basket["sp"]["magnit", "a"]))
        conn.commit()
    assert cartstatus.status(basket["pid"]["a"], "magnit") == cartstatus.NO_DATA
    writes, searches = _guard(monkeypatch)
    with pytest.raises((ValueError, api.Refused)):
        phonecart.plan(request_for(basket, "magnit", [line(basket, "a", 2, "b")]))
    assert writes == []
    assert searches == []


def test_two_weighted_fallbacks_keep_each_lines_pack_rounding(basket):
    """Два товара по 0,5 кг с одной заменой по 400 г: четыре упаковки, а не три."""
    shop = repo.get_store("magnit")
    names = {"first": "Сыр Альфа весовой", "second": "Сыр Бета весовой",
             "spare": "Сыр Гамма весовой"}
    ids = {key: repo.upsert_product(Product(None, name, unit="kg"))
           for key, name in names.items()}
    for key, sku in (("first", "31001"), ("second", "31002"), ("spare", "31003")):
        sp = repo.upsert_store_product(shop.id, sku, names[key] + " 400 г", weight_g=400, unit="pcs")
        repo.confirm_mapping(ids[key], sp, confirmed=True)
        repo.save_price(sp, 180.0, in_stock=(key == "spare"))
    for key in ("first", "second"):
        repo.set_basket_item(basket["id"], ids[key], 0.5)
        repo.set_basket_fallback(basket["id"], ids[key], ids["spare"])
    body = request_for(basket, "magnit", [
        {"product_id": ids[key], "name": names[key], "unit": "kg", "qty": 0.5,
         "expected_product_id": ids["spare"], "expected_sku": "31003"}
        for key in ("first", "second")
    ])
    result = phonecart.plan(body)
    assert result["ok"] is True and not result["unknown"]
    assert len(result["lines"]) == 1
    row = result["lines"][0]
    assert row["sku"] == "31003"
    assert row["qty"] == pytest.approx(1.0)
    assert row["per"] == "kg" and row["pack_g"] == 400
    assert row["clicks"] == 4
    assert len(row["product_ids"]) == 2


@pytest.mark.parametrize("code,actual", [("magnit", "b"), ("vkusvill", "a")])
def test_expected_sku_accepts_the_current_real_mapping(basket, code, actual):
    raw = line(basket, "a", 2, actual)
    raw["expected_sku"] = basket["sku"][code][actual]
    result = phonecart.plan(request_for(basket, code, [raw]))
    assert_one_row(result, raw["expected_sku"], 2)


def test_expected_sku_is_optional_independently_of_expected_product_id(basket):
    raw = line(basket, "a", 2)
    raw["expected_sku"] = basket["sku"]["magnit"]["b"]
    result = phonecart.plan(request_for(basket, "magnit", [raw]))
    assert_one_row(result, raw["expected_sku"], 2)


@pytest.mark.parametrize("invalid", [None, "", "  ", 42, True, [], " 10002 ", "99999"])
def test_bad_expected_sku_alone_is_refused_before_search_or_write(basket, monkeypatch, invalid):
    """expected_sku сам включает проверку даже без expected_product_id."""
    raw = line(basket, "a", 2)
    raw["expected_sku"] = invalid
    writes, searches = _guard(monkeypatch)
    with pytest.raises((ValueError, api.Refused)) as rejected:
        phonecart.plan({**request_for(basket, "magnit", [raw]), "background": False})
    if isinstance(rejected.value, api.Refused):
        assert rejected.value.status == 409
    assert writes == []
    assert searches == []


@pytest.mark.parametrize("invalid", [None, "", "  ", 42, True, [], "other-sku"])
def test_device_door_returns_409_for_invalid_expected_sku(basket, monkeypatch, invalid):
    from flask import Flask
    from app.web import api as web_api

    app = Flask(__name__)
    app.register_blueprint(web_api.bp)
    monkeypatch.setattr(web_api, "_authenticate", lambda _body: "test-workspace")
    raw = line(basket, "a", 2)
    raw["expected_sku"] = invalid
    writes, searches = _guard(monkeypatch)
    response = app.test_client().post("/api/device/cartplan", json=request_for(basket, "magnit", [raw]))
    assert response.status_code == 409
    assert response.get_json()["ok"] is False and not response.get_json().get("lines")
    assert writes == [] and searches == []


def test_changed_sku_for_the_same_product_is_refused(basket, monkeypatch):
    raw = line(basket, "a", 2, "b")
    raw["expected_sku"] = basket["sku"]["magnit"]["b"]
    body = request_for(basket, "magnit", [raw])
    assert_one_row(phonecart.plan(body), raw["expected_sku"], 2)
    shop = repo.get_store("magnit")
    replacement = repo.upsert_store_product(shop.id, "10004", basket["name"]["b"], unit="pcs")
    repo.confirm_mapping(basket["pid"]["b"], replacement, confirmed=True)
    repo.save_price(replacement, 95.0, in_stock=True)
    assert repo.confirmed_mapping(basket["pid"]["b"], shop.id, real_only=True)["sku"] == "10004"
    writes, searches = _guard(monkeypatch)
    with pytest.raises((ValueError, api.Refused)) as rejected:
        phonecart.plan(body)
    if isinstance(rejected.value, api.Refused):
        assert rejected.value.status == 409
    assert writes == []
    assert searches == []


def test_device_door_returns_409_when_same_products_sku_changed(basket, monkeypatch):
    from flask import Flask
    from app.web import api as web_api

    raw = line(basket, "a", 2, "b")
    raw["expected_sku"] = basket["sku"]["magnit"]["b"]
    shop = repo.get_store("magnit")
    sp = repo.upsert_store_product(shop.id, "10004", basket["name"]["b"], unit="pcs")
    repo.confirm_mapping(basket["pid"]["b"], sp, confirmed=True)
    repo.save_price(sp, 95.0, in_stock=True)
    app = Flask(__name__)
    app.register_blueprint(web_api.bp)
    monkeypatch.setattr(web_api, "_authenticate", lambda _body: "test-workspace")
    writes, searches = _guard(monkeypatch)
    response = app.test_client().post("/api/device/cartplan", json=request_for(basket, "magnit", [raw]))
    assert response.status_code == 409
    assert response.get_json()["ok"] is False and not response.get_json().get("lines")
    assert writes == [] and searches == []


def test_expected_original_sku_is_refused_if_availability_is_from_a_stub(basket, monkeypatch):
    """Заглушка HAVE не подтверждает настоящий SKU, который уже GONE."""
    shop = repo.get_store("vkusvill")
    repo.save_price(basket["sp"]["vkusvill", "a"], 80.0, in_stock=False)
    stub = repo.upsert_store_product(shop.id, "hist-original", basket["name"]["a"], unit="pcs")
    repo.confirm_mapping(basket["pid"]["a"], stub, confirmed=True)
    repo.save_price(stub, 80.0, in_stock=True)
    assert cartstatus.status(basket["pid"]["a"], "vkusvill") == cartstatus.HAVE
    assert repo.confirmed_mapping(basket["pid"]["a"], shop.id)["id"] == stub
    raw = line(basket, "a", 2, "a")
    raw["expected_sku"] = basket["sku"]["vkusvill"]["a"]
    writes, searches = _guard(monkeypatch)
    with pytest.raises((ValueError, api.Refused)) as rejected:
        phonecart.plan({**request_for(basket, "vkusvill", [raw]), "background": False})
    if isinstance(rejected.value, api.Refused):
        assert rejected.value.status == 409
    assert writes == [] and searches == []


def test_sku_changed_during_plan_is_refused_before_delivery(basket, monkeypatch):
    """Тот же товар получил другую карточку, пока готовили ответ."""
    raw = line(basket, "a", 2, "b")
    raw["expected_sku"] = basket["sku"]["magnit"]["b"]
    old_rules = phonecart.rules

    def changed_rules(code, app_version=None):
        result = old_rules(code, app_version)
        shop = repo.get_store("magnit")
        sp = repo.upsert_store_product(shop.id, "10004", basket["name"]["b"], unit="pcs")
        repo.confirm_mapping(basket["pid"]["b"], sp, confirmed=True)
        repo.save_price(sp, 95.0, in_stock=True)
        return result

    monkeypatch.setattr(phonecart, "rules", changed_rules)
    with pytest.raises((ValueError, api.Refused)) as rejected:
        phonecart.plan(request_for(basket, "magnit", [raw]))
    if isinstance(rejected.value, api.Refused):
        assert rejected.value.status == 409


def test_sku_changed_after_search_is_refused_before_plan_is_returned(basket, monkeypatch):
    """Обновлённая во время поиска связь проверяется ещё раз перед ответом."""
    raw = line(basket, "a", 2, "b")
    raw["expected_sku"] = basket["sku"]["magnit"]["b"]
    calls = []

    def changed_search(_unresolved, _code):
        calls.append(True)
        shop = repo.get_store("magnit")
        sp = repo.upsert_store_product(shop.id, "10004", basket["name"]["b"], unit="pcs")
        repo.confirm_mapping(basket["pid"]["b"], sp, confirmed=True)
        repo.save_price(sp, 95.0, in_stock=True)
        return []

    monkeypatch.setattr(phonecart, "_search_lines", changed_search)
    with pytest.raises((ValueError, api.Refused)) as rejected:
        phonecart.plan({**request_for(basket, "magnit", [raw]), "background": False})
    assert calls == [True]
    if isinstance(rejected.value, api.Refused):
        assert rejected.value.status == 409


def test_batch_rejects_stale_expected_sku_before_first_store_search(basket, guard_side_effects):
    writes, searches = guard_side_effects
    stale = line(basket, "a", 2, "b")
    stale["expected_sku"] = "old-sku"
    body = {"basket": basket["id"], "stores": ["vkusvill", "magnit"], "background": False,
            "lines_by_store": {"magnit": [stale]}}
    with pytest.raises((ValueError, api.Refused)) as rejected:
        phonecart.plans(body)
    if isinstance(rejected.value, api.Refused):
        assert rejected.value.status == 409
    assert writes == [] and searches == []


@pytest.mark.parametrize("expected_field", ["expected_product_id", "expected_sku"])
def test_expected_line_cannot_go_to_a_different_preferred_store(basket, monkeypatch, expected_field):
    from flask import Flask
    from app.web import api as web_api

    with repo.get_conn() as conn:
        conn.execute("UPDATE basket_items SET preferred_store='magnit' WHERE basket_id=? AND product_id=?",
                     (basket["id"], basket["pid"]["a"]))
        conn.commit()
    raw = line(basket, "a", 2)
    raw[expected_field] = (basket["pid"]["a"] if expected_field == "expected_product_id"
                           else basket["sku"]["vkusvill"]["a"])
    app = Flask(__name__)
    app.register_blueprint(web_api.bp)
    monkeypatch.setattr(web_api, "_authenticate", lambda _body: "test-workspace")
    writes, searches = _guard(monkeypatch)
    response = app.test_client().post("/api/device/cartplan",
                                      json=request_for(basket, "vkusvill", [raw]))
    assert response.status_code == 409
    assert response.get_json()["ok"] is False
    assert not response.get_json().get("lines")
    assert writes == [] and searches == []


def test_retired_preferred_store_does_not_block_a_current_store(basket):
    """Скрытая отметка закрытой сети не запрещает покупку в действующей."""
    with repo.get_conn() as conn:
        conn.execute("UPDATE basket_items SET preferred_store='vprok' WHERE basket_id=? AND product_id=?",
                     (basket["id"], basket["pid"]["a"]))
        conn.commit()
    raw = line(basket, "a", 2, "a")
    raw["expected_sku"] = basket["sku"]["vkusvill"]["a"]
    result = phonecart.plan(request_for(basket, "vkusvill", [raw]))
    assert_one_row(result, raw["expected_sku"], 2)


def test_preferred_store_allows_the_expected_network(basket):
    with repo.get_conn() as conn:
        conn.execute("UPDATE basket_items SET preferred_store='magnit' WHERE basket_id=? AND product_id=?",
                     (basket["id"], basket["pid"]["a"]))
        conn.commit()
    raw = line(basket, "a", 2, "b")
    raw["expected_sku"] = basket["sku"]["magnit"]["b"]
    result = phonecart.plan(request_for(basket, "magnit", [raw]))
    assert_one_row(result, raw["expected_sku"], 2)


def test_legacy_request_does_not_require_expected_sku_or_expected_product(basket):
    with repo.get_conn() as conn:
        conn.execute("UPDATE basket_items SET preferred_store='magnit' WHERE basket_id=? AND product_id=?",
                     (basket["id"], basket["pid"]["a"]))
        conn.commit()
    result = phonecart.plan(request_for(basket, "vkusvill", [line(basket, "a", 2)]))
    assert_one_row(result, basket["sku"]["vkusvill"]["a"], 2)


@pytest.mark.parametrize("fallback", [None, 3], ids=["without-fallback", "with-fallback"])
def test_basket_stamp_tracks_active_preferred_store_without_changing_legacy_stamp(fallback):
    row = {"product_id": 1, "qty": 2, "fallback_product_id": fallback}
    options = {"link_rev": 7, "address": "Тестовый адрес", "point": "точка"}
    legacy = cartrun._stamp([row], **options)
    assert cartrun._stamp([{**row, "preferred_store": None}], **options) == legacy
    assert cartrun._stamp([{**row, "preferred_store": ""}], **options) == legacy
    assert cartrun._stamp([{**row, "preferred_store": " VPROK "}], **options) == legacy
    magnit = cartrun._stamp([{**row, "preferred_store": "magnit"}], **options)
    assert magnit != legacy
    assert magnit == cartrun._stamp([{**row, "preferred_store": " MAGNIT "}], **options)
    assert cartrun._stamp([{**row, "preferred_store": "vkusvill"}], **options) != magnit


def test_changing_preferred_store_changes_saved_basket_stamp(basket):
    initial = cartrun.stamp_of(basket["id"])
    with repo.get_conn() as conn:
        conn.execute("UPDATE basket_items SET preferred_store='vprok' WHERE basket_id=? AND product_id=?",
                     (basket["id"], basket["pid"]["a"]))
        conn.commit()
    assert cartrun.stamp_of(basket["id"]) == initial
    with repo.get_conn() as conn:
        conn.execute("UPDATE basket_items SET preferred_store='magnit' WHERE basket_id=? AND product_id=?",
                     (basket["id"], basket["pid"]["a"]))
        conn.commit()
    magnit = cartrun.stamp_of(basket["id"])
    assert magnit != initial
    with repo.get_conn() as conn:
        conn.execute("UPDATE basket_items SET preferred_store='vkusvill' WHERE basket_id=? AND product_id=?",
                     (basket["id"], basket["pid"]["a"]))
        conn.commit()
    assert cartrun.stamp_of(basket["id"]) not in (initial, magnit)
