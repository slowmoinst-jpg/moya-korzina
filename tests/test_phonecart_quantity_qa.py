"""Недовложение и лишнее в отчёте телефона — без обращений к сетям."""
import pytest

from app import cartrun, config, phonecart, repo, users
from app.catalog import store
from app.web import spa_api


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(users, "USERS_DIR", str(tmp_path / "users"))
    users.open_workspace("79990000334")
    monkeypatch.setattr(phonecart, "_learn", lambda report: None)
    monkeypatch.setattr(phonecart, "_bind", lambda report: 0)
    monkeypatch.setattr(phonecart, "_cart_prices", lambda report: 0)
    monkeypatch.setattr(store, "mark_device", lambda *args: None)
    yield
    users.deactivate()


def send(item, **extra):
    return phonecart.accept_report({
        "store": "magnit", "basket": 1, "stamp": "abc123", "items": [item],
        "page_totals": [{"kind": "total", "label": "Итого", "amount": 100}], **extra,
    })


def quote():
    return spa_api._serialize_quotes([repo.get_store("magnit")], None)["magnit"]


@pytest.mark.parametrize(("site", "expected"), [(198.99, 198.99), (199.99, None), (None, None)])
def test_dixy_cart_subtotal_needs_a_matching_shop_row(workspace, site, expected):
    rows = [{"kind": "goods", "amount": 169.99, "base": 189.99},
            {"kind": "service", "amount": 29},
            {"kind": "delivery", "amount": 99},
            {"kind": "total", "label": "Итого с доставкой", "amount": 297.99}]
    if site is not None:
        rows.insert(2, {"kind": "subtotal", "label": "Без доставки", "amount": site})
    send({"name": "Молоко", "sku": "100", "ok": True, "how": "request", "put": 1, "times": 1},
         store="dixy", page_totals=rows)
    result = spa_api._serialize_quotes([repo.get_store("dixy")], None)["dixy"]
    assert result["totals_usable"] and result["store_total"] == 297.99
    assert result["delivery_fee"] == 99 and result["service_fee"] == 29
    assert result["cart_subtotal"] == expected


def test_tap_incomplete_even_when_report_says_ok(workspace):
    result = send({"name": "Молоко", "sku": "100", "ok": True,
                   "how": "tap", "put": 1, "times": 2})
    assert result["landed"] == 0
    saved = phonecart.last("magnit")["items"][0]
    assert saved["ok"] is False and "1 из 2" in saved["why"]
    assert cartrun.get("magnit").missing
    assert quote()["items_confirmed"] is False
    assert quote()["totals_usable"] is False


@pytest.mark.parametrize("item", [
    {"how": "request", "put": 1, "times": 2},  # одно уже могло лежать
    {"how": "kept", "put": 0, "times": 2},    # обе уже лежали
    {"how": "tap", "put": 1},                   # второе число неизвестно
    {"how": "tap", "times": 2},                 # первое число неизвестно
    {"how": "tap", "put": 2, "times": 2},
])
def test_no_false_negative_when_counts_are_incomparable_or_missing(workspace, item):
    result = send({"name": "Молоко", "sku": "100", "ok": True, **item})
    assert result["landed"] == 1
    assert phonecart.last("magnit")["items"][0]["ok"] is True


def test_extra_with_sku_and_no_name_still_blocks_confirmation(workspace):
    send({"name": "Молоко", "sku": "100", "ok": True, "how": "tap", "put": 1, "times": 1},
         extra=[{"sku": "200", "more": 1}])
    assert cartrun.get("magnit").extra
    assert quote()["items_confirmed"] is False
    assert quote()["totals_usable"] is False


def test_unmatched_cart_contents_are_a_warning_without_sku_or_invented_quantity(workspace):
    send({"name": "Молоко", "sku": "100", "ok": True, "how": "kept", "times": 1},
         extra=[{"unmatched": True, "sku": "private", "name": "private", "more": 12}])
    warning = [{"unmatched": True, "name": "Другие товары в корзине магазина"}]
    assert phonecart.last("magnit")["extra"] == warning
    status = cartrun.get("magnit")
    assert status.extra == warning
    assert "сверх списка" in status.note
    assert not quote()["items_confirmed"] and not quote()["totals_usable"]
