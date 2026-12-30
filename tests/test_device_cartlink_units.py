"""Количество в запасной ссылке Ленты, без обращений к сети."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import repo, storefind, users
from app.connectors import lenta, mcp_client
from app.models import Candidate, Location


@pytest.fixture
def chain(monkeypatch):
    seen = []
    search = []
    monkeypatch.setattr(users, "current", lambda: "test")
    monkeypatch.setattr(repo, "get_store", lambda code: SimpleNamespace(id=9, code=code))
    monkeypatch.setattr(storefind, "configured_location", lambda _: Location(store_id="1"))
    monkeypatch.setattr(lenta, "_weight_rules", lambda sku, location: {
        "weight": True, "weight_verified": True, "pack_g": 500, "pack_verified": True,
        "min": 1, "max": 20, "step": 1, "limits_verified": True,
    })

    def search_product(code, name, **kwargs):
        search.append(name)
        return {"ok": True, "found": [{"sku": "123", "name": name,
                                       "unit": "pcs", "pack_g": 400}]}

    def call(_url, _chain, tool, arguments, **kwargs):
        seen.append((tool, arguments))
        return {"ok": True, "data": {"link": "https://lenta.com/basket/?share_id=test"}}

    monkeypatch.setattr(storefind, "find", search_product)
    monkeypatch.setattr(mcp_client, "call_tool", call)
    return seen, search


def _mapping(monkeypatch, *, name, unit, pack, product_unit="kg", product_name="Сыр весовой", product_weight=None):
    product = SimpleNamespace(id=42, name=product_name, unit=product_unit, weight_g=product_weight)
    mapping = {"sku": "123", "raw_name": name, "unit": unit, "weight_g": pack}
    monkeypatch.setattr(repo, "get_product", lambda pid: product if pid == 42 else None)
    monkeypatch.setattr(repo, "confirmed_mapping", lambda pid, store_id, **kw: mapping if pid == 42 else None)


@pytest.mark.parametrize("legacy", [True, False])
def test_seven_hundred_grams_as_two_four_hundred_gram_packs(chain, monkeypatch, legacy):
    seen, search = chain
    _mapping(monkeypatch, name="Сыр 400 г", unit="pcs", pack=400)
    item = {"product_id": 42, "name": "Сыр 400 г", "qty": 0.7, "pack_g": 400}
    if not legacy:
        item.update(sku="123", per="kg", unit="pcs", clicks=2)
    answer = storefind.cart_link("lenta", [item])
    assert answer["ok"] is True
    assert seen == [("storefront_cart_link_create", {"items": [{"id": 123, "quantity": 2}]})]
    assert search == [], "подтверждённый артикул не заменяем результатом поиска"


@pytest.mark.parametrize("legacy", [True, False])
def test_weighed_goods_use_lentas_verified_portions(chain, monkeypatch, legacy):
    seen, search = chain
    _mapping(monkeypatch, name="Сыр весовой", unit="kg", pack=500)
    item = {"product_id": 42, "name": "Сыр весовой", "qty": 0.7}
    if not legacy:
        item.update(sku="123", per="kg", unit="kg", clicks=1)
    answer = storefind.cart_link("lenta", [item])
    assert answer["ok"] is True
    assert seen == [("storefront_cart_link_create", {"items": [{"id": 123, "quantity": 2}]})]
    assert search == []


def test_candidate_retains_the_store_unit(chain):
    row = storefind._candidate("lenta", Candidate("lenta", "123", "Сыр весовой", unit="kg"), None, "Сыр")
    assert row["unit"] == "kg"


@pytest.mark.parametrize("unit,pack,name", [("pcs", 500, "Молоко 0,5 л"), ("kg", None, "Вода на вес")])
def test_unknown_mass_never_creates_a_link(chain, monkeypatch, unit, pack, name):
    seen, _ = chain
    if unit == "pcs":
        _mapping(monkeypatch, name=name, unit=unit, pack=pack, product_unit="kg")
        item = {"product_id": 42, "name": name, "qty": 1, "sku": "123", "per": "kg", "unit": unit}
    else:
        _mapping(monkeypatch, name=name, unit=unit, pack=pack, product_unit="pcs",
                 product_name="Вода 1 л", product_weight=1000)
        item = {"product_id": 42, "name": name, "qty": 1, "sku": "123"}
    answer = storefind.cart_link("lenta", [item])
    assert not answer["ok"] and "вес" in answer["why"].lower()
    assert seen == []


def test_lenta_missing_weight_rules_do_not_guess_a_portion(chain, monkeypatch):
    seen, _ = chain
    _mapping(monkeypatch, name="Сыр весовой", unit="kg", pack=500)
    monkeypatch.setattr(lenta, "_weight_rules", lambda *args: None)
    answer = storefind.cart_link("lenta", [{"product_id": 42, "name": "Сыр весовой", "qty": 0.7}])
    assert not answer["ok"] and "порцию" in answer["why"] and seen == []


def test_clicks_of_merged_lines_are_not_recomputed_as_one_pack(chain, monkeypatch):
    seen, _ = chain
    _mapping(monkeypatch, name="Сыр 400 г", unit="pcs", pack=400)
    item = {"product_id": 42, "name": "Сыр 400 г", "qty": 1, "pack_g": 400,
            "sku": "123", "per": "kg", "unit": "pcs", "clicks": 4, "merged": True}
    assert storefind.cart_link("lenta", [item])["ok"] is True
    assert seen[0][1]["items"] == [{"id": 123, "quantity": 4}]


def test_search_result_does_not_reuse_clicks_for_another_sku(chain, monkeypatch):
    seen, _ = chain
    monkeypatch.setattr(repo, "get_product", lambda _: None)
    monkeypatch.setattr(repo, "confirmed_mapping", lambda *a, **k: None)
    item = {"name": "Сыр 400 г", "qty": 0.7, "sku": "999", "pack_g": 400,
            "per": "kg", "unit": "pcs", "clicks": 2}
    answer = storefind.cart_link("lenta", [item])
    assert not answer["ok"] and "артикул" in answer["why"].lower()
    assert seen == []


def test_new_search_uses_found_pack_not_the_original_products_pack(chain, monkeypatch):
    seen, _ = chain
    monkeypatch.setattr(repo, "get_product", lambda _: None)
    item = {"name": "Сыр 400 г", "qty": 0.7, "pack_g": 1000, "per": "kg"}
    answer = storefind.cart_link("lenta", [item])
    assert answer["ok"] is True
    assert seen[0][1]["items"] == [{"id": 123, "quantity": 2}]


def test_old_phone_quantity_was_already_converted_from_piece_to_kilos(chain, monkeypatch):
    seen, _ = chain
    _mapping(monkeypatch, name="Сыр весовой", unit="kg", pack=500, product_unit="pcs",
             product_name="Сыр 500 г", product_weight=500)
    # Две штуки по 500 г cartplan уже записал как 1 кг, не 1 штуку.
    answer = storefind.cart_link("lenta", [{"product_id": 42, "name": "Сыр весовой", "qty": 1}])
    assert answer["ok"] is True
    assert seen[0][1]["items"] == [{"id": 123, "quantity": 2}]


def test_weight_without_qty_and_old_phone_gets_no_guessed_link(chain, monkeypatch):
    seen, _ = chain
    _mapping(monkeypatch, name="Сыр весовой", unit="kg", pack=500)
    answer = storefind.cart_link("lenta", [{"product_id": 42, "name": "Сыр весовой"}])
    assert not answer["ok"] and seen == []


def test_changed_pack_refuses_old_clicks(chain, monkeypatch):
    seen, _ = chain
    _mapping(monkeypatch, name="Сыр 500 г", unit="pcs", pack=500)
    item = {"product_id": 42, "name": "Сыр 400 г", "qty": 0.7, "pack_g": 400,
            "sku": "123", "per": "kg", "unit": "pcs", "clicks": 2}
    answer = storefind.cart_link("lenta", [item])
    assert not answer["ok"] and "фасовка" in answer["why"].lower()
    assert seen == []


@pytest.mark.parametrize("qty,clicks,extra", [
    (0.7, 1, {}),                        # меньше даже минимальных двух упаковок
    (12.4, 30, {"capped": True}),       # в исходном наряде обрезано до 30
    (12.4, 30, {"capped": False}),      # даже ошибочный флаг не заменит расчёт
    (12.0, 30, {"merged": True}),       # не знаем, обрезалась ли сумма строк
    (1.0, 4, {}),                        # лишние упаковки без пометки объединения
])
def test_truncated_or_stale_click_count_is_refused(chain, monkeypatch, qty, clicks, extra):
    seen, _ = chain
    _mapping(monkeypatch, name="Сыр 400 г", unit="pcs", pack=400)
    item = {"product_id": 42, "name": "Сыр 400 г", "qty": qty, "pack_g": 400,
            "sku": "123", "per": "kg", "unit": "pcs", "clicks": clicks, **extra}
    answer = storefind.cart_link("lenta", [item])
    assert not answer["ok"] and seen == []


def test_exactly_thirty_packs_with_explicit_no_cap_is_allowed(chain, monkeypatch):
    seen, _ = chain
    _mapping(monkeypatch, name="Сыр 400 г", unit="pcs", pack=400)
    item = {"product_id": 42, "name": "Сыр 400 г", "qty": 12, "pack_g": 400,
            "sku": "123", "per": "kg", "unit": "pcs", "clicks": 30, "capped": False}
    assert storefind.cart_link("lenta", [item])["ok"] is True
    assert seen[0][1]["items"] == [{"id": 123, "quantity": 30}]


def test_old_merged_sku_cannot_reconstruct_per_item_rounding(tmp_path, monkeypatch):
    from app import config
    from app.models import Product

    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(users, "USERS_DIR", str(tmp_path / "users"))
    users.open_workspace("79991709996")
    try:
        shop = repo.get_store("lenta")
        sp = repo.upsert_store_product(shop.id, "123", "Сыр 400 г", weight_g=400, unit="pcs")
        ids = [repo.upsert_product(Product(None, name, unit="kg")) for name in ("Сыр первый", "Сыр второй")]
        for pid in ids:
            repo.confirm_mapping(pid, sp)
        sent = []
        monkeypatch.setattr(storefind, "configured_location", lambda _: Location(store_id="1"))
        monkeypatch.setattr(mcp_client, "call_tool", lambda _u, _c, _t, arguments, **k:
                            sent.append(arguments) or {"ok": True, "data": {"link": "https://lenta.com/x"}})
        old = {"product_id": ids[0], "name": "Сыр 400 г", "qty": 1, "pack_g": 400}
        answer = storefind.cart_link("lenta", [old])
        assert not answer["ok"] and "несколькими" in answer["why"].lower()
        assert sent == []
        new = {**old, "sku": "123", "per": "kg", "unit": "pcs", "clicks": 4, "merged": True}
        assert storefind.cart_link("lenta", [new])["ok"] is True
        assert sent[0]["items"] == [{"id": 123, "quantity": 4}]
    finally:
        users.deactivate()


def test_old_piece_request_without_units_keeps_its_quantity(chain):
    seen, _ = chain
    answer = storefind.cart_link("lenta", [{"name": "Молоко 1 л", "qty": 2}])
    assert answer["ok"] is True
    assert seen[0][1]["items"] == [{"id": 123, "quantity": 2}]


def test_capped_weighed_row_does_not_create_a_link(chain, monkeypatch):
    seen, _ = chain
    _mapping(monkeypatch, name="Сыр весовой", unit="kg", pack=500)
    item = {"product_id": 42, "name": "Сыр весовой", "qty": 30.1,
            "sku": "123", "per": "kg", "unit": "kg", "clicks": 30, "capped": True}
    assert not storefind.cart_link("lenta", [item])["ok"]
    assert seen == []


def test_actual_device_door_reads_the_authenticated_workplace(tmp_path, monkeypatch):
    from app import api, config
    from app.models import Product
    from app.web import create_app

    phone = "79991709995"
    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(users, "USERS_DIR", str(tmp_path / "users"))
    users.open_workspace(phone)
    try:
        product_id = repo.upsert_product(Product(None, "Сыр весовой", unit="kg"))
        shop = repo.get_store("lenta")
        sp = repo.upsert_store_product(shop.id, "123", "Сыр 400 г", weight_g=400, unit="pcs")
        repo.confirm_mapping(product_id, sp)
        secret = api.workplace_secret()
    finally:
        users.deactivate()
    sent = []
    monkeypatch.setattr(storefind, "configured_location", lambda _: Location(store_id="1"))
    monkeypatch.setattr(storefind, "find", lambda *a, **k: pytest.fail("артикул подтверждён"))
    monkeypatch.setattr(mcp_client, "call_tool", lambda _u, _c, _t, arguments, **k:
                        sent.append(arguments) or {"ok": True, "data": {"link": "https://lenta.com/x"}})
    app = create_app()
    app.config["TESTING"] = True
    try:
        response = app.test_client().post("/api/device/cartlink", json={
            "workplace": phone, "secret": secret, "store": "lenta",
            "items": [{"product_id": product_id, "name": "Сыр 400 г", "qty": 0.7, "pack_g": 400}],
        })
        assert response.status_code == 200 and response.get_json()["ok"] is True
        assert sent == [{"items": [{"id": 123, "quantity": 2}]}]
    finally:
        users.deactivate()


@pytest.mark.parametrize("each,capped,expected", [(0.5, False, 4), (6.0, False, 30), (6.1, True, None)])
def test_real_phone_plan_to_link_preserves_merged_rounding(tmp_path, monkeypatch, each, capped, expected):
    from app import config, freshness, phonecart
    from app.models import Product

    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(users, "USERS_DIR", str(tmp_path / "users"))
    monkeypatch.setattr(freshness, "price_for", lambda *a, **k: None)
    users.open_workspace("79991709997")
    try:
        basket = repo.create_basket("Покупки")
        shop = repo.get_store("lenta")
        sp = repo.upsert_store_product(shop.id, "123", "Сыр 400 г", weight_g=400, unit="pcs")
        for name in ("Сыр первый", "Сыр второй"):
            pid = repo.upsert_product(Product(None, name, unit="kg"))
            repo.confirm_mapping(pid, sp)
            repo.set_basket_item(basket, pid, each)
        plan = phonecart.plan({"store": "lenta", "basket": basket})
        assert len(plan["lines"]) == 1
        line = plan["lines"][0]
        assert len(line["product_ids"]) == 2
        if capped:
            assert line["capped"] is True
        elif expected == 30:
            assert line["capped"] is False
        line["merged"] = True  # этот признак Android выводит из product_ids
        sent = []
        monkeypatch.setattr(storefind, "configured_location", lambda _: Location(store_id="1"))
        monkeypatch.setattr(mcp_client, "call_tool", lambda _u, _c, _t, arguments, **k:
                            sent.append(arguments) or {"ok": True, "data": {"link": "https://lenta.com/x"}})
        answer = storefind.cart_link("lenta", [line])
        if capped:
            assert not answer["ok"] and sent == []
        else:
            assert answer["ok"] and sent[0]["items"] == [{"id": 123, "quantity": expected}]
    finally:
        users.deactivate()
