"""Импорт выбранных товаров каталога не объединяет разные позиции."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from app import config, db, repo, users
from app.catalog import store
from app.models import Product
from app.web import create_app, spa_api

PHONE = "79990192701"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(users, "USERS_DIR", str(tmp_path / "users"))
    monkeypatch.setattr(users, "PIN_FILE", str(tmp_path / "pin.json"))
    monkeypatch.setattr(store, "path", lambda: str(tmp_path / "catalog.db"))
    monkeypatch.setattr(spa_api, "_auto_start_server_carts", lambda *args: [])
    store.init()
    catalog = {
        101: {"name": "Творог", "brand": "Речной", "weight_g": 200, "unit": "pcs"},
        102: {"name": "Творог", "brand": "Речной", "weight_g": 400, "unit": "pcs"},
        103: {"name": "Творог", "brand": "Речной", "weight_g": 200, "unit": "pcs"},
    }
    monkeypatch.setattr(store, "item", lambda item_id: catalog.get(item_id))
    monkeypatch.setattr(store, "item_rows", lambda item_id: [{
        "chain": "lenta", "sku": str(700000 + item_id), "name": "Творог",
        "weight_g": catalog[item_id]["weight_g"], "unit": "pcs", "price": 100,
        "in_stock": True,
    }])
    monkeypatch.setattr(store, "search_items", lambda *args, **kwargs: [
        {"id": mid, **item} for mid, item in catalog.items()
    ])
    monkeypatch.setattr(store, "batch_item_rows", lambda ids, **kwargs: {
        mid: store.item_rows(mid) for mid in ids
    })
    monkeypatch.setattr(store, "request_details", lambda *args: None)
    client = create_app().test_client()
    auth = client.post("/api/auth/login", json={"phone": PHONE}).get_json()
    headers = {"Authorization": "Bearer " + auth["token"]}
    return client, headers, catalog


def test_search_shows_different_catalog_products_with_same_name(workspace):
    client, headers, _ = workspace
    response = client.get("/api/search", query_string={"q": "Творог"}, headers=headers)
    assert response.status_code == 200
    products = [row["product"] for row in response.get_json()["results"]]
    for row in response.get_json()["results"]:
        assert f"{row['product']['weight_g']:g} г" in row["small"]
    assert {(p["id"], p["weight_g"]) for p in products} == {
        (-101, 200), (-102, 400), (-103, 200),
    }
    body = {"products": [products[0]], "lastBasketId": 1,
            "baskets": [{"id": 1, "name": "Покупки"}],
            "basketItems": {"1": [{"basket_id": 1, "product_id": products[0]["id"], "qty": 1}]}}
    imported = client.post("/api/sync", json=body, headers=headers)
    assert imported.status_code == 200
    saved_id = imported.get_json()["snapshot"]["basketItems"]["1"][0]["product_id"]
    products = [row["product"] for row in client.get(
        "/api/search", query_string={"q": "Творог"}, headers=headers
    ).get_json()["results"]]
    assert len(products) == 3
    assert sum(p["id"] == saved_id for p in products) == 1


def test_sync_keeps_separate_catalog_masters_weights_and_skus(workspace):
    client, headers, catalog = workspace
    body = {
        "products": [{"id": -mid, **item} for mid, item in catalog.items()],
        "lastBasketId": 1,
        "baskets": [{"id": 1, "name": "Покупки"}],
        "basketItems": {"1": [
            {"basket_id": 1, "product_id": -101, "qty": 1},
            {"basket_id": 1, "product_id": -102, "qty": 2},
            {"basket_id": 1, "product_id": -103, "qty": 3},
        ]},
    }
    response = client.post("/api/sync", json=body, headers=headers)
    assert response.status_code == 200
    lines = response.get_json()["snapshot"]["basketItems"]["1"]
    assert len(lines) == 3
    users.open_workspace(PHONE)
    try:
        with db.get_conn() as conn:
            rows = conn.execute(
                "SELECT p.id, p.master_id, p.weight_g, bi.qty, sp.sku "
                "FROM products p JOIN basket_items bi ON bi.product_id=p.id "
                "JOIN product_mapping pm ON pm.product_id=p.id AND pm.confirmed=1 "
                "JOIN store_products sp ON sp.id=pm.store_product_id "
                "WHERE bi.basket_id=1 ORDER BY p.master_id"
            ).fetchall()
        assert [(r["master_id"], r["weight_g"], r["qty"], r["sku"]) for r in rows] == [
            (101, 200, 1, "700101"), (102, 400, 2, "700102"), (103, 200, 3, "700103"),
        ]
        ids = {r["master_id"]: r["id"] for r in rows}
    finally:
        users.deactivate()

    # Повторно отправленный старый временный ID должен попасть в ту же карточку.
    retry = client.post("/api/sync", json=body, headers=headers)
    assert retry.status_code == 200
    again = retry.get_json()["snapshot"]["basketItems"]["1"]
    assert {line["product_id"] for line in again} == set(ids.values())
    assert sorted(line["qty"] for line in again) == [1, 2, 3]


def test_unlinked_personal_product_different_weight_is_not_reused(workspace):
    _, _, catalog = workspace
    users.open_workspace(PHONE)
    try:
        other = repo.upsert_product(Product(id=None, name="Творог", brand="Речной", weight_g=400, unit="pcs"))
        imported = spa_api._import_catalog_product(101, catalog[101])
        assert imported != other
        assert repo.master_of(other) is None
        assert repo.master_of(imported)["master_id"] == 101
        assert repo.get_product(other).weight_g == 400
        assert repo.get_product(imported).weight_g == 200
    finally:
        users.deactivate()


def test_matching_unlinked_product_is_reused_but_confirmed_mapping_is_not_moved(workspace):
    _, _, catalog = workspace
    users.open_workspace(PHONE)
    try:
        legacy = repo.upsert_product(Product(id=None, name="Творог", brand="Речной", weight_g=200, unit="pcs"))
        assert spa_api._import_catalog_product(101, catalog[101]) == legacy
        assert spa_api._import_catalog_product(101, catalog[101]) == legacy

        # Ручное подтверждение другой связи нельзя заменять догадкой по названию.
        personal = repo.upsert_product(Product(id=None, name="Творог", brand="Речной", weight_g=400, unit="pcs"))
        sid = repo.get_store("lenta").id
        spid = repo.upsert_store_product(sid, "799999", "Творог 400 г")
        repo.confirm_mapping(personal, spid)
        imported = spa_api._import_catalog_product(102, catalog[102])
        assert imported not in (legacy, personal)
        assert repo.master_of(personal) is None
        with db.get_conn() as conn:
            rows = conn.execute(
                "SELECT p.id, sp.sku FROM products p JOIN product_mapping pm ON pm.product_id=p.id "
                "JOIN store_products sp ON sp.id=pm.store_product_id WHERE p.id IN (?,?) ORDER BY p.id",
                (personal, imported),
            ).fetchall()
        assert {(r["id"], r["sku"]) for r in rows} == {(personal, "799999"), (imported, "700102")}
    finally:
        users.deactivate()


def test_simultaneous_imports_claim_a_personal_product_only_once(workspace):
    _, _, catalog = workspace
    users.open_workspace(PHONE)
    try:
        legacy = repo.upsert_product(Product(id=None, name="Творог", brand="Речной", weight_g=200, unit="pcs"))
    finally:
        users.deactivate()
    start = Barrier(4)

    def import_one(mid):
        users.activate(PHONE)
        try:
            start.wait(timeout=10)
            return spa_api._import_catalog_product(mid, catalog[mid])
        finally:
            users.deactivate()

    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(import_one, [101, 103, 101, 103]))
    assert ids[0] == ids[2] and ids[1] == ids[3]
    assert ids[0] != ids[1] and legacy in ids
    users.activate(PHONE)
    try:
        assert repo.master_of(ids[0])["master_id"] == 101
        assert repo.master_of(ids[1])["master_id"] == 103
        with db.get_conn() as conn:
            rows = conn.execute(
                "SELECT p.id, sp.sku FROM products p JOIN product_mapping pm ON pm.product_id=p.id "
                "JOIN store_products sp ON sp.id=pm.store_product_id WHERE p.id IN (?,?)",
                (ids[0], ids[1]),
            ).fetchall()
        assert {(r["id"], r["sku"]) for r in rows} == {(ids[0], "700101"), (ids[1], "700103")}
    finally:
        users.deactivate()
