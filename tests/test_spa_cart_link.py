"""Ссылка для выбранной части корзины: только серверные позиции, без запросов к сетям."""
from __future__ import annotations

import pytest

from app import cartrun, config, location, repo, service, users
from app.models import Product
from app.web import auth, create_app, spa_api

PHONE = "79991709993"


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(users, "USERS_DIR", str(tmp_path / "users"))
    monkeypatch.setattr(users, "PIN_FILE", str(tmp_path / "pin.json"))
    app = create_app()
    app.config["TESTING"] = True
    client = app.test_client()
    assert client.post("/api/auth/login", json={"phone": PHONE}).status_code == 200
    users.open_workspace(PHONE)
    basket = repo.create_basket("Покупки")
    specs = [("Молоко", "pcs", 2), ("Сыр весовой", "kg", 0.7), ("Чай", "pcs", 1)]
    ids = []
    for name, unit, qty in specs:
        pid = repo.upsert_product(Product(id=None, name=name, unit=unit))
        repo.set_basket_item(basket, pid, qty)
        ids.append(pid)
    for code in ("lenta", "vkusvill"):
        store = repo.get_store(code)
        for index, pid in enumerate(ids):
            sp = repo.upsert_store_product(store.id, str(101 + index), specs[index][0],
                                           unit="pcs", weight_g=400 if index == 1 else None)
            repo.confirm_mapping(pid, sp, confirmed=True)
    repo.set_setting(spa_api.SETTING_LAST_BASKET, str(basket))
    stamp = cartrun.stamp_of(basket)
    calls = []

    def get_builder(code):
        def build(items, place=None, *, strict=False):
            calls.append((code, list(items), strict))
            domain = "lenta.com" if code == "lenta" else "vkusvill.ru"
            return f"https://{domain}/cart?fixture=1"
        return build

    monkeypatch.setattr(service, "_cart_builder", get_builder)
    try:
        yield client, app, basket, ids, stamp, calls, monkeypatch
    finally:
        users.deactivate()


def payload(checkout, *, store="vkusvill", ids=None, **extra):
    _client, _app, basket, products, stamp, _calls, _monkeypatch = checkout
    return {"store": store, "basket": basket, "stamp": stamp,
            "productIds": list(products[:2]) if ids is None else ids, **extra}


@pytest.mark.parametrize("store", ["vkusvill", "lenta"])
def test_only_selected_server_quantities_and_packaging_are_sent(checkout, store):
    client, _app, _basket, ids, stamp, calls, _monkeypatch = checkout
    # Поля из клиента не используются, даже если он подменил названия и количество.
    body = payload(checkout, store=store, ids=[ids[1], ids[0]],
                   lines=[{"product_id": ids[1], "qty": 99, "name": "Другое"}])
    response = client.post("/api/cart-link", json=body)
    domain = "lenta.com" if store == "lenta" else "vkusvill.ru"
    assert response.status_code == 200
    assert response.get_json() == {"ok": True, "url": f"https://{domain}/cart?fixture=1", "stamp": stamp}
    # 0,7 кг сыра упаковками по 400 г — две упаковки, ещё две штуки молока.
    assert calls == [(store, [(102, 2.0, None), (101, 2.0, None)], store == "lenta")]


def test_client_cannot_supply_names_or_quantities(checkout):
    client, _app, _basket, ids, _stamp, _calls, monkeypatch = checkout
    seen = []
    def build(_store, lines, *, strict, mappings):
        seen.extend((line.product_id, line.name, line.qty) for line in lines)
        assert strict and set(mappings) == {ids[0], ids[1]}
        return "https://vkusvill.ru/cart?fixture=1"
    monkeypatch.setattr(service, "cart_link", build)
    response = client.post("/api/cart-link", json=payload(
        checkout, lines=[{"product_id": ids[0], "name": "Подмена", "qty": 99}],
        qty=99, names=["Подмена"]))
    assert response.status_code == 200
    assert seen == [(ids[0], "Молоко", 2.0), (ids[1], "Сыр весовой", 0.7)]


def test_strict_service_refuses_if_snapshot_omits_a_mapping(checkout):
    from app.models import BasketLine

    _client, _app, _basket, ids, _stamp, calls, _monkeypatch = checkout
    users.open_workspace(PHONE)
    store = repo.get_store("vkusvill")
    first = repo.confirmed_mapping(ids[0], store.id)
    lines = [BasketLine(product_id=ids[0], name="Молоко", unit="pcs", qty=2),
             BasketLine(product_id=ids[1], name="Сыр", unit="kg", qty=0.7)]
    assert service.cart_link("vkusvill", lines, strict=True, mappings={ids[0]: first}) is None
    assert not calls


def test_login_and_demo_are_not_allowed_to_create_a_link(checkout):
    _client, app, _basket, _ids, _stamp, calls, _monkeypatch = checkout
    anonymous = app.test_client()
    assert anonymous.post("/api/cart-link", json=payload(checkout)).status_code == 401
    with anonymous.session_transaction() as session:
        session[auth.KEY_PHONE] = users.DEMO
    response = anonymous.post("/api/cart-link", json=payload(checkout))
    assert response.status_code == 403
    assert response.get_json()["ok"] is False
    assert not calls


@pytest.mark.parametrize("override", [
    {"store": "magnit"}, {"store": None}, {"basket": True}, {"stamp": "wrong"},
    {"productIds": []}, {"productIds": [True]}, {"productIds": [1, 1]},
    {"productIds": [999999]}, {"productIds": "1"},
    {"store": "vkusvill", "productIds": list(range(1, 22))},
    {"store": "lenta", "productIds": list(range(1, 102))},
])
def test_invalid_selection_is_refused_before_network(checkout, override):
    client, _app, _basket, _ids, _stamp, calls, _monkeypatch = checkout
    response = client.post("/api/cart-link", json=payload(checkout, **override))
    assert response.status_code == 400
    assert response.get_json()["error"]
    assert not calls


def test_inactive_basket_or_old_stamp_is_refused_before_network(checkout):
    client, _app, basket, _ids, _stamp, calls, _monkeypatch = checkout
    users.open_workspace(PHONE)
    other = repo.create_basket("Другая")
    for override in ({"basket": other}, {"stamp": "a" * 12}):
        response = client.post("/api/cart-link", json=payload(checkout, **override))
        assert response.status_code == 409
    assert basket != other and not calls


def test_other_users_product_cannot_be_added_to_selected_basket(checkout):
    client, _app, _basket, _ids, _stamp, calls, _monkeypatch = checkout
    users.open_workspace("79991709994")
    for n in range(4):
        foreign = repo.upsert_product(Product(id=None, name=f"Чужой товар {n}"))
    users.deactivate()
    response = client.post("/api/cart-link", json=payload(checkout, ids=[foreign]))
    assert response.status_code == 400
    assert not calls


def test_two_products_with_same_store_sku_are_not_sent_as_a_full_part(checkout):
    client, _app, _basket, ids, _stamp, calls, _monkeypatch = checkout
    users.open_workspace(PHONE)
    store = repo.get_store("vkusvill")
    first = repo.confirmed_mapping(ids[0], store.id)
    second = repo.confirmed_mapping(ids[1], store.id)
    with repo.get_conn() as conn:
        conn.execute("DELETE FROM product_mapping WHERE product_id=? AND store_product_id=?",
                     (ids[1], second["id"]))
        conn.commit()
    repo.confirm_mapping(ids[1], first["id"], confirmed=True)
    response = client.post("/api/cart-link", json=payload(checkout))
    assert response.status_code == 422
    assert not calls


@pytest.mark.parametrize("sku,confirmed", [("abc123", True), ("0", True), ("102", False)])
def test_missing_unconfirmed_or_nonnumeric_mapping_never_creates_partial_link(checkout, sku, confirmed):
    client, _app, _basket, ids, _stamp, calls, _monkeypatch = checkout
    users.open_workspace(PHONE)
    store = repo.get_store("vkusvill")
    mapping = repo.confirmed_mapping(ids[1], store.id)
    with repo.get_conn() as conn:
        conn.execute("UPDATE store_products SET sku=? WHERE id=?", (sku, mapping["id"]))
        conn.execute("UPDATE product_mapping SET confirmed=? WHERE product_id=? AND store_product_id=?",
                     (int(confirmed), ids[1], mapping["id"]))
        conn.commit()
    response = client.post("/api/cart-link", json=payload(checkout))
    assert response.status_code == 422
    assert "артикул" in response.get_json()["error"]
    assert not calls


def test_unknown_weight_of_a_package_is_refused(checkout):
    client, _app, _basket, ids, _stamp, calls, _monkeypatch = checkout
    users.open_workspace(PHONE)
    store = repo.get_store("vkusvill")
    mapping = repo.confirmed_mapping(ids[1], store.id)
    with repo.get_conn() as conn:
        conn.execute("UPDATE store_products SET weight_g=NULL WHERE id=?", (mapping["id"],))
        conn.commit()
    response = client.post("/api/cart-link", json=payload(checkout))
    assert response.status_code == 422
    assert "фасовка" in response.get_json()["error"]
    assert not calls


@pytest.mark.parametrize("grams", [230, None])
def test_piece_sold_by_weight_uses_the_server_piece_weight(checkout, grams):
    client, _app, basket, ids, _stamp, calls, _monkeypatch = checkout
    users.open_workspace(PHONE)
    mapping = repo.confirmed_mapping(ids[0], repo.get_store("vkusvill").id)
    with repo.get_conn() as conn:
        conn.execute("UPDATE products SET weight_g=? WHERE id=?", (grams, ids[0]))
        conn.execute("UPDATE store_products SET unit='kg' WHERE id=?", (mapping["id"],))
        conn.commit()
    stamp = cartrun.stamp_of(basket)
    response = client.post("/api/cart-link", json=payload(checkout, ids=[ids[0]], stamp=stamp))
    if grams is None:
        assert response.status_code == 422
        assert not calls
    else:
        assert response.status_code == 200
        assert calls == [("vkusvill", [(101, 0.46, "kg")], False)]


def test_vkusvill_quantity_limit_is_not_silently_clipped(checkout):
    client, _app, basket, ids, _stamp, calls, _monkeypatch = checkout
    users.open_workspace(PHONE)
    repo.set_basket_item(basket, ids[0], 41)
    stamp = cartrun.stamp_of(basket)
    response = client.post("/api/cart-link", json=payload(checkout, ids=[ids[0]], stamp=stamp))
    assert response.status_code == 422
    assert "количество" in response.get_json()["error"].lower()
    assert not calls


@pytest.mark.parametrize("amount", [0.005, 0.456, 40.01])
def test_vkusvill_weight_is_not_silently_rounded_or_clipped(checkout, amount):
    client, _app, basket, ids, _stamp, calls, _monkeypatch = checkout
    users.open_workspace(PHONE)
    store = repo.get_store("vkusvill")
    mapping = repo.confirmed_mapping(ids[1], store.id)
    with repo.get_conn() as conn:
        conn.execute("UPDATE store_products SET unit='kg' WHERE id=?", (mapping["id"],))
        conn.commit()
    repo.set_basket_item(basket, ids[1], amount)
    stamp = cartrun.stamp_of(basket)
    response = client.post("/api/cart-link", json=payload(checkout, ids=[ids[1]], stamp=stamp))
    assert response.status_code == 422
    assert not calls


def test_sku_disappearing_after_preflight_cannot_return_link(checkout):
    client, _app, _basket, ids, _stamp, calls, monkeypatch = checkout
    original = repo.confirmed_mapping
    seen = {}
    def mapping(pid, store_id, *args, **kwargs):
        seen[pid] = seen.get(pid, 0) + 1
        if pid == ids[1] and seen[pid] == 2:
            return None  # был при предварительной проверке, исчез перед финальной
        return original(pid, store_id, *args, **kwargs)
    monkeypatch.setattr(repo, "confirmed_mapping", mapping)
    response = client.post("/api/cart-link", json=payload(checkout))
    assert response.status_code == 409
    assert "url" not in response.get_json()
    assert calls == [("vkusvill", [(101, 2.0, None), (102, 2.0, None)], False)]


def test_link_creation_does_not_write_or_replace_prices(checkout):
    client, _app, _basket, ids, _stamp, _calls, _monkeypatch = checkout
    users.open_workspace(PHONE)
    mapping = repo.confirmed_mapping(ids[0], repo.get_store("vkusvill").id)
    repo.save_price(mapping["id"], 123.45, source="live")
    with repo.get_conn() as conn:
        before = [tuple(row) for row in conn.execute("SELECT * FROM store_prices ORDER BY id")]
    assert client.post("/api/cart-link", json=payload(checkout)).status_code == 200
    users.open_workspace(PHONE)
    with repo.get_conn() as conn:
        assert [tuple(row) for row in conn.execute("SELECT * FROM store_prices ORDER BY id")] == before


@pytest.mark.parametrize("rules,expected_status", [
    ({"weight_verified": True, "pack_verified": True, "limits_verified": True,
      "weight": True, "pack_g": 500, "min": 1, "max": 10, "step": 1}, 200),
    (None, 424),
    ({"weight_verified": True, "pack_verified": True, "limits_verified": True,
      "weight": True, "pack_g": 500, "min": 1, "max": 1, "step": 1}, 424),
])
def test_lenta_weight_uses_strict_connector_rules(checkout, rules, expected_status):
    from app.connectors import lenta, mcp_client

    client, _app, basket, ids, _stamp, _calls, monkeypatch = checkout
    users.open_workspace(PHONE)
    mapping = repo.confirmed_mapping(ids[1], repo.get_store("lenta").id)
    with repo.get_conn() as conn:
        conn.execute("UPDATE store_products SET unit='kg' WHERE id=?", (mapping["id"],))
        conn.commit()
    stamp = cartrun.stamp_of(basket)
    sent = []
    monkeypatch.setattr(service, "_cart_builder", lambda code: lenta.cart_link)
    monkeypatch.setattr(lenta, "_weight_rules", lambda sku, place: rules)
    def call(_url, _store, tool, arguments, **_kwargs):
        sent.append((tool, arguments))
        return {"ok": True, "data": {"link": "https://lenta.com/basket/?share_id=fixture"}}
    monkeypatch.setattr(mcp_client, "call_tool", call)
    response = client.post("/api/cart-link", json=payload(checkout, store="lenta", ids=[ids[1]], stamp=stamp))
    assert response.status_code == expected_status
    if expected_status == 200:
        assert sent == [("storefront_cart_link_create", {"items": [{"id": 102, "quantity": 2}]})]
    else:
        assert not sent


@pytest.mark.parametrize("url", [None, "http://vkusvill.ru/cart", "https://evil.example/cart",
                                "https://vkusvill.ru.evil.example/cart", "https://user@vkusvill.ru/cart"])
def test_bad_or_missing_provider_link_is_not_retried(checkout, url):
    client, _app, _basket, _ids, _stamp, calls, monkeypatch = checkout
    def builder(code):
        def build(items, place=None):
            calls.append((code, list(items)))
            return url
        return build
    monkeypatch.setattr(service, "_cart_builder", builder)
    response = client.post("/api/cart-link", json=payload(checkout))
    assert response.status_code == 424
    assert response.get_json()["ok"] is False
    assert len(calls) == 1


@pytest.mark.parametrize("mutation", ["quantity", "point", "active_basket", "mapping"])
def test_change_during_network_request_does_not_return_old_link(checkout, mutation):
    client, _app, basket, ids, _stamp, calls, monkeypatch = checkout
    def builder(code):
        def build(items, place=None):
            calls.append((code, list(items)))
            if mutation == "quantity":
                repo.set_basket_item(basket, ids[0], 3)
            elif mutation == "point":
                location.save_point(55.75, 37.61)
            elif mutation == "active_basket":
                other = repo.create_basket("Другая")
                repo.set_setting(spa_api.SETTING_LAST_BASKET, str(other))
            else:
                mapping = repo.confirmed_mapping(ids[0], repo.get_store(code).id)
                with repo.get_conn() as conn:
                    conn.execute("UPDATE store_products SET sku='777' WHERE id=?", (mapping["id"],))
                    conn.commit()
            return "https://vkusvill.ru/cart?fixture=1"
        return build
    monkeypatch.setattr(service, "_cart_builder", builder)
    response = client.post("/api/cart-link", json=payload(checkout))
    assert response.status_code == 409
    assert "url" not in response.get_json()
    assert len(calls) == 1
