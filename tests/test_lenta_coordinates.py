"""MCP Ленты принимает координаты; чужую точку подставлять нельзя."""
from __future__ import annotations

import pytest

from app import config, geo, location, storefind
from app.connectors import lenta, mcp_client, stub
from app.models import Candidate, Location
from app.web import api


def test_search_uses_supplied_coordinates_and_records_store(monkeypatch):
    calls = []
    monkeypatch.setattr(geo, "coords", lambda _: pytest.fail("сохранённую точку не геокодируем"))

    def call(url, chain, tool, args, cache_key=None):
        calls.append((tool, args, cache_key))
        return {"ok": True, "data": {"storeId": 1453, "items": [
            {"id": 512875, "name": "Молоко Эконива 3,2%, 1000мл", "price": 114.99, "stock": 22},
        ]}}

    monkeypatch.setattr(mcp_client, "call_tool", call)
    connector = lenta.LentaConnector(location=Location(address="Москва, Тверская, 1",
                                                        latitude=55.7565, longitude=37.615))
    found = connector.search("Молоко Эконива 3,2% 1000мл")
    assert [(item.sku, item.price) for item in found] == [("512875", 114.99)]
    assert connector.resolved_store_id == 1453
    assert len(calls) == 1 and calls[0][0] == "storefront_products_search"
    assert calls[0][1] == {"query": "Молоко Эконива 3,2% 1000мл", "page": 1,
                           "channel": "lo", "latitude": 55.7565, "longitude": 37.615}
    assert "55.7565" in calls[0][2] and "37.615" in calls[0][2]


def test_resolve_geocodes_the_given_address_and_sends_only_coordinates(monkeypatch):
    calls = []
    monkeypatch.setattr(geo, "coords", lambda address: (55.7565, 37.615) if address == "Москва, Тверская, 1" else None)
    monkeypatch.setattr(mcp_client, "call_tool", lambda u, c, t, args, cache_key=None:
                        calls.append((t, args, cache_key)) or {"ok": True, "data": {"hubs": []}})
    assert lenta.resolve_address("Москва, Тверская, 1") == {"hubs": []}
    assert calls == [("storefront_resolve_store", {"latitude": 55.7565, "longitude": 37.615},
                      "stores:coords:55.7565,37.615")]


def test_without_coordinates_geocodes_own_address_not_a_configured_store(monkeypatch):
    monkeypatch.setattr(geo, "coords", lambda address: (56.83, 60.61) if "Екатеринбург" in address else None)
    assert lenta._where(Location(address="Екатеринбург, Малышева 51", store_id="291")) == {
        "channel": "lo", "latitude": 56.83, "longitude": 60.61}


@pytest.mark.parametrize("lat,lon", [(55.0, None), (None, 37.0), (float("nan"), 37),
                                      (91, 37), (55, float("inf")), (0, 0)])
def test_invalid_or_partial_coordinates_do_not_fall_back_to_another_place(monkeypatch, lat, lon):
    monkeypatch.setattr(geo, "coords", lambda _: pytest.fail("битую пару нельзя заменить геокодом"))
    monkeypatch.setattr(mcp_client, "call_tool", lambda *a, **kw: pytest.fail("битую пару нельзя отправлять в MCP"))
    connector = lenta.LentaConnector(location=Location(address="Москва", store_id="291", latitude=lat, longitude=lon))
    assert connector.search("Молоко") == []
    assert connector.get_prices(["512875"]) == []


def test_unresolved_address_does_not_go_to_mcp_or_default_store(monkeypatch):
    monkeypatch.setattr(geo, "coords", lambda _: None)
    monkeypatch.setattr(mcp_client, "call_tool", lambda *a, **kw: pytest.fail("адрес как текст MCP не принимает"))
    assert lenta.LentaConnector(location=Location(address="непонятный адрес", store_id="291")).search("молоко") == []
    assert lenta._where(Location(store_id="291")) == {"storeId": 291, "channel": "lo"}


@pytest.mark.parametrize("answer", [None, {"ok": False, "error": "unavailable"},
                                    {"ok": True, "data": {"storeId": 1453, "items": []}}])
def test_explicit_point_never_takes_unlabelled_fallback_search(monkeypatch, answer):
    monkeypatch.setattr(mcp_client, "call_tool", lambda *a, **kw: answer)
    monkeypatch.setattr(stub, "fallback_search", lambda *a, **kw: pytest.fail("чужой CSV для выбранной точки"))
    place = Location(address="Москва, Тверская, 1", latitude=55.7565, longitude=37.615)
    assert lenta.LentaConnector(location=place).search("молоко") == []


def test_explicit_point_does_not_take_fallback_even_if_search_raises(monkeypatch):
    monkeypatch.setattr(mcp_client, "call_tool", lambda *a, **kw: (_ for _ in ()).throw(TimeoutError()))
    monkeypatch.setattr(stub, "fallback_search", lambda *a, **kw: pytest.fail("чужой CSV при ошибке"))
    assert lenta.LentaConnector(location=Location(store_id="1453")).search("молоко") == []


def test_no_point_still_uses_static_fallback(monkeypatch):
    monkeypatch.setattr(config, "get", lambda key, default=None: None if key.startswith("connectors.lenta_") else default)
    expected = Candidate(store_code="lenta", sku="lenta-demo", name="Молоко", price=80)
    monkeypatch.setattr(stub, "fallback_search", lambda *a, **kw: [expected])
    monkeypatch.setattr(mcp_client, "call_tool", lambda *a, **kw: pytest.fail("без точки в сеть не ходим"))
    assert lenta.LentaConnector().search("молоко") == [expected]


def test_hub_uses_nearest_food_store_not_unrelated_formats():
    hubs = [
        {"storeId": 4531, "shopType": "AL", "distance": 100},
        {"storeId": 1537, "shopType": "DY", "distance": 200},
        {"storeId": 124, "shopType": "HM", "distance": 6360},
        {"storeId": 1453, "shopType": "SM", "distance": 1859},
    ]
    assert lenta._best_hub(hubs) == 1453
    assert lenta._best_hub_info(hubs)["storeId"] == 1453


def test_saved_point_reaches_lenta_and_cache_keys_are_separate(monkeypatch):
    monkeypatch.setattr(location, "address", lambda: "Москва, Тверская, 1")
    monkeypatch.setattr(location, "point", lambda: (55.7565, 37.615))
    place = location.for_store("lenta")
    assert (place.address, place.latitude, place.longitude) == ("Москва, Тверская, 1", 55.7565, 37.615)
    assert place.key != Location(address=place.address, latitude=56.83, longitude=60.61).key
    assert Location(store_id="291").key == "291|||d"  # прежний ключ без координат


def test_storefind_passes_coordinates_and_does_not_use_other_points_cache(monkeypatch):
    calls, cached = [], {}
    monkeypatch.setattr(storefind, "_pace", lambda _: None)
    monkeypatch.setattr(storefind, "_cached", lambda code, name: cached.get((code, name)))
    monkeypatch.setattr(storefind, "_remember", lambda code, name, answer: cached.__setitem__((code, name), answer))

    class Connector:
        def __init__(self, place):
            self.place = place

        def search(self, name, limit):
            calls.append(self.place)
            return [Candidate(store_code="lenta", sku=str(self.place.latitude), name=name,
                              price=100 if self.place.latitude == 55.0 else 200, score=1)]

    monkeypatch.setattr(storefind, "get_connector", lambda code, place: Connector(place))
    first = storefind.find("lenta", "Молоко Эконива 3,2% 1000мл", lat=55.0, lon=37.0, address="А")
    second = storefind.find("lenta", "Молоко Эконива 3,2% 1000мл", lat=56.0, lon=60.0, address="Б")
    again = storefind.find("lenta", "Молоко Эконива 3,2% 1000мл", lat=55.0, lon=37.0, address="А")
    assert [first["found"][0]["price"], second["found"][0]["price"], again["found"][0]["price"]] == [100, 200, 100]
    assert [(p.latitude, p.longitude, p.address) for p in calls] == [(55.0, 37.0, "А"), (56.0, 60.0, "Б")]


def test_storefind_cart_passes_same_coordinates_to_lenta(monkeypatch):
    monkeypatch.setattr(storefind, "find", lambda *a, **kw: {"ok": True, "found": [{"sku": "512875"}]})
    captured = []
    monkeypatch.setattr(lenta, "cart_link", lambda items, place: captured.append((items, place)) or "https://lenta.com/test-only")
    answer = storefind.cart_link("lenta", [{"product_id": 1, "name": "молоко", "qty": 1}],
                                 lat=55.7565, lon=37.615, address="Москва, Тверская, 1")
    assert answer["ok"] is True
    place = captured[0][1]
    assert (place.latitude, place.longitude, place.address) == (55.7565, 37.615, "Москва, Тверская, 1")


@pytest.mark.parametrize("handler,func,body", [
    (api._find_in_store, "find", {"store": "lenta", "name": "молоко"}),
    (api._cart_link_for_phone, "cart_link", {"store": "lenta", "items": [{"name": "молоко"}]}),
])
def test_api_does_not_pair_new_address_with_saved_point(monkeypatch, handler, func, body):
    calls = []
    monkeypatch.setattr(location, "address", lambda: "Москва, Тверская, 1")
    monkeypatch.setattr(location, "point", lambda: (55.7565, 37.615))
    monkeypatch.setattr(storefind, func, lambda *a, **kw: calls.append(kw) or {"ok": True})
    handler({**body, "address": "Екатеринбург, Малышева, 51"})
    assert calls[-1]["address"] == "Екатеринбург, Малышева, 51"
    assert calls[-1]["lat"] is None and calls[-1]["lon"] is None
    handler({**body, "address": "  МОСКВА,  ТВЕРСКАЯ, 1 "})
    assert (calls[-1]["lat"], calls[-1]["lon"]) == (55.7565, 37.615)
    handler({**body, "lat": 55.1})
    assert calls[-1]["lat"] == 55.1 and calls[-1]["lon"] is None
    handler({**body, "lat": "не число"})
    assert calls[-1]["lat"] is None and calls[-1]["lon"] is None
