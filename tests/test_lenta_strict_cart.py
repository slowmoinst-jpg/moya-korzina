"""Персональная ссылка не создаётся, если Лента не подтверждает состав."""
from __future__ import annotations

import pytest

from app.connectors import lenta, mcp_client
from app.models import Location


POINT = Location(latitude=55.7565, longitude=37.615)


def mock_lenta(monkeypatch, item):
    calls = []

    def tool(url, code, name, args, **kwargs):
        calls.append((name, args))
        if name == "storefront_product_details":
            return {"ok": True, "data": {"item": item}} if item is not None else None
        assert name == "storefront_cart_link_create"
        return {"ok": True, "data": {"link": "https://lenta.com/test-only"}}

    monkeypatch.setattr(mcp_client, "call_tool", tool)
    return calls


def test_strict_weight_rounds_up_by_pack_but_never_cuts(monkeypatch):
    calls = mock_lenta(monkeypatch, {"isWeight": True, "weightGrams": 500,
                                    "saleLimit": {"min": 1, "max": 10, "step": 1}})
    assert lenta.cart_link([(42, 0.7, "kg")], POINT, strict=True) == "https://lenta.com/test-only"
    assert calls[0][1] == {"id": 42, "channel": "lo", "latitude": 55.7565, "longitude": 37.615}
    assert calls[1][1] == {"items": [{"id": 42, "quantity": 2}]}


@pytest.mark.parametrize("item", [
    None,
    {"isWeight": False, "weightGrams": 500, "saleLimit": {"min": 1, "max": 10, "step": 1}},
    {"weightGrams": 500, "saleLimit": {"min": 1, "max": 10, "step": 1}},
    {"isWeight": True, "weightGrams": 0, "saleLimit": {"min": 1, "max": 10, "step": 1}},
    {"isWeight": True, "weightGrams": 500, "saleLimit": {}},
    {"isWeight": True, "weightGrams": 500, "saleLimit": {"min": 1, "max": 1, "step": 1}},
    {"isWeight": True, "weightGrams": 500, "saleLimit": {"min": 3, "max": 10, "step": 1}},
    {"isWeight": True, "weightGrams": 500, "saleLimit": {"min": 1, "max": 10, "step": 3}},
])
def test_strict_does_not_create_link_if_weight_cannot_be_confirmed(monkeypatch, item):
    calls = mock_lenta(monkeypatch, item)
    assert lenta.cart_link([(42, 0.7, "kg")], POINT, strict=True) is None
    assert [name for name, _ in calls] == ["storefront_product_details"]


def test_strict_does_not_create_weight_link_without_location(monkeypatch):
    calls = mock_lenta(monkeypatch, {"isWeight": True, "weightGrams": 500,
                                    "saleLimit": {"min": 1, "max": 10, "step": 1}})
    assert lenta.cart_link([(42, 0.7, "kg")], strict=True) is None
    assert calls == []


def test_strict_understands_legacy_limit_names(monkeypatch):
    calls = mock_lenta(monkeypatch, {"isWeight": True, "weightGrams": 1000,
                                    "saleLimit": {"minGrams": 1, "maxGrams": 5, "stepGrams": 1}})
    assert lenta.cart_link([(42, 2, "kg")], POINT, strict=True)
    assert calls[-1][1] == {"items": [{"id": 42, "quantity": 2}]}


@pytest.mark.parametrize("items", [
    [(i, 1, "pcs") for i in range(1, 102)],
    [(1, 1, "pcs"), (1, 2, "pcs")],
    [(1, 1, "pcs"), (2, 0, "pcs")],
    [(1, 1.5, "pcs")], [(1, 0, "pcs")], [(1, float("nan"), "pcs")],
    [("bad", 1, "pcs")], [(1, 1, "unknown")], [(1,)],
])
def test_strict_rejects_incomplete_or_invalid_basket_before_creating_link(monkeypatch, items):
    calls = mock_lenta(monkeypatch, None)
    assert lenta.cart_link(items, POINT, strict=True) is None
    assert calls == []


def test_legacy_non_strict_call_keeps_existing_round_up_and_cap(monkeypatch):
    calls = mock_lenta(monkeypatch, {"isWeight": True, "weightGrams": 500,
                                    "saleLimit": {"minGrams": 1, "maxGrams": 1, "stepGrams": 1}})
    assert lenta.cart_link([(42, 0.7, "kg")], POINT) == "https://lenta.com/test-only"
    assert calls[-1][1] == {"items": [{"id": 42, "quantity": 1}]}


def test_strict_rejects_if_weight_details_raise(monkeypatch):
    calls = []
    def unavailable(url, code, name, args, **kwargs):
        calls.append(name)
        raise TimeoutError("test")
    monkeypatch.setattr(mcp_client, "call_tool", unavailable)
    assert lenta.cart_link([(42, 0.7, "kg")], POINT, strict=True) is None
    assert calls == ["storefront_product_details"]


def test_strict_extreme_weight_fails_without_creating_link(monkeypatch):
    calls = mock_lenta(monkeypatch, {"isWeight": True, "weightGrams": 500,
                                    "saleLimit": {"min": 1, "max": 10, "step": 1}})
    assert lenta.cart_link([(42, 1e308, "kg")], POINT, strict=True) is None
    assert [name for name, _ in calls] == ["storefront_product_details"]
