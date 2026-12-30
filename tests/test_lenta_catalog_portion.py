"""Каталог Ленты хранит проверенную порцию развесного товара."""
from __future__ import annotations

import pytest

from app import service
from app.catalog.crawlers.lenta import to_product
from app.matcher.normalize import pack_size_label


@pytest.mark.parametrize(
    "name,package,flag,grams,price,per_kg,expected_weight,expected_price",
    [
        ("Сыр весовой", "300 г", True, 500, 225, None, 500, 450),
        ("Сыр", "300 г", True, "500", 225, None, 500, 450),
        ("Продукт весовой", "500 мл", True, 250, 100, None, 250, 400),
        ("Сыр весовой", "300 г", None, 500, 225, None, 500, 450),
        ("Сыр весовой", "300 г", True, 500, 225, 700, 500, 700),
    ],
)
def test_weighted_product_uses_real_portion(name, package, flag, grams, price, per_kg,
                                            expected_weight, expected_price):
    item = {"id": 1, "name": name, "package": package, "weightGrams": grams, "price": price}
    if flag is not None:
        item["isWeight"] = flag
    if per_kg is not None:
        item["pricePerKg"] = per_kg
    product = to_product(item)
    assert (product.unit, product.weight_g, product.price) == ("kg", expected_weight, expected_price)


@pytest.mark.parametrize("grams", [None, 0, -1, "nan", "inf", "-inf", "abc", True])
def test_invalid_portion_does_not_invent_mass_or_price(grams):
    product = to_product({"id": 1, "name": "Сыр весовой", "package": "300 г",
                          "isWeight": True, "weightGrams": grams, "price": 225})
    assert product.unit == "kg"
    assert product.weight_g is None
    assert product.price is None


@pytest.mark.parametrize("portion_price", [225, None])
def test_direct_kg_price_survives_unknown_portion(portion_price):
    product = to_product({"id": 1, "name": "Сыр весовой", "package": "500 мл",
                          "isWeight": True, "pricePerKg": 750, "price": portion_price})
    assert (product.unit, product.weight_g, product.price) == ("kg", None, 750)


def test_volume_in_weighted_name_is_not_a_portion():
    product = to_product({"id": 1, "name": "Продукт весовой 500 мл", "isWeight": True,
                          "price": 225})
    assert (product.unit, product.weight_g, product.price) == ("kg", None, None)


def test_explicit_piece_unit_takes_precedence_and_keeps_shelf_price():
    product = to_product({"id": 1, "name": "Сыр весовой 300 г", "isWeight": False,
                          "package": "300 г", "weightGrams": 500, "price": 225})
    assert (product.unit, product.weight_g, product.price) == ("pcs", 300, 225)


@pytest.mark.parametrize("package,expected", [("1 л", "1 л"), ("0.5 L", "500 мл"), ("200МЛ", "200 мл")])
def test_explicit_piece_pack_preserves_volume_for_label_and_calculation(package, expected):
    product = to_product({"id": 1, "name": "Вода", "isWeight": False,
                          "package": package, "price": 80})
    assert product.name == f"Вода, {package}"
    assert product.unit == "pcs"
    assert pack_size_label(product.weight_g, product.unit, product.name) == expected
    assert service.volume_weight_conflict("pcs", "kg", product.weight_g, None, product.name, None)


@pytest.mark.parametrize("name,package,flag", [
    ("Вода 900 мл", "1 л", False),
    ("Вода 2×500 мл", "1 л", False),
    ("Вода №4", "1 л", False),
    ("Вода, л", "1 л", False),
    ("Вода весовая", "1 л", False),
    ("Вода", "2×500 мл", False),
    ("Вода", "1 л", None),
])
def test_existing_or_ambiguous_name_is_not_changed(name, package, flag):
    item = {"id": 1, "name": name, "package": package, "price": 80}
    if flag is not None:
        item["isWeight"] = flag
    assert to_product(item).name == name
