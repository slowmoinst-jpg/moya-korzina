"""Счётчик METRO при подстановке аналога; все запросы сети подменены."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import cartfill, cartplan, collector, matcher, repo, users
from app.connectors import metro, metro_cart
from app.models import Product, StoreBreakdown, VariantLine
from app.shopbrowser import cart, driver, store as browser_store
from test_spa_fallback_link import PHONE, checkout  # noqa: F401 — общая изолированная база


def _metro_fixture(ctx, monkeypatch, *, first=2, second=3, unit="pcs", before=7, allowed=None):
    shop = repo.get_store("metro")
    with repo.get_conn() as conn:
        conn.execute("UPDATE products SET unit=? WHERE id IN (?, ?)", (unit, ctx.a, ctx.b))
        conn.commit()
    repo.set_basket_item(ctx.basket, ctx.a, first)
    repo.set_basket_item(ctx.basket, ctx.b, second)
    for pid, sku, stock in ((ctx.a, "501", False), (ctx.b, "502", True)):
        sp = repo.upsert_store_product(shop.id, sku, "Сыр 400 г", unit="pcs", weight_g=400)
        repo.confirm_mapping(pid, sp)
        repo.save_price(sp, 100, in_stock=stock)

    def line(pid, qty):
        return VariantLine(store_code="metro", store_name=shop.name, card_id=None, card_name=None,
                           product_id=pid, product_name="Сыр", qty=qty, price=200,
                           expected_product_id=ctx.b)

    part = StoreBreakdown(store_code="metro", store_name=shop.name, subtotal=400,
                          delivery=0, discount=0, total=400,
                          lines=[line(ctx.a, first), line(ctx.b, second)])
    fake = SimpleNamespace(count=before, allowed=allowed, sent=[], plans=[], reads=0)

    def read(_store_id, _user_hash):
        fake.reads += 1
        return metro_cart.Basket(lines=[{"article": 502, "count": fake.count}] if fake.count else [])

    def fill(_store_id, _user_hash, lines):
        fake.sent.append([(str(line.sku), line.qty) for line in lines])
        requested = sum(line.qty for line in lines)
        fake.count += requested if fake.allowed is None else min(requested, fake.allowed)
        return metro_cart.Basket()

    real_start = cart.start

    def start(code, phone, plan, **kwargs):
        fake.plans.append(plan)
        return real_start(code, phone, plan, **kwargs)

    monkeypatch.setattr(matcher, "refresh_prices", lambda *a, **k: None)
    monkeypatch.setattr(cartplan, "why_not", lambda _code: "")
    monkeypatch.setattr(browser_store, "load", lambda _code: {"cookies": []})
    monkeypatch.setattr(metro, "_store_id", lambda _loc: "16")
    monkeypatch.setattr(metro_cart, "writable", lambda: True)
    monkeypatch.setattr(metro_cart, "hash_of", lambda _state: "test-hash")
    monkeypatch.setattr(metro_cart, "read", read)
    monkeypatch.setattr(metro_cart, "fill", fill)
    monkeypatch.setattr(collector, "accept", lambda _result: None)
    monkeypatch.setattr(driver, "close", lambda *a: None)
    monkeypatch.setattr(cart, "start", start)
    return part, fake


@pytest.mark.parametrize("first,second,unit,count", [(2, 3, "pcs", 5),
                                                     (0.5, 0.5, "kg", 4),
                                                     (15, 15, "pcs", 30)])
def test_metro_adds_rounded_source_rows_without_losing_existing_items(checkout, monkeypatch, first, second, unit, count):
    part, fake = _metro_fixture(checkout, monkeypatch, first=first, second=second, unit=unit)
    note = cartfill.fill_store(PHONE, part, basket_id=checkout.basket)
    assert fake.sent == [[("502", count)]]
    assert fake.count == 7 + count
    assert "легло 2 из 2" in note.lower()
    rows = cart.progress("metro")["items"]
    assert len(rows) == 2 and all(row["ok"] for row in rows)
    assert sum(row["put"] for row in rows) == count


def test_metro_partial_addition_is_distributed_and_retry_sends_only_missing(checkout, monkeypatch):
    part, fake = _metro_fixture(checkout, monkeypatch, allowed=4)
    note = cartfill.fill_store(PHONE, part, basket_id=checkout.basket)
    assert fake.sent == [[("502", 5)]] and fake.count == 11
    rows = cart.progress("metro")["items"]
    assert [(row["ok"], row["put"], row["times"]) for row in rows] == [(True, 2, 2), (False, 2, 3)]
    assert "легло 1 из 2" in note.lower()
    fake.allowed = None
    assert cart.start("metro", PHONE, fake.plans[0], only=cart.failed_skus("metro"), wait=True)
    users.open_workspace(PHONE)
    assert fake.sent[-1] == [("502", 1)] and fake.count == 12
    rows = cart.progress("metro")["items"]
    assert len(rows) == 2 and all(row["ok"] for row in rows)
    assert [(row["put"], row["times"]) for row in rows] == [(2, 2), (3, 3)]


def test_metro_several_partial_retries_keep_previous_quantities(checkout, monkeypatch):
    part, fake = _metro_fixture(checkout, monkeypatch, allowed=2)
    cartfill.fill_store(PHONE, part, basket_id=checkout.basket)
    fake.allowed = 1
    for _ in range(3):
        assert cart.start("metro", PHONE, fake.plans[0], only=cart.failed_skus("metro"), wait=True)
        users.open_workspace(PHONE)
    assert fake.sent == [[("502", 5)], [("502", 3)], [("502", 2)], [("502", 1)]]
    assert fake.count == 12
    rows = cart.progress("metro")["items"]
    assert [(row["ok"], row["put"], row["times"]) for row in rows] == [(True, 2, 2), (True, 3, 3)]


def test_metro_does_not_write_when_previous_basket_cannot_be_read(checkout, monkeypatch):
    part, fake = _metro_fixture(checkout, monkeypatch)

    def unreadable(*_args):
        raise RuntimeError("fixture offline")

    monkeypatch.setattr(metro_cart, "read", unreadable)
    note = cartfill.fill_store(PHONE, part, basket_id=checkout.basket)
    assert not fake.sent and fake.count == 7
    assert "проверить" in note.lower()


def test_metro_does_not_retry_when_result_of_write_cannot_be_read(checkout, monkeypatch):
    part, fake = _metro_fixture(checkout, monkeypatch)
    read = metro_cart.read

    def unreadable_after_write(*args):
        if fake.sent:
            raise RuntimeError("fixture offline")
        return read(*args)

    monkeypatch.setattr(metro_cart, "read", unreadable_after_write)
    cartfill.fill_store(PHONE, part, basket_id=checkout.basket)
    assert fake.sent == [[("502", 5)]]
    assert all(row["unknown"] for row in cart.progress("metro")["items"])
    assert not cart.failed_skus("metro")


def test_metro_does_not_send_a_sum_above_limit(checkout, monkeypatch):
    part, fake = _metro_fixture(checkout, monkeypatch, first=20, second=11)
    note = cartfill.fill_store(PHONE, part, basket_id=checkout.basket)
    assert not fake.sent and not fake.plans
    assert "30" in note


def test_metro_does_not_merge_different_canonical_products(checkout, monkeypatch):
    ctx = checkout
    part, fake = _metro_fixture(ctx, monkeypatch)
    third = repo.upsert_product(Product(None, "Другой сыр", unit="pcs"))
    repo.set_basket_item(ctx.basket, third, 3)
    repo.confirm_mapping(third, repo.confirmed_mapping(ctx.b, repo.get_store("metro").id)["id"])
    part.lines[1].product_id = third
    part.lines[1].expected_product_id = third
    note = cartfill.fill_store(PHONE, part, basket_id=ctx.basket)
    assert not fake.sent and not fake.plans
    assert "артикул" in note.lower()


def _payload(articles, user_hash="test-hash"):
    return {"success": True, "data": {"user_hash": user_hash, "articles": articles,
                                      "unavailable_articles": []}}


def _fake_http_read(monkeypatch, actual_read, replies):
    """Ответы проходят через настоящий read/_call/_basket, HTTP полностью подменён."""
    pending = iter(replies)

    class Response:
        text = ""

        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            pass

        def json(self):
            return self.payload

    def request(method, *_args, **_kwargs):
        assert method == "GET"
        return Response(next(pending))

    monkeypatch.setattr(metro_cart, "read", actual_read)
    monkeypatch.setattr(metro_cart.requests, "request", request)


BAD_BASKETS = [
    {"success": True, "unknown": []},
    {"success": True, "data": {"user_hash": "test-hash"}},
    _payload(None),
    _payload([], user_hash="another-user"),
    _payload([], user_hash=None),
    _payload([{"article": 502, "count": -1}]),
    _payload([{"article": 502, "count": "bad"}]),
    _payload([{"article": 502, "count": 1.5}]),
    _payload([{"article": 502, "count": True}]),
    _payload([{"article": 502}]),
    _payload([{"count": 2}]),
    _payload([{"article": 502, "count": 2}, "unexpected row"]),
]


@pytest.mark.parametrize("payload", BAD_BASKETS)
def test_metro_unknown_previous_http_response_never_sends_cart(checkout, monkeypatch, payload):
    actual_read = metro_cart.read
    part, fake = _metro_fixture(checkout, monkeypatch)
    _fake_http_read(monkeypatch, actual_read, [payload])
    note = cartfill.fill_store(PHONE, part, basket_id=checkout.basket)
    assert not fake.sent and fake.count == 7
    assert "проверить" in note.lower()


@pytest.mark.parametrize("payload", [BAD_BASKETS[0], BAD_BASKETS[1], BAD_BASKETS[3],
                                      BAD_BASKETS[5], BAD_BASKETS[6], BAD_BASKETS[7]])
def test_metro_unknown_http_response_after_write_cannot_be_retried(checkout, monkeypatch, payload):
    actual_read = metro_cart.read
    part, fake = _metro_fixture(checkout, monkeypatch)
    _fake_http_read(monkeypatch, actual_read, [_payload([{"article": 502, "count": 7}]), payload])
    cartfill.fill_store(PHONE, part, basket_id=checkout.basket)
    assert fake.sent == [[("502", 5)]]
    rows = cart.progress("metro")["items"]
    assert len(rows) == 2 and all(row["unknown"] for row in rows)
    assert not cart.failed_skus("metro")


@pytest.mark.parametrize("previous", [[], [{"article": 502, "count": 0}]])
def test_metro_empty_and_zero_count_http_baskets_are_not_miscounted(checkout, monkeypatch, previous):
    actual_read = metro_cart.read
    part, fake = _metro_fixture(checkout, monkeypatch, before=0)
    _fake_http_read(monkeypatch, actual_read, [_payload(previous), _payload([{"article": 502, "count": 5}])])
    note = cartfill.fill_store(PHONE, part, basket_id=checkout.basket)
    assert fake.sent == [[("502", 5)]]
    assert "легло 2 из 2" in note.lower()
    assert all(row["ok"] for row in cart.progress("metro")["items"])


def test_metro_numeric_article_with_leading_zeroes_matches_real_response(checkout, monkeypatch):
    actual_read = metro_cart.read
    part, fake = _metro_fixture(checkout, monkeypatch)
    mapped = repo.confirmed_mapping(checkout.b, repo.get_store("metro").id)
    with repo.get_conn() as conn:
        conn.execute("UPDATE store_products SET sku='000502' WHERE id=?", (mapped["id"],))
        conn.commit()
    _fake_http_read(monkeypatch, actual_read, [_payload([{"article": 502, "count": 7}]),
                                               _payload([{"article": 502, "count": 12}])])
    note = cartfill.fill_store(PHONE, part, basket_id=checkout.basket)
    assert fake.sent == [[("502", 5)]] and "легло 2 из 2" in note.lower()
    assert all(row["ok"] for row in cart.progress("metro")["items"])


@pytest.mark.parametrize("data,expected_lines", [
    ({"user_hash": "test-hash", "new_shape": [1, 2]}, []),
    ({"user_hash": "test-hash", "articles": [{"article": 502, "count": 2}, "unknown"]},
     [{"article": 502, "count": 2}]),
])
def test_metro_read_keeps_unknown_response_for_reading_clients(monkeypatch, data, expected_lines):
    payload = {"success": True, "data": data}
    _fake_http_read(monkeypatch, metro_cart.read, [payload])
    basket = metro_cart.read("16", "test-hash")
    assert basket.raw == data and basket.lines == expected_lines
    assert basket.schema_valid is False


def test_metro_accepts_integer_string_quantities_and_combines_duplicate_rows():
    basket = metro_cart._basket(_payload([{"article": "000502", "quantity": "2"},
                                         {"article": 502, "count": 0},
                                         {"article": 502, "count": 3.0}]))
    assert cart._metro_counts(basket, "test-hash") == {"502": 5}
