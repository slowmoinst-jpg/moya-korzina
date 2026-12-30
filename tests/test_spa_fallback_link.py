"""Регрессии ссылки с явно выбранным аналогом; магазин полностью подменён.

Запускать только из дерева проекта, с выделенными TEMP/TMP и --basetemp.
Модуль подготовлен заранее: тесты требуют реализации 1.106.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import cartfill, cartrun, cartstatus, config, location, repo, service, users
from app.models import Product, StoreBreakdown, Variant, VariantLine
from app.web import create_app, spa_api


PHONE = "79991709991"


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """А отсутствует во ВкусВилле, но есть в Ленте; Б есть в обеих сетях."""
    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(users, "USERS_DIR", str(tmp_path / "users"))
    monkeypatch.setattr(users, "PIN_FILE", str(tmp_path / "pin.json"))
    monkeypatch.setattr(location, "point_key", lambda: None)
    monkeypatch.setattr(location, "for_store", lambda _code: None)
    app = create_app()
    app.config["TESTING"] = True
    client = app.test_client()
    assert client.post("/api/auth/login", json={"phone": PHONE}).status_code == 200
    users.open_workspace(PHONE)
    try:
        basket = repo.create_basket("Покупки")
        original = repo.upsert_product(Product(None, "Сыр исходный весовой", unit="kg"))
        alternate = repo.upsert_product(Product(None, "Сыр аналог весовой", unit="kg"))
        repo.set_basket_item(basket, original, 0.5)
        repo.set_basket_fallback(basket, original, alternate)
        mappings = {}
        for code, original_sku, alternate_sku, original_in_stock in (
            ("vkusvill", "101", "202", False),
            ("lenta", "301", "302", True),
        ):
            shop = repo.get_store(code)
            for pid, sku, title, in_stock in (
                (original, original_sku, "Сыр исходный 400 г", original_in_stock),
                (alternate, alternate_sku, "Сыр аналог 400 г", True),
            ):
                sp = repo.upsert_store_product(shop.id, sku, title, weight_g=400, unit="pcs")
                repo.confirm_mapping(pid, sp, confirmed=True)
                repo.save_price(sp, 100, in_stock=in_stock)
                mappings[(code, pid)] = sp
        repo.set_setting(spa_api.SETTING_LAST_BASKET, str(basket))
        ctx = SimpleNamespace(client=client, app=app, basket=basket, a=original, b=alternate,
                              mappings=mappings, calls=[], after_call=None, monkeypatch=monkeypatch)

        def builder(code):
            def create(items, place=None, *, strict=False):
                ctx.calls.append((code, list(items), strict))
                if ctx.after_call is not None:
                    ctx.after_call()
                domain = "vkusvill.ru" if code == "vkusvill" else "lenta.com"
                return f"https://{domain}/cart?fixture=1"
            return create

        monkeypatch.setattr(service, "_cart_builder", builder)
        # Не допускаем незаметную сетевую зависимость в сценарии пачки.
        monkeypatch.setattr("app.shopbrowser.store.saved_stores", lambda: [])
        assert cartstatus.fallback_in(_item(ctx, original), repo.get_store("vkusvill")) == alternate
        assert cartstatus.fallback_in(_item(ctx, original), repo.get_store("lenta")) is None
        yield ctx
    finally:
        users.deactivate()


def _item(ctx, pid):
    return next(row for row in repo.basket_items(ctx.basket) if row["product_id"] == pid)


def _body(ctx, code="vkusvill", product_ids=None, expected=..., expected_skus=...):
    body = {"store": code, "basket": ctx.basket, "stamp": cartrun.stamp_of(ctx.basket),
            "productIds": [ctx.a] if product_ids is None else product_ids}
    if expected is not ...:
        body["expectedProductIds"] = expected
    if expected_skus is not ...:
        body["expectedSkus"] = expected_skus
    return body


def _post(ctx, **kwargs):
    users.open_workspace(PHONE)
    response = ctx.client.post("/api/cart-link", json=_body(ctx, **kwargs))
    # Flask снимает рабочее место после каждого запроса, а тесты затем читают его.
    users.open_workspace(PHONE)
    return response


def _set_stock(ctx, code, pid, in_stock):
    repo.save_price(ctx.mappings[(code, pid)], 100, in_stock=in_stock)


def _tables():
    with repo.get_conn() as conn:
        return {name: [tuple(row) for row in conn.execute(f"SELECT * FROM {name} ORDER BY rowid")]
                for name in ("products", "basket_items", "store_products", "product_mapping", "store_prices")}


@pytest.mark.parametrize("code,actual,sku", [("vkusvill", "b", "202"), ("lenta", "a", "301")])
def test_expected_sku_accepts_exact_selected_store_article(checkout, code, actual, sku):
    ctx = checkout
    response = _post(ctx, code=code, expected=[getattr(ctx, actual)], expected_skus=[sku])
    assert response.status_code == 200
    assert len(ctx.calls) == 1


@pytest.mark.parametrize("code,actual,wrong", [("vkusvill", "b", "101"), ("lenta", "a", "302")])
def test_expected_sku_rejects_wrong_article_before_network(checkout, code, actual, wrong):
    ctx = checkout
    response = _post(ctx, code=code, expected=[getattr(ctx, actual)], expected_skus=[wrong])
    assert response.status_code == 409
    assert not ctx.calls


def test_expected_sku_is_parallel_and_null_disables_only_its_row(checkout):
    ctx = checkout
    repo.set_basket_item(ctx.basket, ctx.b, 0.5)
    response = _post(ctx, product_ids=[ctx.a, ctx.b], expected=[ctx.b, ctx.b],
                     expected_skus=[None, "101"])
    assert response.status_code == 409 and not ctx.calls
    response = _post(ctx, product_ids=[ctx.a, ctx.b], expected=[ctx.b, ctx.b],
                     expected_skus=[None, "202"])
    assert response.status_code == 200
    assert ctx.calls == [("vkusvill", [(202, 4.0, None)], False)]


@pytest.mark.parametrize("invalid", [None, [], "202", [""], [" "], [" 202"],
                                      ["202 "], [202], [True], ["abc"], ["0"],
                                      ["202", "202"]])
def test_expected_sku_invalid_values_are_not_ignored(checkout, invalid):
    response = _post(checkout, expected_skus=invalid)
    assert response.status_code == 400
    assert not checkout.calls


def test_expected_sku_must_have_real_mapping_in_the_selected_network(checkout):
    ctx = checkout
    third = repo.upsert_product(Product(None, "Товар без связи", unit="pcs"))
    repo.set_basket_item(ctx.basket, third, 1)
    response = _post(ctx, product_ids=[third], expected=[third], expected_skus=["202"])
    assert response.status_code == 409 and not ctx.calls


def test_expected_sku_rechecks_after_network_if_article_changes_for_same_product(checkout):
    ctx = checkout

    def change_article():
        with repo.get_conn() as conn:
            conn.execute("UPDATE store_products SET sku = ? WHERE id = ?",
                         ("203", ctx.mappings[("vkusvill", ctx.b)]))
            conn.commit()

    ctx.after_call = change_article
    response = _post(ctx, expected=[ctx.b], expected_skus=["202"])
    assert response.status_code == 409
    assert len(ctx.calls) == 1 and "url" not in response.get_json()


@pytest.mark.parametrize("preferred,with_expected,allowed", [
    ("lenta", True, False), ("vkusvill", True, True), ("vprok", True, True),
    ("lenta", False, True),
])
def test_expected_selection_respects_only_active_preferred_store(checkout, preferred, with_expected, allowed):
    ctx = checkout
    with repo.get_conn() as conn:
        conn.execute("UPDATE basket_items SET preferred_store=? WHERE basket_id=? AND product_id=?",
                     (preferred, ctx.basket, ctx.a))
        conn.commit()
    response = _post(ctx, expected=[ctx.b] if with_expected else ...)
    assert response.status_code == (200 if allowed else 409)
    assert len(ctx.calls) == int(allowed)


def test_expected_selection_rechecks_preferred_store_after_network(checkout):
    ctx = checkout

    def move_store():
        with repo.get_conn() as conn:
            conn.execute("UPDATE basket_items SET preferred_store='lenta' WHERE basket_id=? AND product_id=?",
                         (ctx.basket, ctx.a))
            conn.commit()

    ctx.after_call = move_store
    response = _post(ctx, expected=[ctx.b])
    assert response.status_code == 409 and len(ctx.calls) == 1
    assert "url" not in response.get_json()


@pytest.mark.parametrize("expected", [False, True])
def test_explicit_fallback_is_used_only_in_the_network_where_original_is_absent(checkout, expected):
    ctx = checkout
    before = _tables()
    vv = _post(ctx, expected=[ctx.b] if expected else ...)
    lenta = _post(ctx, code="lenta", expected=[ctx.a] if expected else ...)

    assert vv.status_code == 200 and lenta.status_code == 200
    assert ctx.calls == [("vkusvill", [(202, 2.0, None)], False),
                         ("lenta", [(301, 2.0, None)], True)]
    assert _tables() == before, "создание ссылки не должно менять корзину, цены и связи"


def test_unknown_original_uses_the_explicit_fallback(checkout):
    ctx = checkout
    shop = repo.get_store("vkusvill")
    mapping = repo.confirmed_mapping(ctx.a, shop.id)
    repo.unconfirm_mapping(ctx.a, mapping["id"])
    assert cartstatus.status(ctx.a, shop) == cartstatus.NOT_KNOWN
    response = _post(ctx, expected=[ctx.b])
    assert response.status_code == 200
    assert ctx.calls == [("vkusvill", [(202, 2.0, None)], False)]


def test_no_fresh_data_for_original_is_not_proof_of_absence(checkout):
    ctx = checkout
    with repo.get_conn() as conn:
        conn.execute("DELETE FROM store_prices WHERE store_product_id=?", (ctx.mappings[("vkusvill", ctx.a)],))
        conn.commit()
    shop = repo.get_store("vkusvill")
    assert cartstatus.status(ctx.a, shop) == cartstatus.NO_DATA
    assert cartstatus.fallback_in(_item(ctx, ctx.a), shop) is None
    response = _post(ctx, expected=[ctx.a])
    assert response.status_code == 200
    assert ctx.calls == [("vkusvill", [(101, 2.0, None)], False)]


def test_fallback_with_a_confirmed_sku_and_no_fresh_price_remains_eligible(checkout):
    ctx = checkout
    with repo.get_conn() as conn:
        conn.execute("DELETE FROM store_prices WHERE store_product_id=?", (ctx.mappings[("vkusvill", ctx.b)],))
        conn.commit()
    shop = repo.get_store("vkusvill")
    assert cartstatus.status(ctx.b, shop) == cartstatus.NO_DATA
    assert cartstatus.fallback_in(_item(ctx, ctx.a), shop) == ctx.b
    response = _post(ctx, expected=[ctx.b])
    assert response.status_code == 200
    assert ctx.calls == [("vkusvill", [(202, 2.0, None)], False)]


@pytest.mark.parametrize("code,expect_actual", [("vkusvill", "a"), ("lenta", "b")])
def test_wrong_expected_product_is_409_before_the_shop(checkout, code, expect_actual):
    ctx = checkout
    wrong = getattr(ctx, expect_actual)
    response = _post(ctx, code=code, expected=[wrong])
    assert response.status_code == 409 and response.get_json().get("error")
    assert not ctx.calls


@pytest.mark.parametrize("expected", [None, [], [1, 2], [True], [0], [-1], [1.0], ["1"], "1", {}])
def test_expected_ids_must_be_a_parallel_positive_integer_list(checkout, expected):
    ctx = checkout
    response = _post(ctx, expected=expected)
    assert response.status_code == 400 and response.get_json().get("error")
    assert not ctx.calls


@pytest.mark.parametrize("change", ["fallback_gone", "fallback_mapping_gone", "unit_mismatch"])
def test_expected_fallback_that_no_longer_applies_is_409_before_the_shop(checkout, change):
    ctx = checkout
    if change == "fallback_gone":
        _set_stock(ctx, "vkusvill", ctx.b, False)
    elif change == "fallback_mapping_gone":
        repo.unconfirm_mapping(ctx.b, ctx.mappings[("vkusvill", ctx.b)])
    else:
        with repo.get_conn() as conn:
            conn.execute("UPDATE products SET unit='pcs' WHERE id=?", (ctx.b,))
            conn.commit()
    response = _post(ctx, expected=[ctx.b])
    assert response.status_code == 409
    assert not ctx.calls


def test_expected_ids_are_compared_in_input_order_not_as_a_set(checkout):
    ctx = checkout
    other = repo.upsert_product(Product(None, "Чай", unit="pcs"))
    repo.set_basket_item(ctx.basket, other, 1)
    shop = repo.get_store("vkusvill")
    sp = repo.upsert_store_product(shop.id, "303", "Чай", unit="pcs")
    repo.confirm_mapping(other, sp)
    repo.save_price(sp, 50, in_stock=True)
    stale = _post(ctx, product_ids=[ctx.a, other], expected=[other, ctx.b])
    assert stale.status_code == 409 and not ctx.calls
    good = _post(ctx, product_ids=[ctx.a, other], expected=[ctx.b, other])
    assert good.status_code == 200
    assert ctx.calls == [("vkusvill", [(202, 2.0, None), (303, 1.0, None)], False)]


@pytest.mark.parametrize("include_expected", [True, False])
def test_fallback_and_its_own_basket_line_sum_rounded_packs(checkout, include_expected):
    ctx = checkout
    repo.set_basket_item(ctx.basket, ctx.b, 0.5)
    response = _post(ctx, product_ids=[ctx.a, ctx.b],
                     expected=[ctx.b, ctx.b] if include_expected else ...)
    assert response.status_code == 200
    # 0,5 кг -> 2 упаковки по 400 г, и ещё 0,5 кг -> 2. Не 3 по суммарному весу.
    assert ctx.calls == [("vkusvill", [(202, 4.0, None)], False)]


def test_different_canonical_products_with_same_sku_are_still_rejected(checkout):
    ctx = checkout
    other = repo.upsert_product(Product(None, "Другой сыр весовой", unit="kg"))
    repo.set_basket_item(ctx.basket, other, 0.5)
    repo.confirm_mapping(other, ctx.mappings[("vkusvill", ctx.b)])
    response = _post(ctx, product_ids=[ctx.a, other], expected=[ctx.b, other])
    assert response.status_code == 422
    assert not ctx.calls


def test_merged_pack_count_is_checked_against_shop_limit(checkout):
    ctx = checkout
    repo.set_basket_item(ctx.basket, ctx.a, 8.1)  # 21 упаковка по 400 г
    repo.set_basket_item(ctx.basket, ctx.b, 8.1)  # ещё 21, всего 42 > лимита сети
    response = _post(ctx, product_ids=[ctx.a, ctx.b], expected=[ctx.b, ctx.b])
    assert response.status_code == 422
    assert not ctx.calls


def test_lenta_weighed_portions_are_rounded_before_merging(checkout):
    from app.connectors import lenta, mcp_client

    ctx = checkout
    _set_stock(ctx, "lenta", ctx.a, False)
    repo.set_basket_item(ctx.basket, ctx.a, 0.7)
    repo.set_basket_item(ctx.basket, ctx.b, 0.7)
    with repo.get_conn() as conn:
        conn.execute("UPDATE store_products SET raw_name=?, unit='kg', weight_g=500 WHERE id=?",
                     ("Сыр аналог весовой", ctx.mappings[("lenta", ctx.b)]))
        conn.commit()
    sent = []
    ctx.monkeypatch.setattr(service, "_cart_builder", lambda _code: lenta.cart_link)
    ctx.monkeypatch.setattr(lenta, "_weight_rules", lambda _sku, _point: {
        "weight": True, "weight_verified": True, "pack_g": 500, "pack_verified": True,
        "min": 1, "max": 20, "step": 1, "limits_verified": True,
    })
    ctx.monkeypatch.setattr(mcp_client, "call_tool", lambda _url, _code, _tool, arguments, **kw:
                            sent.append(arguments) or {"ok": True, "data": {"link": "https://lenta.com/cart"}})
    response = _post(ctx, code="lenta", product_ids=[ctx.a, ctx.b], expected=[ctx.b, ctx.b])
    assert response.status_code == 200
    assert sent == [{"items": [{"id": 302, "quantity": 4}]}]


def _prepare_lenta_piece_fallback(ctx, separate):
    _set_stock(ctx, "lenta", ctx.a, False)
    with repo.get_conn() as conn:
        conn.execute("UPDATE products SET unit='pcs', weight_g=100 WHERE id IN (?,?)", (ctx.a, ctx.b))
        conn.execute("UPDATE store_products SET raw_name=?, unit='kg', weight_g=300 WHERE id=?",
                     ("Сыр аналог весовой", ctx.mappings[("lenta", ctx.b)]))
        conn.commit()
    repo.save_price(ctx.mappings[("lenta", ctx.b)], 300, price_per_kg=1000, in_stock=True)
    repo.set_basket_item(ctx.basket, ctx.a, 3)
    if separate:
        repo.set_basket_item(ctx.basket, ctx.b, 2)


@pytest.mark.parametrize("separate,expected_count", [(False, 3), (True, 5)])
def test_lenta_piece_fallback_orders_the_same_number_of_portions_as_priced(
        checkout, separate, expected_count):
    from app.connectors import lenta, mcp_client

    ctx = checkout
    _prepare_lenta_piece_fallback(ctx, separate)
    shop = repo.get_store("lenta")
    assert service.line_price(ctx.b, shop, 3, "pcs", 100)["value"] == 900
    sent = []
    ctx.monkeypatch.setattr(service, "_cart_builder", lambda _code: lenta.cart_link)
    ctx.monkeypatch.setattr(lenta, "_weight_rules", lambda _sku, _point: {
        "weight": True, "weight_verified": True, "pack_g": 300, "pack_verified": True,
        "min": 1, "max": 20, "step": 1, "limits_verified": True,
    })
    ctx.monkeypatch.setattr(mcp_client, "call_tool", lambda _url, _code, _tool, arguments, **kw:
                            sent.append(arguments) or {"ok": True, "data": {"link": "https://lenta.com/cart"}})
    ids = [ctx.a, ctx.b] if separate else [ctx.a]
    expected = [ctx.b, ctx.b] if separate else [ctx.b]
    response = _post(ctx, code="lenta", product_ids=ids, expected=expected,
                     expected_skus=["302"] * len(ids))
    assert response.status_code == 200
    assert sent == [{"items": [{"id": 302, "quantity": expected_count}]}]


@pytest.mark.parametrize("rules", [
    None,
    {"weight_verified": True, "pack_verified": True, "limits_verified": True,
     "pack_g": 400, "min": 1, "max": 20, "step": 1},
    {"weight_verified": True, "pack_verified": True, "limits_verified": True,
     "pack_g": 300, "min": 1, "max": 4, "step": 1},
    {"weight_verified": True, "pack_verified": True, "limits_verified": True,
     "pack_g": 300, "min": 1, "max": 20, "step": 2},
])
def test_lenta_piece_fallback_rechecks_portion_and_merged_limits(checkout, rules):
    from app.connectors import lenta, mcp_client

    ctx = checkout
    _prepare_lenta_piece_fallback(ctx, True)
    sent = []
    ctx.monkeypatch.setattr(service, "_cart_builder", lambda _code: lenta.cart_link)
    ctx.monkeypatch.setattr(lenta, "_weight_rules", lambda _sku, _point: rules)
    ctx.monkeypatch.setattr(mcp_client, "call_tool", lambda *a, **kw: sent.append(a))
    response = _post(ctx, code="lenta", product_ids=[ctx.a, ctx.b], expected=[ctx.b, ctx.b])
    assert response.status_code == 424
    assert not sent


def test_lenta_piece_fallback_does_not_treat_volume_as_portion_mass(checkout):
    from app.connectors import lenta, mcp_client

    ctx = checkout
    _prepare_lenta_piece_fallback(ctx, False)
    with repo.get_conn() as conn:
        conn.execute("UPDATE store_products SET raw_name=? WHERE id=?",
                     ("Сыр аналог 300 мл", ctx.mappings[("lenta", ctx.b)]))
        conn.commit()
    assert service.line_price(ctx.b, repo.get_store("lenta"), 3, "pcs", 100) is None
    sent = []
    ctx.monkeypatch.setattr(service, "_cart_builder", lambda _code: lenta.cart_link)
    ctx.monkeypatch.setattr(mcp_client, "call_tool", lambda *a, **kw: sent.append(a))
    response = _post(ctx, code="lenta", expected=[ctx.b])
    assert response.status_code == 424
    assert not sent


@pytest.mark.parametrize("rules", [None, {
    "weight": True, "weight_verified": True, "pack_g": 500, "pack_verified": True,
    "min": 1, "max": 3, "step": 1, "limits_verified": True,
}])
def test_lenta_merged_weighed_goods_require_verified_portions_and_fit_the_total_limit(checkout, rules):
    from app.connectors import lenta, mcp_client

    ctx = checkout
    _set_stock(ctx, "lenta", ctx.a, False)
    repo.set_basket_item(ctx.basket, ctx.a, 0.7)
    repo.set_basket_item(ctx.basket, ctx.b, 0.7)
    with repo.get_conn() as conn:
        conn.execute("UPDATE store_products SET raw_name=?, unit='kg', weight_g=500 WHERE id=?",
                     ("Сыр аналог весовой", ctx.mappings[("lenta", ctx.b)]))
        conn.commit()
    sent = []
    ctx.monkeypatch.setattr(service, "_cart_builder", lambda _code: lenta.cart_link)
    ctx.monkeypatch.setattr(lenta, "_weight_rules", lambda _sku, _point: rules)
    ctx.monkeypatch.setattr(mcp_client, "call_tool", lambda *a, **k: sent.append(a))
    response = _post(ctx, code="lenta", product_ids=[ctx.a, ctx.b], expected=[ctx.b, ctx.b])
    assert response.status_code == 424 and not sent


def test_vkusvill_weighed_goods_sum_without_pretending_kilos_are_packs(checkout):
    ctx = checkout
    repo.set_basket_item(ctx.basket, ctx.a, 0.7)
    repo.set_basket_item(ctx.basket, ctx.b, 0.7)
    with repo.get_conn() as conn:
        conn.execute("UPDATE store_products SET raw_name=?, unit='kg', weight_g=NULL WHERE id=?",
                     ("Сыр аналог весовой", ctx.mappings[("vkusvill", ctx.b)]))
        conn.commit()
    response = _post(ctx, product_ids=[ctx.a, ctx.b], expected=[ctx.b, ctx.b])
    assert response.status_code == 200
    assert ctx.calls == [("vkusvill", [(202, 1.4, "kg")], False)]


def test_stock_change_during_link_is_409_even_when_basket_stamp_is_unchanged(checkout):
    ctx = checkout
    before = cartrun.stamp_of(ctx.basket)
    ctx.after_call = lambda: _set_stock(ctx, "vkusvill", ctx.a, True)
    response = _post(ctx, expected=[ctx.b])
    assert len(ctx.calls) == 1, "смена произошла уже при вызове магазина"
    assert cartrun.stamp_of(ctx.basket) == before, "наличие не входит в отпечаток корзины"
    assert response.status_code == 409 and "url" not in response.get_json()


@pytest.mark.parametrize("change", ["alternate_name", "alternate_weight", "mapping_name", "mapping_pack", "confirmation"])
def test_alternate_metadata_change_during_link_invalidates_response(checkout, change):
    ctx = checkout
    def mutate():
        with repo.get_conn() as conn:
            if change == "alternate_name":
                conn.execute("UPDATE products SET name=? WHERE id=?", ("Изменённый аналог", ctx.b))
            elif change == "alternate_weight":
                conn.execute("UPDATE products SET weight_g=500 WHERE id=?", (ctx.b,))
            elif change == "mapping_name":
                conn.execute("UPDATE store_products SET raw_name=? WHERE id=?",
                             ("Сыр аналог 400 мл", ctx.mappings[("vkusvill", ctx.b)]))
            elif change == "mapping_pack":
                conn.execute("UPDATE store_products SET weight_g=500 WHERE id=?", (ctx.mappings[("vkusvill", ctx.b)],))
            else:
                conn.execute("UPDATE product_mapping SET confirmed=0 WHERE product_id=? AND store_product_id=?",
                             (ctx.b, ctx.mappings[("vkusvill", ctx.b)]))
            conn.commit()
    ctx.after_call = mutate
    response = _post(ctx, expected=[ctx.b])
    assert len(ctx.calls) == 1
    assert response.status_code == 409 and "url" not in response.get_json()


def test_volume_of_alternate_is_not_treated_as_a_pack_weight(checkout):
    ctx = checkout
    with repo.get_conn() as conn:
        conn.execute("UPDATE store_products SET raw_name=? WHERE id=?",
                     ("Молоко аналог 400 мл", ctx.mappings[("vkusvill", ctx.b)]))
        conn.commit()
    response = _post(ctx, expected=[ctx.b])
    assert response.status_code == 422
    assert not ctx.calls


@pytest.mark.parametrize("name,grams,expected_status,expected_qty", [
    ("Груша аналог 230 г", 230, 200, 0.46),
    ("Вода аналог 1 л", 1000, 422, None),
])
def test_piece_to_weight_uses_alternates_mass_not_originals(checkout, name, grams, expected_status, expected_qty):
    ctx = checkout
    with repo.get_conn() as conn:
        conn.execute("UPDATE products SET unit='pcs', weight_g=500 WHERE id=?", (ctx.a,))
        conn.execute("UPDATE products SET name=?, unit='pcs', weight_g=? WHERE id=?", (name, grams, ctx.b))
        conn.execute("UPDATE store_products SET raw_name=?, unit='kg', weight_g=NULL WHERE id=?",
                     ("Аналог весовой", ctx.mappings[("vkusvill", ctx.b)]))
        conn.commit()
    repo.set_basket_item(ctx.basket, ctx.a, 2)
    response = _post(ctx, expected=[ctx.b])
    assert response.status_code == expected_status
    if expected_status == 200:
        assert ctx.calls == [("vkusvill", [(202, expected_qty, "kg")], False)]
    else:
        assert not ctx.calls


def test_cartfill_uses_selected_basket_and_fallback_in_selected_network(checkout):
    ctx = checkout
    repo.set_basket_item(ctx.basket, ctx.b, 0.5)
    shop = repo.get_store("vkusvill")
    lines = [VariantLine(store_code=shop.code, store_name=shop.name, card_id=None, card_name=None,
                         product_id=pid, product_name=name, qty=0.5, price=200)
             for pid, name in ((ctx.a, "Сыр исходный"), (ctx.b, "Сыр аналог"))]
    part = StoreBreakdown(store_code=shop.code, store_name=shop.name, subtotal=400,
                          delivery=0, discount=0, total=400, lines=lines)
    variant = Variant(stores=[part], total=400, baseline=400)
    seen_baskets = []
    ctx.monkeypatch.setattr(cartfill, "preferred_variant", lambda bid: seen_baskets.append(bid) or variant)
    # Более поздняя корзина намеренно не содержит аналог: её подставлять нельзя.
    newer = repo.create_basket("Новая другая")
    with repo.get_conn() as conn:
        conn.execute("UPDATE baskets SET created_at=datetime(created_at, '+1 day') WHERE id=?", (newer,))
        conn.commit()
    report = cartfill.run([PHONE], basket=ctx.basket)
    assert seen_baskets == [ctx.basket]
    assert any("ссылк" in line for line in report)
    assert ctx.calls == [("vkusvill", [(202, 4.0, None)], False)]


def test_cartfill_does_not_create_partial_link_when_another_item_has_no_sku(checkout):
    ctx = checkout
    missing = repo.upsert_product(Product(None, "Неизвестный товар", unit="pcs"))
    repo.set_basket_item(ctx.basket, missing, 1)
    shop = repo.get_store("vkusvill")
    lines = [VariantLine(store_code=shop.code, store_name=shop.name, card_id=None, card_name=None,
                         product_id=pid, product_name=name, qty=qty, price=100)
             for pid, name, qty in ((ctx.a, "Сыр исходный", 0.5), (missing, "Неизвестный товар", 1))]
    part = StoreBreakdown(store_code=shop.code, store_name=shop.name, subtotal=200,
                          delivery=0, discount=0, total=200, lines=lines)
    ctx.monkeypatch.setattr(cartfill, "preferred_variant",
                            lambda _bid: Variant(stores=[part], total=200, baseline=200))
    report = cartfill.run([PHONE], basket=ctx.basket)
    assert not ctx.calls
    assert any("ссылку" in line.lower() and "не" in line.lower() for line in report)


def test_cartfill_hides_link_if_fallback_changes_during_creation(checkout):
    ctx = checkout
    shop = repo.get_store("vkusvill")
    line = VariantLine(store_code=shop.code, store_name=shop.name, card_id=None, card_name=None,
                       product_id=ctx.a, product_name="Сыр исходный", qty=0.5, price=200)
    part = StoreBreakdown(store_code=shop.code, store_name=shop.name, subtotal=200,
                          delivery=0, discount=0, total=200, lines=[line])
    ctx.monkeypatch.setattr(cartfill, "preferred_variant",
                            lambda _bid: Variant(stores=[part], total=200, baseline=200))
    ctx.after_call = lambda: _set_stock(ctx, "vkusvill", ctx.a, True)
    report = cartfill.run([PHONE], basket=ctx.basket)
    assert len(ctx.calls) == 1
    assert any("измен" in line.lower() for line in report)
    assert all("https://" not in line for line in report)


def test_optimizer_keeps_the_actual_product_for_each_network(checkout):
    from app.models import BasketLine
    from app.optimizer import optimize

    ctx = checkout
    vv, lenta = repo.get_store("vkusvill"), repo.get_store("lenta")
    line = BasketLine(product_id=ctx.a, name="Сыр исходный", unit="kg", qty=0.5,
                      prices={"vkusvill": 200, "lenta": 200},
                      in_stock={"vkusvill": True, "lenta": True}, fallback={"vkusvill": ctx.b})
    variants = optimize([line], [vv, lenta], {}, baseline=200, penalty=0, top_n=2, max_stores=1)
    actual = {variant.stores[0].store_code: variant.stores[0].lines[0].expected_product_id
              for variant in variants}
    assert actual == {"vkusvill": ctx.b, "lenta": ctx.a}


def test_calculated_alternate_reaches_cartfill_as_the_expected_sku(checkout):
    from app.optimizer import optimize

    ctx = checkout
    shop = repo.get_store("vkusvill")
    lines = service.build_basket_lines(ctx.basket)
    variants = optimize(lines, [shop], {}, baseline=200, penalty=0, top_n=1, max_stores=1)
    assert variants and variants[0].stores[0].lines[0].expected_product_id == ctx.b
    note = cartfill.fill_store(PHONE, variants[0].stores[0], basket_id=ctx.basket)
    assert "https://vkusvill.ru/" in note
    assert ctx.calls == [("vkusvill", [(202, 2.0, None)], False)]


@pytest.mark.parametrize("expected_original", [True, False])
def test_cartfill_refuses_when_calculated_product_differs_before_link(checkout, expected_original):
    ctx = checkout
    # Текущий выбор: во ВкусВилле Б, в Ленте А. Требуем обратный выбор из прошлого расчёта.
    code = "vkusvill" if expected_original else "lenta"
    expected = ctx.a if expected_original else ctx.b
    shop = repo.get_store(code)
    line = VariantLine(store_code=code, store_name=shop.name, card_id=None, card_name=None,
                       product_id=ctx.a, product_name="Сыр исходный", qty=0.5, price=200,
                       expected_product_id=expected)
    part = StoreBreakdown(store_code=code, store_name=shop.name, subtotal=200,
                          delivery=0, discount=0, total=200, lines=[line])
    note = cartfill.fill_store(PHONE, part, basket_id=ctx.basket)
    assert "измен" in note.lower()
    assert not ctx.calls and "https://" not in note


def test_cartfill_cannot_validate_a_calculated_line_without_basket_id(checkout):
    ctx = checkout
    shop = repo.get_store("vkusvill")
    line = VariantLine(store_code=shop.code, store_name=shop.name, card_id=None, card_name=None,
                       product_id=ctx.a, product_name="Сыр исходный", qty=0.5, price=200,
                       expected_product_id=ctx.a)
    part = StoreBreakdown(store_code=shop.code, store_name=shop.name, subtotal=200,
                          delivery=0, discount=0, total=200, lines=[line])
    assert "измен" in cartfill.fill_store(PHONE, part).lower()
    assert not ctx.calls


@pytest.mark.parametrize("change_during_verify", [False, True])
def test_browser_cartfill_uses_fallback_and_rechecks_before_writing(checkout, change_during_verify):
    from app import cartplan
    from app.shopbrowser import cart, driver, store as browser_store

    ctx = checkout
    shop = repo.get_store("magnit")
    for pid, sku, stock in ((ctx.a, "501", False), (ctx.b, "502", True)):
        sp = repo.upsert_store_product(shop.id, sku, "Сыр 400 г", unit="pcs", weight_g=400)
        repo.confirm_mapping(pid, sp)
        repo.save_price(sp, 100, in_stock=stock)
        ctx.mappings[("magnit", pid)] = sp
    line = VariantLine(store_code="magnit", store_name=shop.name, card_id=None, card_name=None,
                       product_id=ctx.a, product_name="Сыр исходный", qty=0.5, price=200,
                       expected_product_id=ctx.b)
    part = StoreBreakdown(store_code="magnit", store_name=shop.name, subtotal=200,
                          delivery=0, discount=0, total=200, lines=[line])
    planned, started = [], []

    def build(_code, rows, **kwargs):
        planned.extend(row.product_id for row in rows)
        if change_during_verify:
            _set_stock(ctx, "magnit", ctx.a, True)
        return SimpleNamespace(lines=["one"], unknown=[], total=200, note="")

    ctx.monkeypatch.setattr(cartplan, "build", build)
    ctx.monkeypatch.setattr(cartplan, "why_not", lambda _code: "")
    ctx.monkeypatch.setattr(browser_store, "load", lambda _code: {})
    ctx.monkeypatch.setattr(cart, "already_sent", lambda _code: None)
    ctx.monkeypatch.setattr(cart, "start", lambda *a, **k: started.append(a) or True)
    ctx.monkeypatch.setattr(cart, "progress", lambda _code: {"items": [{"ok": True}]})
    ctx.monkeypatch.setattr(driver, "close", lambda *a: None)
    note = cartfill.fill_store(PHONE, part, basket_id=ctx.basket)
    assert planned == [ctx.b]
    if change_during_verify:
        assert not started and "измен" in note.lower()
    else:
        assert len(started) == 1 and "легло" in note.lower()


@pytest.mark.parametrize("without_basket", [False, True], ids=["current", "legacy"])
def test_cartfill_refuses_fresh_stub_over_older_real_mapping(checkout, without_basket):
    from app import cartplan, matcher
    from app.shopbrowser import cart, driver, store as browser_store

    ctx = checkout
    shop = repo.get_store("magnit")
    real = repo.upsert_store_product(shop.id, "501", "Сыр 400 г", unit="pcs", weight_g=400)
    repo.confirm_mapping(ctx.a, real)
    stub = repo.upsert_store_product(shop.id, "list-new", "Сыр из списка", unit="pcs", weight_g=400)
    repo.confirm_mapping(ctx.a, stub)
    repo.save_price(stub, 100, in_stock=True)
    assert repo.confirmed_mapping(ctx.a, shop.id)["id"] == stub
    assert repo.confirmed_mapping(ctx.a, shop.id, real_only=True)["id"] == real
    line = VariantLine(store_code="magnit", store_name=shop.name, card_id=None, card_name=None,
                       product_id=ctx.a, product_name="Сыр исходный", qty=0.5, price=200,
                       expected_product_id=None if without_basket else ctx.a)
    part = StoreBreakdown(store_code="magnit", store_name=shop.name, subtotal=200,
                          delivery=0, discount=0, total=200, lines=[line])
    started = []
    ctx.monkeypatch.setattr(matcher, "refresh_prices", lambda *a, **k: None)
    ctx.monkeypatch.setattr(cartplan, "why_not", lambda _code: "")
    ctx.monkeypatch.setattr(browser_store, "load", lambda _code: {})
    ctx.monkeypatch.setattr(cart, "already_sent", lambda _code: None)
    ctx.monkeypatch.setattr(cart, "start", lambda *a, **k: started.append(a) or True)
    ctx.monkeypatch.setattr(driver, "close", lambda *a: None)
    note = cartfill.fill_store(PHONE, part, basket_id=None if without_basket else ctx.basket)
    assert not started
    assert "пересчитайте" in note.lower() or "связ" in note.lower()


@pytest.mark.parametrize("mode", ["same", "rebind", "sku_edit", "legacy"])
@pytest.mark.parametrize("original_in_stock", [False, True], ids=["fallback", "original"])
def test_cartfill_preserves_article_from_price_calculation(checkout, mode, original_in_stock):
    from app import cartplan, matcher
    from app.optimizer import optimize
    from app.shopbrowser import cart, driver, store as browser_store

    ctx = checkout
    shop = repo.get_store("magnit")
    for pid, sku, stock in ((ctx.a, "501", original_in_stock), (ctx.b, "502", True)):
        sp = repo.upsert_store_product(shop.id, sku, "Сыр 400 г", unit="pcs", weight_g=400)
        repo.confirm_mapping(pid, sp)
        repo.save_price(sp, 100, in_stock=stock)
        ctx.mappings[("magnit", pid)] = sp
    lines = service.build_basket_lines(ctx.basket)
    variants = optimize(lines, [shop], {}, baseline=200, penalty=0, top_n=1, max_stores=1)
    part = variants[0].stores[0]
    actual = ctx.a if original_in_stock else ctx.b
    sku = "501" if original_in_stock else "502"
    assert part.lines[0].expected_product_id == actual
    if mode == "legacy":
        part.lines[0].expected_sku = None
    stamp = cartrun.stamp_of(ctx.basket)
    if mode in ("rebind", "legacy"):
        new = repo.upsert_store_product(shop.id, "503", "Сыр новый 400 г", unit="pcs", weight_g=400)
        repo.confirm_mapping(actual, new)
        repo.save_price(new, 100, in_stock=True)
    elif mode == "sku_edit":
        with repo.get_conn() as conn:
            conn.execute("UPDATE store_products SET sku='503' WHERE id=?", (ctx.mappings[("magnit", actual)],))
            conn.commit()
    assert cartrun.stamp_of(ctx.basket) == stamp
    started = []
    ctx.monkeypatch.setattr(matcher, "refresh_prices", lambda *a, **k: None)
    ctx.monkeypatch.setattr(cartplan, "why_not", lambda _code: "")
    ctx.monkeypatch.setattr(browser_store, "load", lambda _code: {})
    ctx.monkeypatch.setattr(cart, "already_sent", lambda _code: None)
    ctx.monkeypatch.setattr(cart, "start", lambda *a, **k: started.append(a) or True)
    ctx.monkeypatch.setattr(cart, "progress", lambda _code: {"items": [{"ok": True}]})
    ctx.monkeypatch.setattr(driver, "close", lambda *a: None)
    note = cartfill.fill_store(PHONE, part, basket_id=ctx.basket)
    if mode in ("rebind", "sku_edit"):
        assert not started and "измен" in note.lower()
    else:
        assert len(started) == 1 and "легло" in note.lower()
    if mode != "legacy":
        assert part.lines[0].expected_sku == sku
