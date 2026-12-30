"""Единица фасовки должна подходить для пересчёта в вес, без вызовов сетей."""
from __future__ import annotations

import pytest

from app import cartplan, config, freshness, location, repo, service
from app.db import init_db
from app.models import BasketLine, Product


@pytest.fixture
def user_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "db_path", lambda: str(tmp_path / "user.db"))
    monkeypatch.setattr(location, "point_key", lambda: None)
    init_db()


@pytest.mark.parametrize(
    "name,unit,weight,shop_name,shop_unit,shop_weight,qty",
    [
        ("Вода 1 л", "pcs", 1000, "Вода на вес", "kg", None, 2),
        ("Молоко весовое", "kg", None, "Молоко 0,5 л", "pcs", 500, 1),
    ],
)
def test_volume_cannot_be_converted_to_or_from_mass(
        user_db, monkeypatch, name, unit, weight, shop_name, shop_unit, shop_weight, qty):
    product_id = repo.upsert_product(Product(None, name, weight_g=weight, unit=unit))
    shop = repo.get_store("magnit")
    sp = repo.upsert_store_product(shop.id, "123", shop_name, weight_g=shop_weight, unit=shop_unit)
    repo.confirm_mapping(product_id, sp)
    monkeypatch.setattr(freshness, "price_for", lambda *a, **k: {
        "price": 100, "in_stock": 1, "sp_unit": shop_unit,
        "sp_weight_g": shop_weight, "sp_name": shop_name,
    })

    line = BasketLine(product_id=product_id, name=name, unit=unit, qty=qty)
    plan = cartplan.build("magnit", [line], force=True)

    assert plan.lines == []
    assert plan.unknown == [name]
    assert "объём" in plan.note.lower() and "вес" in plan.note.lower()
    assert service.line_price(product_id, shop, qty, unit, weight) is None


@pytest.mark.parametrize(
    "name,unit,weight,shop_name,shop_unit,shop_weight",
    [
        ("Вода 1 л", "pcs", 1000, "Вода на вес", "kg", None),
        ("Молоко весовое", "kg", None, "Молоко 0,5 л", "pcs", 500),
    ],
)
def test_price_is_not_calculated_from_volume_as_mass(
        user_db, monkeypatch, name, unit, weight, shop_name, shop_unit, shop_weight):
    product_id = repo.upsert_product(Product(None, name, weight_g=weight, unit=unit))
    shop = repo.get_store("magnit")
    monkeypatch.setattr(freshness, "price_for", lambda *a, **k: {
        "price": 100, "in_stock": 1, "sp_unit": shop_unit,
        "sp_weight_g": shop_weight, "sp_name": shop_name,
    })
    assert service.line_price(product_id, shop, 1, unit, weight) is None


@pytest.mark.parametrize("weight,blocked", [(750, True), (500, False)])
def test_mixed_label_only_allows_the_number_that_is_actually_a_mass(user_db, monkeypatch, weight, blocked):
    product_id = repo.upsert_product(Product(None, "Масло 500 г, 0,75 л", weight_g=weight, unit="pcs"))
    shop = repo.get_store("magnit")
    sp = repo.upsert_store_product(shop.id, "123", "Масло на вес", unit="kg")
    repo.confirm_mapping(product_id, sp)
    monkeypatch.setattr(freshness, "price_for", lambda *a, **k: {
        "price": 100, "in_stock": 1, "sp_unit": "kg", "sp_name": "Масло на вес",
    })
    line = BasketLine(product_id, "Масло 500 г, 0,75 л", "pcs", 1)

    plan = cartplan.build("magnit", [line], force=True)
    price = service.line_price(product_id, shop, 1, "pcs", weight)
    if blocked:
        assert not plan.lines and price is None
    else:
        assert plan.lines[0].qty == 0.5 and price["value"] == 50


@pytest.mark.parametrize("pack,blocked", [(750, True), (500, False)])
def test_mixed_shop_label_only_allows_its_mass_as_pack_weight(user_db, monkeypatch, pack, blocked):
    product_id = repo.upsert_product(Product(None, "Масло весовое", unit="kg"))
    shop = repo.get_store("magnit")
    sp = repo.upsert_store_product(shop.id, "123", "Масло 500 г, 0,75 л", unit="pcs", weight_g=pack)
    repo.confirm_mapping(product_id, sp)
    monkeypatch.setattr(freshness, "price_for", lambda *a, **k: {
        "price": 100, "in_stock": 1, "sp_unit": "pcs",
        "sp_name": "Масло 500 г, 0,75 л", "sp_weight_g": pack,
    })
    line = BasketLine(product_id, "Масло весовое", "kg", 1)
    plan = cartplan.build("magnit", [line], force=True)
    price = service.line_price(product_id, shop, 1, "kg")
    if blocked:
        assert not plan.lines and price is None
    else:
        from app.shopbrowser.cart import pieces_of
        assert pieces_of(plan.lines[0])[0] == 2 and price["value"] == 200


@pytest.mark.parametrize("shop_name,pack,blocked", [
    ("Молоко 0,5 л", 500, True),
    ("Масло 500 г, 0,75 л", 750, True),
    ("Масло 500 г, 0,75 л", 500, False),
    ("Масло весовое 500 г", 500, False),
])
def test_lenta_weight_portion_requires_the_networks_actual_mass(user_db, monkeypatch, shop_name, pack, blocked):
    product_id = repo.upsert_product(Product(None, "Масло весовое", unit="kg"))
    shop = repo.get_store("lenta")
    monkeypatch.setattr(freshness, "price_for", lambda *a, **k: {
        "price": 100, "in_stock": 1, "sp_unit": "kg",
        "sp_name": shop_name, "sp_weight_g": pack,
    })
    result = service.line_price(product_id, shop, 1, "kg")
    assert (result is None) is blocked
    if not blocked:
        assert result["value"] == 100


def test_missing_synthetic_product_id_does_not_read_product(user_db, monkeypatch):
    shop = repo.get_store("magnit")
    monkeypatch.setattr(freshness, "price_for", lambda *a, **k: {
        "price": 100, "in_stock": 1, "sp_unit": "kg", "sp_name": "Овощи на вес",
    })
    monkeypatch.setattr(repo, "get_product", lambda *_: pytest.fail("нет id для чтения"))
    assert service.line_price(0, shop, 1, "pcs", 500)["value"] == 50


@pytest.mark.parametrize(
    "name,unit,weight,shop_name,shop_unit,shop_weight,qty,expected",
    [
        ("Морковь 1 кг", "pcs", 1000, "Морковь на вес", "kg", None, 2, 2),
        ("Сыр весовой", "kg", None, "Сыр 500 г", "pcs", 500, 1, 2),
        ("Вода 1 л", "pcs", 1000, "Вода 1000 мл", "pcs", 1000, 2, 2),
        ("Вода 1000 г", "pcs", 1000, "Вода 1000 мл", "pcs", 1000, 2, 2),
    ],
)
def test_real_weights_and_two_piece_goods_keep_working(
        user_db, name, unit, weight, shop_name, shop_unit, shop_weight, qty, expected):
    from app.shopbrowser.cart import pieces_of

    product_id = repo.upsert_product(Product(None, name, weight_g=weight, unit=unit))
    shop = repo.get_store("magnit")
    sp = repo.upsert_store_product(shop.id, "123", shop_name, weight_g=shop_weight, unit=shop_unit)
    repo.confirm_mapping(product_id, sp)
    line = BasketLine(product_id=product_id, name=name, unit=unit, qty=qty)

    plan = cartplan.build("magnit", [line], force=True)

    assert not plan.unknown
    assert pieces_of(plan.lines[0])[0] == expected


@pytest.mark.parametrize(
    "name,unit,weight,shop_name,shop_unit,shop_weight",
    [
        ("Вода 1 л", "pcs", 1000, "Вода на вес", "kg", None),
        ("Молоко весовое", "kg", None, "Молоко 0,5 л", "pcs", 500),
    ],
)
def test_link_never_calls_shop_for_incompatible_volume(
        user_db, monkeypatch, name, unit, weight, shop_name, shop_unit, shop_weight):
    product_id = repo.upsert_product(Product(None, name, weight_g=weight, unit=unit))
    shop = repo.get_store("vkusvill")
    sp = repo.upsert_store_product(shop.id, "123", shop_name, weight_g=shop_weight, unit=shop_unit)
    repo.confirm_mapping(product_id, sp)
    sent = []
    monkeypatch.setattr(service, "_cart_builder", lambda _: lambda *a, **k: sent.append(a))
    line = BasketLine(product_id, name, unit, 1)
    assert service.cart_link("vkusvill", [line]) is None
    assert service.cart_link("vkusvill", [line], strict=True) is None
    assert sent == []


@pytest.mark.parametrize("shop_code", ["vkusvill", "lenta"])
def test_link_sends_the_requested_weight_of_the_pieces_only_once(user_db, monkeypatch, shop_code):
    from app import handover
    product_id = repo.upsert_product(Product(None, "Морковь 300 г", weight_g=300, unit="pcs"))
    shop = repo.get_store(shop_code)
    sp = repo.upsert_store_product(shop.id, "123", "Морковь на вес", unit="kg")
    repo.confirm_mapping(product_id, sp)
    sent = []

    def build(items, *a, **kw):
        sent.append(items)
        return "https://example.test/basket"

    monkeypatch.setattr(service, "_cart_builder", lambda _: build)
    monkeypatch.setattr(location, "for_store", lambda code: None)
    line = BasketLine(product_id, "Морковь 300 г", "pcs", 2)
    assert handover.for_store(shop_code, [line]).link
    counted = BasketLine(product_id, "Морковь 300 г", "kg", 0.6)
    assert service.cart_link(shop_code, [counted], strict=True)
    assert sent == [[(123, 0.6, "kg")], [(123, 0.6, "kg")]]


def test_phone_rejects_the_affected_network_before_search_and_keeps_others(user_db, monkeypatch):
    from flask import Flask
    from app import phonecart
    from app.web import api as api_web

    product_id = repo.upsert_product(Product(None, "Вода 1 л", weight_g=1000, unit="pcs"))
    for code, unit in (("magnit", "kg"), ("vkusvill", "pcs")):
        shop = repo.get_store(code)
        sp = repo.upsert_store_product(shop.id, "123", "Вода на вес" if unit == "kg" else "Вода 1 л",
                                       weight_g=1000 if unit == "pcs" else None, unit=unit)
        repo.confirm_mapping(product_id, sp)
    monkeypatch.setattr(freshness, "price_for", lambda *a, **k: None)
    monkeypatch.setattr(api_web, "_authenticate", lambda body: None)
    monkeypatch.setattr(phonecart, "_search_lines", lambda *a: pytest.fail("нельзя запускать поиск"))
    app = Flask(__name__)
    app.register_blueprint(api_web.bp)
    client = app.test_client()
    line = {"product_id": product_id, "name": "Вода 1 л", "unit": "pcs", "qty": 2}

    response = client.post("/api/device/cartplan", json={"store": "magnit", "lines": [line]})
    assert response.status_code == 400
    assert "объём" in response.get_json()["error"].lower()
    # Старый Android не применяет ошибочный наряд и не запускает снятие своего SKU.
    batch = client.post("/api/device/cartplans", json={
        "stores": ["magnit", "vkusvill"], "lines": [line], "background": True,
    }).get_json()["plans"]
    assert batch["magnit"]["ok"] is False
    assert batch["vkusvill"]["ok"] is True
    assert batch["vkusvill"]["lines"][0]["clicks"] == 2


@pytest.mark.parametrize("weight", [None, 1000])
def test_a_conflict_stops_the_entire_network_before_verification_and_transfer(user_db, monkeypatch, weight):
    from app import api, cartrun

    store = repo.get_store("magnit")
    basket = repo.create_basket("Покупки")
    lines = []
    for sku, name, size, shop_unit in [
        ("301", "Хлеб 400 г", 400, "pcs"),
        ("302", "Вода 1 л", weight, "kg"),
    ]:
        pid = repo.upsert_product(Product(None, name, weight_g=size, unit="pcs"))
        repo.set_basket_item(basket, pid, 2)
        sp = repo.upsert_store_product(store.id, sku, name, unit=shop_unit)
        repo.confirm_mapping(pid, sp)
        lines.append(BasketLine(pid, name, "pcs", 2))
    monkeypatch.setattr(freshness, "price_for", lambda *a, **kw: None)
    monkeypatch.setattr(cartplan, "verify", lambda *a, **kw: pytest.fail("передавать часть наряда нельзя"))
    plan = cartplan.build("magnit", lines, force=True, verify_prices=True)
    assert not plan.ready and not plan.lines
    assert "Вода 1 л" in plan.note and "объём" in plan.note
    assert plan.incompatible[0]["name"] == "Вода 1 л"
    row = cartrun.prepare("magnit", {"id": basket}, "sample-stamp")
    assert row.state == cartrun.CANT and "Вода 1 л" in row.note
    monkeypatch.setattr(cartplan, "available", lambda *a: True)
    monkeypatch.setattr(api, "_plan_lines", lambda *a: (lines, ""))
    response = api.take_cartplan({"store": "magnit", "basket": basket})
    assert not response["ok"] and not response["lines"] and "Вода 1 л" in response["error"]


def test_existing_basket_conflict_is_refused_before_phone_search(user_db, monkeypatch):
    from app import phonecart
    from app.catalog import refresh

    product_id = repo.upsert_product(Product(None, "Вода 1 л", weight_g=1000, unit="pcs"))
    basket = repo.create_basket("Покупки")
    repo.set_basket_item(basket, product_id, 2)
    shop = repo.get_store("magnit")
    sp = repo.upsert_store_product(shop.id, "123", "Вода на вес", unit="kg")
    repo.confirm_mapping(product_id, sp)
    monkeypatch.setattr(freshness, "price_for", lambda *a, **k: None)
    monkeypatch.setattr(refresh, "resolve", lambda *a, **k: pytest.fail("подтверждённый товар нельзя искать"))
    monkeypatch.setattr(phonecart, "_search_lines", lambda *a: pytest.fail("нельзя запускать поиск"))
    with pytest.raises(ValueError, match="объём"):
        phonecart.plan({"store": "magnit", "basket": basket})


@pytest.mark.parametrize("direction", ["piece_to_weight", "weight_to_piece"])
def test_spa_link_refuses_incompatible_volume_before_calling_shop(tmp_path, monkeypatch, direction):
    from app import cartrun, users
    from app.web import create_app, spa_api

    phone = "79991709994"
    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(users, "USERS_DIR", str(tmp_path / "users"))
    monkeypatch.setattr(users, "PIN_FILE", str(tmp_path / "pin.json"))
    app = create_app()
    app.config["TESTING"] = True
    client = app.test_client()
    assert client.post("/api/auth/login", json={"phone": phone}).status_code == 200
    users.open_workspace(phone)
    try:
        basket = repo.create_basket("Покупки")
        if direction == "piece_to_weight":
            product = Product(None, "Вода 1 л", weight_g=1000, unit="pcs")
            shop_name, shop_unit, shop_weight = "Вода на вес", "kg", None
        else:
            product = Product(None, "Молоко весовое", unit="kg")
            shop_name, shop_unit, shop_weight = "Молоко 0,5 л", "pcs", 500
        product_id = repo.upsert_product(product)
        repo.set_basket_item(basket, product_id, 1)
        shop = repo.get_store("vkusvill")
        sp = repo.upsert_store_product(shop.id, "123", shop_name, weight_g=shop_weight, unit=shop_unit)
        repo.confirm_mapping(product_id, sp)
        repo.set_setting(spa_api.SETTING_LAST_BASKET, str(basket))
        stamp = cartrun.stamp_of(basket)
        sent = []
        monkeypatch.setattr(service, "_cart_builder", lambda _: lambda *a, **k: sent.append(a))

        response = client.post("/api/cart-link", json={"store": "vkusvill", "basket": basket,
                                                       "stamp": stamp, "productIds": [product_id]})
        assert response.status_code == 422
        assert "объём" in response.get_json()["error"].lower()
        assert sent == []
    finally:
        users.deactivate()
