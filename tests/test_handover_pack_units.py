"""Ручная передача сохраняет количество и единицу исходной корзины."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import config, handover, repo, service
from app.db import init_db
from app.models import BasketLine, Product


@pytest.fixture
def user_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "db_path", lambda: str(tmp_path / "user.db"))
    init_db()


def _mapped(name, unit, weight, shop_name, shop_unit, shop_weight, *, store_code="vkusvill"):
    pid = repo.upsert_product(Product(None, name, weight_g=weight, unit=unit))
    shop = repo.get_store(store_code)
    sp = repo.upsert_store_product(shop.id, "123", shop_name, weight_g=shop_weight,
                                   unit=shop_unit, url="https://example.test/item")
    repo.confirm_mapping(pid, sp)
    return pid


@pytest.mark.parametrize(
    "name,unit,weight,shop_name,shop_unit,shop_weight,qty,expected",
    [
        ("Вода 1 л", "pcs", 1000, "Вода на вес", "kg", None, 2, "2 шт"),
        ("Молоко весовое", "kg", None, "Молоко 0,5 л", "pcs", 500, 0.7, "0.7 кг"),
    ],
)
def test_conflict_keeps_basket_unit_and_explains_fallback(
        user_db, monkeypatch, name, unit, weight, shop_name, shop_unit, shop_weight, qty, expected):
    pid = _mapped(name, unit, weight, shop_name, shop_unit, shop_weight)
    sent = []
    monkeypatch.setattr(service, "_cart_builder", lambda _: lambda *a, **k: sent.append(a))
    line = BasketLine(pid, name, unit, qty)

    result = handover.for_store("vkusvill", [line])

    assert sent == []
    assert result.kind == handover.LIST and result.link is None
    assert result.items[0].qty == qty and result.items[0].unit == unit
    assert expected in handover.as_text(result)
    assert "объём" in result.note.lower() and "вес" in result.note.lower()
    assert "объём" in handover.as_text(result).lower()


@pytest.mark.parametrize(
    "name,unit,weight,shop_name,shop_unit,shop_weight,qty,expected",
    [
        ("Вода 1 л", "pcs", 1000, "Вода на вес", "kg", None, 2, "2 шт"),
        ("Молоко весовое", "kg", None, "Молоко 0,5 л", "pcs", 500, 0.7, "0.7 кг"),
    ],
)
def test_variant_line_gets_original_unit_from_product_when_it_has_no_unit(
        user_db, monkeypatch, name, unit, weight, shop_name, shop_unit, shop_weight, qty, expected):
    pid = _mapped(name, unit, weight, shop_name, shop_unit, shop_weight)
    monkeypatch.setattr(service, "_cart_builder", lambda _: lambda *a, **k: pytest.fail("вызов сети"))
    line = SimpleNamespace(product_id=pid, product_name=name, qty=qty, price=100)

    result = handover.for_store("vkusvill", [line])

    assert result.items[0].unit == unit
    assert expected in handover.as_text(result)
    assert "объём" in result.note.lower()


@pytest.mark.parametrize(
    "unit,shop_unit,qty,expected",
    [("pcs", "kg", 2, "2 шт"), ("kg", "pcs", 0.7, "0.7 кг")],
)
def test_generic_failure_also_keeps_basket_unit_without_claiming_volume_conflict(
        user_db, monkeypatch, unit, shop_unit, qty, expected):
    pid = _mapped("Сыр", unit, 400 if unit == "pcs" else None,
                  "Сыр", shop_unit, 400 if shop_unit == "pcs" else None)
    monkeypatch.setattr(service, "cart_link", lambda *_args: None)
    result = handover.for_store("vkusvill", [BasketLine(pid, "Сыр", unit, qty)])
    assert expected in handover.as_text(result)
    assert "объём" not in result.note.lower()


def test_explicit_line_unit_wins_over_mapping_and_product(user_db):
    pid = _mapped("Сыр", "kg", None, "Сыр", "kg", None, store_code="magnit")
    line = BasketLine(pid, "Сыр", "pcs", 2)
    result = handover.for_store("magnit", [line])
    assert result.kind == handover.ITEMS
    assert "2 шт" in handover.as_text(result)


def test_successful_link_keeps_its_existing_note(user_db, monkeypatch):
    pid = _mapped("Сыр 400 г", "pcs", 400, "Сыр 400 г", "pcs", 400)
    monkeypatch.setattr(service, "cart_link", lambda *_args: "https://example.test/cart")
    result = handover.for_store("vkusvill", [BasketLine(pid, "Сыр 400 г", "pcs", 2)])
    assert result.kind == handover.LINK and result.link == "https://example.test/cart"
    assert result.note == handover.NOTE_BY_STORE["vkusvill"]
    assert "2 шт" in handover.as_text(result)
