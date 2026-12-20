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
