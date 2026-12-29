from datetime import datetime, timedelta

from app import cartrun, freshness, location, store_accounts
from app.carttotal import Total
from app.models import Store
from app.web import spa_api


def test_quote_money_requires_fresh_complete_cart_without_extras(monkeypatch):
    now = datetime.now()
    monkeypatch.setattr(freshness, "max_age_hours", lambda: 6)
    monkeypatch.setattr(store_accounts, "connections", lambda: [])
    monkeypatch.setattr(location, "moved_at", lambda: None)
    store = Store(id=1, code="magnit", name="Магнит")
    fresh = now.isoformat(timespec="seconds")

    def serialized(**changes):
        fields = dict(code="magnit", state=cartrun.DONE, planned=2, landed=["a", "b"],
                      stamp="test", finished_at=fresh,
                      total=Total(sum=250, source="network", at=fresh))
        fields.update(changes)
        row = cartrun.Row(**fields)
        monkeypatch.setattr(cartrun, "_all", lambda: {"magnit": row.as_dict()})
        return spa_api._serialize_quotes([store], "Москва")["magnit"]

    assert serialized()["totals_usable"] is True
    assert serialized()["items_confirmed"] is True
    assert serialized(extra=[{"name": "Чужой товар"}])["totals_usable"] is False
    assert serialized(extra=[{"name": "Чужой товар"}])["items_confirmed"] is False
    assert serialized(unknown=["Неизвестный"])["totals_usable"] is False
    assert serialized(landed=["a"])["totals_usable"] is False
    assert serialized(missing=[{"name": "b", "gone": True}])["totals_usable"] is False
    old = (now - timedelta(hours=8)).isoformat(timespec="seconds")
    assert serialized(total=Total(sum=250, source="network", at=old))["totals_usable"] is False
    monkeypatch.setattr(location, "moved_at", lambda: (now + timedelta(seconds=1)).isoformat(timespec="seconds"))
    assert serialized()["totals_usable"] is False
    assert serialized()["items_confirmed"] is False
    monkeypatch.setattr(location, "moved_at", lambda: None)
    link = serialized(total=None, link="https://lenta.com/cart/test")
    assert link["totals_usable"] is False
    assert link["items_confirmed"] is True
    assert link["cart_link"] == "https://lenta.com/cart/test"


def test_extra_warning_exposes_only_fresh_report_flag(monkeypatch):
    now = datetime.now()
    monkeypatch.setattr(freshness, "max_age_hours", lambda: 6)
    monkeypatch.setattr(store_accounts, "connections", lambda: [])
    monkeypatch.setattr(location, "moved_at", lambda: None)
    store = Store(id=1, code="pyaterochka", name="Пятёрочка")
    fresh = now.isoformat(timespec="seconds")
    extra = [{"name": "Товар не из списка", "sku": "private-sku", "more": 9}]

    def serialized(**changes):
        fields = dict(code=store.code, state=cartrun.DONE, planned=1, landed=["Молоко"], basket_id=7,
                      stamp="test", finished_at=fresh, extra=extra)
        fields.update(changes)
        row = cartrun.Row(**fields)
        monkeypatch.setattr(cartrun, "_all", lambda: {store.code: row.as_dict()})
        return spa_api._serialize_quotes([store], None)[store.code]

    quote = serialized()
    assert quote["has_extra_items"] is True
    assert quote["basket_id"] == 7
    assert "Товар не из списка" not in str(quote)
    assert "private-sku" not in str(quote)
    assert serialized(extra=[])["has_extra_items"] is False
    assert serialized(state=cartrun.FAILED)["has_extra_items"] is False
    old = (now - timedelta(hours=8)).isoformat(timespec="seconds")
    assert serialized(finished_at=old)["has_extra_items"] is False
    monkeypatch.setattr(location, "moved_at", lambda: (now + timedelta(seconds=1)).isoformat(timespec="seconds"))
    assert serialized()["has_extra_items"] is False


def test_failed_read_with_unmatched_items_warns_without_confirming_cart(monkeypatch):
    now = datetime.now()
    monkeypatch.setattr(freshness, "max_age_hours", lambda: 6)
    monkeypatch.setattr(store_accounts, "connections", lambda: [])
    monkeypatch.setattr(location, "moved_at", lambda: None)
    store = Store(id=1, code="pyaterochka", name="Пятёрочка")
    fresh = now.isoformat(timespec="seconds")

    def serialized(**changes):
        fields = dict(code=store.code, state=cartrun.FAILED, by=cartrun.DEVICE,
                      basket_id=7, stamp="abc123", finished_at=fresh,
                      planned=1, landed=[], missing=[{"name": "Молоко", "why": "нет в наличии"}],
                      extra=[{"unmatched": True, "name": "Другие товары в корзине магазина"}],
                      total=Total(sum=250, source="network", at=fresh))
        fields.update(changes)
        row = cartrun.Row(**fields)
        monkeypatch.setattr(cartrun, "_all", lambda: {store.code: row.as_dict()})
        return spa_api._serialize_quotes([store], None)[store.code]

    quote = serialized()
    assert quote["status"] == "error" and quote["reason"] == "failed"
    assert quote["has_extra_items"] is True
    assert quote["items_confirmed"] is False and quote["totals_usable"] is False
    for changes in (
        {"extra": []},
        {"extra": None},
        {"extra": {"unmatched": True}},
        {"extra": [None]},
        {"extra": [{"name": "Старое из журнала", "more": 1}]},
        {"extra": [{"unmatched": False}]},
        {"extra": [{"unmatched": 1}]},
        {"by": cartrun.SERVER},
        {"lost": True},
        {"state": cartrun.LOGIN},
        {"state": cartrun.REFUSED},
        {"state": cartrun.EMPTY},
        {"planned": 0, "missing": []},
        {"missing": [{}]},
        {"stamp": ""},
        {"finished_at": None},
        {"finished_at": (now - timedelta(hours=8)).isoformat(timespec="seconds")},
        {"state": cartrun.DONE, "planned": 0, "landed": [], "missing": []},
        {"state": cartrun.DONE, "finished_at": None, "started_at": fresh},
        {"state": cartrun.DONE, "lost": True},
    ):
        assert serialized(**changes)["has_extra_items"] is False, changes
    monkeypatch.setattr(location, "moved_at", lambda: (now + timedelta(seconds=1)).isoformat(timespec="seconds"))
    assert serialized()["has_extra_items"] is False


def test_unmatched_report_with_no_landed_items_reaches_error_quote(tmp_path, monkeypatch):
    from app import config, phonecart, repo, users
    from app.catalog import store as catalog_store

    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(users, "USERS_DIR", str(tmp_path / "users"))
    monkeypatch.setattr(cartrun, "networks", lambda: ["pyaterochka"])
    monkeypatch.setattr(cartrun, "road", lambda _code: cartrun.PHONE)
    monkeypatch.setattr(store_accounts, "connections", lambda: [])
    monkeypatch.setattr(location, "moved_at", lambda: None)
    monkeypatch.setattr(phonecart, "_learn", lambda _report: None)
    monkeypatch.setattr(phonecart, "_bind", lambda _report: 0)
    monkeypatch.setattr(phonecart, "_stock", lambda _report: None)
    monkeypatch.setattr(phonecart, "_cart_prices", lambda _report: 0)
    monkeypatch.setattr(catalog_store, "mark_device", lambda *_args: None)
    users.open_workspace("79990000334")
    try:
        phonecart.accept_report({
            "store": "pyaterochka", "basket": 7, "stamp": "abc123",
            "items": [{"name": "Молоко", "ok": False, "how": "request", "why": "нет в наличии"}],
            "extra": [{"unmatched": True, "sku": "private-sku", "name": "private-name"}],
        })
        row = cartrun.get("pyaterochka")
        assert row is not None and row.state == cartrun.FAILED and not row.landed
        quote = spa_api._serialize_quotes([repo.get_store("pyaterochka")], None)["pyaterochka"]
        assert quote["status"] == "error" and quote["reason"] == "failed"
        assert quote["has_extra_items"] is True
        assert quote["items_confirmed"] is False and quote["totals_usable"] is False
        assert "private-sku" not in str(quote) and "private-name" not in str(quote)
    finally:
        users.deactivate()
