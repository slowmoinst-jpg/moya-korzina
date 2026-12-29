"""Контрактные тесты единого React SPA и его JSON API поверх реального SQLite-бэкенда."""
from __future__ import annotations

import pytest
import base64
import json

from app import cartrun, config, repo, users
from app.web import create_app, spa


@pytest.fixture()
def spa_client(tmp_path, monkeypatch):
    """Изолированное Flask-приложение с временной папкой data/ и тестовым index.html SPA."""
    from app import cartrun
    from app.catalog import store

    # Оставляем выбор маршрута при синхронизации, но не запускаем сетевые потоки.
    monkeypatch.setattr(cartrun, "attach_link_bg", lambda *args, **kwargs: False)
    monkeypatch.setattr(cartrun, "start", lambda *args, **kwargs: [])
    monkeypatch.setattr(store, "enqueue_address", lambda *args, **kwargs: False)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(users, "USERS_DIR", str(data_dir / "users"))
    monkeypatch.setattr(users, "PIN_FILE", str(data_dir / "install.pin"))

    spa_dir = tmp_path / "dist" / "client"
    assets_dir = spa_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    (spa_dir / "index.html").write_text(
        "<!doctype html><html><body><div id='root'>korzina-spa</div></body></html>",
        encoding="utf-8",
    )
    (assets_dir / "app.js").write_text("console.log('korzina');", encoding="utf-8")
    monkeypatch.setattr(spa, "_spa_dir", lambda: str(spa_dir))

    app = create_app()
    app.config["TESTING"] = True
    return app.test_client(), app


def test_search_prioritizes_a_single_purchase_in_this_workspace(spa_client, tmp_path, monkeypatch):
    from app.catalog import refresh, store
    from app.catalog.model import ChainProduct
    from app.models import Product

    client, _ = spa_client
    monkeypatch.setattr(store, "path", lambda: str(tmp_path / "ranking.db"))
    store.init()
    store.upsert_products("magnit", [
        ChainProduct("801", "Кефир Утро", price=85, in_stock=True),
        ChainProduct("802", "Кефир Вечер", price=120, in_stock=True),
        ChainProduct("803", "Кефир Полдень", price=65, in_stock=False)])
    refresh.match_all()
    mid = next(r["item_id"] for r in store.products_of_chain("magnit") if r["sku"] == "802")
    phone = "79995550123"
    users.open_workspace(phone)
    try:
        pid = repo.upsert_product(Product(id=None, name="КЕФ. ВЧР"))
        repo.set_master(pid, mid, "catalog")
        repo.add_history_row("2026-01-01", None, pid, "КЕФ. ВЧР", 1, 120, 120, "sample")
    finally:
        users.deactivate()
    for who, first in [(phone, "Кефир Вечер"), ("79995550124", "Кефир Утро")]:
        auth = client.post("/api/auth/login", json={"phone": who}).get_json()
        rows = client.get("/api/search", query_string={"q":"кефир"},
                          headers={"Authorization":"Bearer " + auth["token"]}).get_json()["results"]
        assert rows[0]["product"]["name"] == first
        assert rows[0]["product"]["previouslyBought"] == (who == phone)
        assert rows[-1]["product"]["name"] == "Кефир Полдень"
        if who == phone:
            assert rows[0]["product"]["id"] == pid


def test_spa_routes_serve_unified_html_and_assets(spa_client):
    client, _ = spa_client
    for path in ("/", "/login", "/basket", "/cheaper", "/orders", "/prices", "/settings", "/phone/basket"):
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert "korzina-spa" in resp.get_data(as_text=True)
        assert "no-store" in (resp.headers.get("Cache-Control") or "")

    js_resp = client.get("/assets/app.js")
    assert js_resp.status_code == 200
    assert "immutable" in (js_resp.headers.get("Cache-Control") or "")

    assert client.get("/assets/missing.js").status_code == 404

    missing_api = client.get("/api/does-not-exist")
    assert missing_api.status_code == 404
    assert missing_api.is_json
    assert missing_api.get_json()["ok"] is False


def test_replace_only_from_plan_at_my_address_and_recheck_on_tap(spa_client, tmp_path, monkeypatch):
    from app import location
    from app.catalog import refresh, store
    from app.catalog.model import ChainProduct
    from app.models import Product
    from app.places import Point

    client, _ = spa_client
    monkeypatch.setattr(store, "path", lambda: str(tmp_path / "eggs.db"))
    store.init()
    def eggs(sku, name, price, stock=True, point="my", size=10):
        return ChainProduct(sku, f"Яйца {name} С1 {size}шт", price=price, in_stock=stock, point=point)
    store.upsert_products("magnit", [eggs("11","Белые",120), eggs("22","Рябушка",85),
                                      eggs("33","Отборные",10,point="elsewhere"),
                                      eggs("44","Семейные",20,stock=None), eggs("55","Утро",50,size=6)])
    store.upsert_products("magnit", [eggs("22","Рябушка",1,point="elsewhere")])
    store.upsert_products("lenta", [eggs("66","Фермерские",90)])
    store.upsert_products("dixy", [eggs("77","Ко-Коль-Чики",89.99)])
    store.upsert_products("magnit", [eggs("88","Давние",40)],seen_at="2020-01-01T00:00:00")
    refresh.match_all()
    phone, address = "79995550125", "Тестовый адрес"
    users.open_workspace(phone)
    try:
        repo.set_setting(location.KEY_ADDRESS, address)
        store.remember_points([Point(code,"my","",address) for code in ("magnit","lenta","dixy")])
        mid = next(r["item_id"] for r in store.products_of_chain("magnit") if r["sku"] == "11")
        bought = repo.upsert_product(Product(id=None, name="ЯЙЦ БЕЛ"))
        repo.set_master(bought,mid,"catalog")
        repo.add_history_row("2026-01-01",None,bought,"ЯЙЦ БЕЛ",1,120,120,"sample")
        original = repo.upsert_product(Product(id=None, name="Яйцо Синявино С1 10шт"))
    finally:
        users.deactivate()
    client.post("/api/auth/login", json={"phone": phone})
    params = {"store":["lenta","magnit"], "unit":"pcs", "q":"Яйца C1 10 шт", "exclude":original}
    rows = client.get("/api/replacements",query_string=params).get_json()["results"]
    assert [(r["product"]["previouslyBought"], min(v["price"] for v in r["prices"].values()))
            for r in rows] == [(True,120),(False,85),(False,90)]
    assert rows[0]["product"]["id"] == bought
    only = client.get("/api/replacements",query_string={**params,"store":"lenta"}).get_json()["results"]
    assert [list(r["prices"]) for r in only] == [["lenta"]]
    choice = {**params, "store":"magnit", "sku":"22", "product":rows[1]["product"]["id"]}
    accepted = client.post("/api/replacements",query_string=choice).get_json()["item"]
    pid = accepted["product"]["id"]
    assert pid > 0 and accepted["prices"]["magnit"]["price"] == 85
    assert client.post("/api/replacements",query_string=choice).get_json()["item"]["product"]["id"] == pid
    snapshot = client.get("/api/sync").get_json()["snapshot"]
    assert snapshot["prices"][str(pid)]["magnit"]["price"] == 85
    store.upsert_products("magnit", [eggs("22","Рябушка",85,stock=False)])
    assert client.post("/api/replacements",query_string={**choice,"product":pid}).status_code == 409
    assert len(client.get("/api/replacements",query_string=params).get_json()["results"]) == 2


def test_receipt_file_is_private_and_reimport_is_idempotent(spa_client):
    client, _ = spa_client
    path = "/api/receipts/file"
    receipt = {"dateTime": "2026-11-20T12:00:00", "retailPlace": "Магнит", "totalSum": 10000,
               "items": [{"name": "Яйца С1, 10 шт.", "quantity": 1, "price": 10000, "sum": 10000}]}
    data = {"receipts": [{"key": "sample-only", "store": "Магнит", "fiscalData": receipt}]}
    body = {"content": base64.b64encode(json.dumps(data).encode()).decode()}
    assert client.post(path, json=body).status_code == 401
    assert client.get("/api/fns/status").status_code == 401
    client.post("/api/auth/login", json={"phone": "79995550101"})
    assert client.post("/api/receipts/needed", json={"keys": ["sample-only"]}).get_json()["needed"] == ["sample-only"]
    first = client.post(path, json=body).get_json()
    assert first["receipts"] == first["rows"] == 1 and first["skipped"] == 0
    assert client.post("/api/receipts/needed", json={"keys": ["sample-only"]}).get_json()["needed"] == []
    again = client.post(path, json=body).get_json()
    assert again["receipts"] == 0 and again["skipped"] == 1
    assert client.post(path, json={"content": "!!!"}).status_code == 400
    assert client.get("/api/fns/status").get_json()["running"] is False
    client.post("/api/auth/logout")
    client.post("/api/auth/login", json={"phone": "79995550102"})
    assert client.post(path, json=body).get_json()["receipts"] == 1


def test_auth_login_bearer_sync_roundtrip(spa_client):
    client, app = spa_client

    # Без входа
    me0 = client.get("/api/auth/me")
    assert me0.status_code == 200
    assert me0.get_json()["authenticated"] is False

    # Вход по телефону
    login_resp = client.post("/api/auth/login", json={"phone": "+7 (999) 123-45-67"})
    assert login_resp.status_code == 200
    login_data = login_resp.get_json()
    assert login_data["ok"] is True
    assert login_data["auth"]["authenticated"] is True
    assert login_data["auth"]["phone"] == "79991234567"
    token = login_data["token"]
    assert isinstance(token, str) and len(token) > 20
    snap = login_data["snapshot"]
    assert len(snap["stores"]) >= 7

    # Доступ с другого клиента (без кук) только по Bearer-токену
    bearer_client = app.test_client()
    headers = {"Authorization": f"Bearer {token}"}
    me_bearer = bearer_client.get("/api/auth/me", headers=headers)
    assert me_bearer.status_code == 200
    assert me_bearer.get_json()["phone"] == "79991234567"

    # Сохраняем корзину, новый товар, адрес, карту, кэшбэк, подключение сети и бонусы
    pyat_store = next(s for s in snap["stores"] if s["code"] == "pyaterochka")
    sync_payload = {
        "products": [
            {"id": -501, "name": "Молоко Простоквашино 3.2% 930 мл", "brand": "Простоквашино", "weight_g": 930, "unit": "pcs", "active": True},
        ],
        "baskets": [{"id": 1, "name": "Основная", "created_at": "2026-11-20", "source": "manual"}],
        "basketItems": {"1": [{"product_id": -501, "qty": 2}]},
        "lastBasketId": 1,
        "repeated": [],
        "address": "Москва, Тверская улица, 7",
        "point": [55.758, 37.611],
        "connections": {
            "pyaterochka": {
                "connected": True,
                "account": "+7 999 123-45-67",
                "points": 150,
            }
        },
        "storePerks": {
            "pyaterochka": {"bonusBalanceRub": 150, "maxBonusRedeemPct": 50, "promoDiscountRub": 100}
        },
        "applyBonuses": True,
        "cards": [{"id": 1, "bank": "Т-Банк", "name": "Black", "base_cashback_pct": 1.5}],
        "offers": [{"id": 1, "card_id": 1, "store_id": pyat_store["id"], "percent": 5, "cap_rub": 500, "min_check_rub": 0, "activated": True}],
    }
    post_sync = bearer_client.post("/api/sync", json=sync_payload, headers=headers)
    assert post_sync.status_code == 200
    assert post_sync.get_json()["ok"] is True

    # Перечитываем снимок и проверяем, что всё легло в реальную SQLite-базу
    get_sync = bearer_client.get("/api/sync", headers=headers)
    assert get_sync.status_code == 200
    saved = get_sync.get_json()["snapshot"]
    assert saved["address"] == "Москва, Тверская улица, 7"
    assert saved["point"] is not None
    assert saved["point"] == [55.758, 37.611]
    assert saved["connections"]["pyaterochka"]["connected"] is True
    assert saved["storePerks"]["pyaterochka"]["bonusBalanceRub"] == 150
    assert saved["applyBonuses"] is True
    assert len(saved["cards"]) == 1
    assert saved["cards"][0]["bank"] == "Т-Банк"
    assert len(saved["offers"]) == 1
    assert saved["offers"][0]["percent"] == 5.0

    # Отрицательный временный ID импортировался как реальный положительный product_id в basket.db
    milk = next(p for p in saved["products"] if "Простоквашино" in p["name"])
    assert milk["id"] > 0
    items_b1 = saved["basketItems"][str(saved["baskets"][0]["id"])]
    assert any(it["product_id"] == milk["id"] and it["qty"] == 2 for it in items_b1)

    # Поиск по базе
    search_resp = bearer_client.get("/api/search?q=Простоквашино", headers=headers)
    assert search_resp.status_code == 200
    hits = search_resp.get_json()["results"]
    assert any("Простоквашино" in h["product"]["name"] for h in hits)

    # /api/device/connected также принимает Bearer-токен SPA
    dev_resp = bearer_client.post(
        "/api/device/connected",
        json={"store": "vkusvill", "connected": True, "points": 220},
        headers=headers,
    )
    assert dev_resp.status_code == 200
    assert dev_resp.get_json()["connected"] is True


def test_archived_receipt_product_cannot_come_back_from_an_old_phone_snapshot(spa_client):
    from app.importers.receipt_products import clean_legacy
    from app.models import Product

    client, _ = spa_client
    phone = "79990001125"
    users.open_workspace(phone)
    name = "Анализ крови лабораторный"
    try:
        pid = repo.upsert_product(Product(id=None, name=name))
        repo.add_history_row("2026-11-19", None, pid, name, 1, 100, 100, "old")
        bid = repo.create_basket("Корзина")
        with repo.get_conn() as conn:
            assert clean_legacy(conn, apply=True)["archived"] == 1
            conn.commit()
    finally:
        users.deactivate()

    login = client.post("/api/auth/login", json={"phone": phone}).get_json()
    snapshot = login["snapshot"]
    assert pid not in {product["id"] for product in snapshot["products"]}
    headers = {"Authorization": f"Bearer {login['token']}"}
    hits = client.get("/api/search", query_string={"q": "анализ крови"}, headers=headers).get_json()["results"]
    assert all(hit["product"]["id"] != pid for hit in hits)
    sync = client.post("/api/sync", headers=headers, json={
        "products": [{"id": pid, "name": name, "active": True}],
        "baskets": snapshot["baskets"],
        "basketItems": {str(bid): [{"product_id": pid, "qty": 1}]},
    })
    assert sync.status_code == 200
    assert sync.get_json()["snapshot"]["basketItems"][str(bid)] == []
    current = client.get("/api/sync", headers=headers).get_json()["snapshot"]
    assert current["basketItems"][str(bid)] == []
    assert current["history"][0]["product_id"] is None


def test_runs_and_receipt_paste(spa_client):
    client, _ = spa_client
    login = client.post("/api/auth/login", json={"phone": "79990001122"}).get_json()
    headers = {"Authorization": f"Bearer {login['token']}"}

    unknown = client.post("/api/receipts/paste", json={"text": "Хлеб; 1; 100"}, headers=headers)
    assert unknown.status_code == 400

    # Вставляем чек текстом
    paste = client.post(
        "/api/receipts/paste",
        json={"store_code": "vkusvill", "text": "Яблоки сезонные; 2; 129\nТворог 5%; 1; 145"},
        headers=headers,
    )
    assert paste.status_code == 200
    pdata = paste.get_json()
    assert pdata["ok"] is True
    assert pdata["imported"] == 2
    assert pdata["total"] == 403.0
    assert len(pdata["snapshot"]["receipts"]) == 1
    assert pdata["snapshot"]["receipts"][0]["total"] == 403.0

    duplicate = client.post(
        "/api/receipts/paste",
        json={"store_code": "vkusvill", "text": "Яблоки сезонные; 2; 129\nТворог 5%; 1; 145"},
        headers=headers,
    ).get_json()
    assert duplicate["imported"] == 0
    assert len(duplicate["snapshot"]["history"]) == 2

    service = client.post(
        "/api/receipts/paste",
        json={"store_code": "vkusvill", "text": "Доставка; 1; 90\nСборка; 1; 39"},
        headers=headers,
    )
    assert service.status_code == 200
    rows = service.get_json()["snapshot"]["history"]
    assert {row["raw_name"] for row in rows if row["is_service"]} == {"Доставка", "Сборка"}
    assert len(rows) == 4

    # Записываем живой отчёт сборки через app.cartrun и проверяем /api/runs
    users.open_workspace("79990001122")
    try:
        cartrun.accept(
            {
                "store": "vkusvill",
                "landed": ["Творог 5%"],
                "missing": [],
                "total": {"sum": 145, "source": "network", "delivery": 0},
            },
            by=cartrun.DEVICE,
        )
    finally:
        users.deactivate()

    runs_resp = client.get("/api/runs", headers=headers)
    assert runs_resp.status_code == 200
    runs_data = runs_resp.get_json()
    assert runs_data["ok"] is True
    assert "vkusvill" in runs_data["storeQuotes"]
    assert runs_data["storeQuotes"]["vkusvill"]["store_total"] == 145.0


def test_demo_is_read_only_but_allows_logout_and_relogin(spa_client):
    client, _ = spa_client

    demo = client.post("/api/auth/demo", json={})
    assert demo.status_code == 200
    ddata = demo.get_json()
    assert ddata["auth"]["isDemo"] is True

    # Запись в демо запрещена (403)
    blocked = client.post("/api/sync", json={"address": "Чужой адрес"})
    assert blocked.status_code == 403

    blocked_paste = client.post("/api/receipts/paste", json={"store_code": "vkusvill", "text": "Хлеб; 1; 50"})
    assert blocked_paste.status_code == 403

    # Но выйти из демо и войти под своим номером разрешено (200)
    out = client.post("/api/auth/logout", json={})
    assert out.status_code == 200
    assert out.get_json()["ok"] is True

    me_after = client.get("/api/auth/me")
    assert me_after.get_json()["authenticated"] is False

    # Также прямой вход со своего номера поверх активной демо-сессии должен сработать
    client.post("/api/auth/demo", json={})
    real_login = client.post("/api/auth/login", json={"phone": "79997778899"})
    assert real_login.status_code == 200
    assert real_login.get_json()["auth"]["isDemo"] is False
    assert real_login.get_json()["auth"]["phone"] == "79997778899"


def test_habits_use_only_goods_from_configured_receipt_chains(spa_client, monkeypatch):
    from app import baskets
    from app.models import Product

    client, _ = spa_client
    monkeypatch.setattr("app.chains.orderable", lambda: {"pyaterochka"})
    phone = "79990001124"
    users.open_workspace(phone)
    try:
        with repo.get_conn() as conn:
            conn.execute("INSERT INTO stores (code, name) VALUES ('ozon', 'Ozon'), ('cafe', 'Кафе')")
            conn.commit()
        milk_id = repo.upsert_product(Product(id=None, name="Молоко"))
        rows = [
            ("pyaterochka", "Молоко", milk_id, True),
            ("ozon", "Молоко", milk_id, False),
            ("ozon", "Сковорода", None, False),
            ("cafe", "Готовый обед", None, False),
            (None, "Поездка на метро", None, False),
            ("metro", "Сыр", None, False),
            ("pyaterochka", "Доставка", None, False),
            ("pyaterochka", "Сборка", None, False),
            ("pyaterochka", "Пакет ПЯТЕРОЧКА 65х40см", None, False),
            ("pyaterochka", "Пакет Мигом", None, False),
            ("pyaterochka", "Вок сковорода 28 см", None, False),
            ("pyaterochka", "Поводок-рулетка для собак 50 кг", None, False),
            ("pyaterochka", "Шлейка для собак", None, False),
            ("pyaterochka", "Пакеты для заморозки 20 шт", None, True),
            ("pyaterochka", "Корм для собак 1 кг", None, True),
        ]
        for i, (code, name, pid, _) in enumerate(rows):
            if pid is None:
                pid = repo.upsert_product(Product(id=None, name=name))
            store = repo.get_store(code) if code else None
            repo.add_history_row("2026-11-19", store.id if store else None, pid, name, 1, 100, 100,
                                 receipt_key=f"mixed-receipt-{i}")
        _, items = baskets.last_purchase_items(repo.get_store("pyaterochka").id)
        names = {item["name"] for item in items}
        assert names == {name for code, name, _, allowed in rows if code == "pyaterochka" and allowed}
    finally:
        users.deactivate()

    response = client.post("/api/auth/login", json={"phone": phone})
    assert response.status_code == 200
    history = response.get_json()["snapshot"]["history"]
    assert len(history) == len(rows)
    assert {r["receipt_key"]: r["recommendable"] for r in history} == {
        f"mixed-receipt-{i}": allowed for i, (_, _, _, allowed) in enumerate(rows)
    }

def test_store_choice_survives_old_client_and_stale_login_state(spa_client):
    client, _ = spa_client
    auth = client.post("/api/auth/login", json={"phone": "79991234567"}).get_json()
    headers = {"Authorization": f"Bearer {auth['token']}"}
    product = {"id": -123456789, "name": "Товар для проверки магазина", "unit": "pcs"}
    body = {
        "products": [product],
        "baskets": [{"id": 1, "name": "Корзина", "source": "manual"}],
        "basketItems": {"1": [{"product_id": product["id"], "qty": 2, "preferred_store": "dixy"}]},
        "lastBasketId": 1,
        "connections": {"dixy": {"connected": True, "mode": "session"}},
    }
    assert client.post("/api/sync", json=body, headers=headers).status_code == 200
    snap = client.get("/api/sync", headers=headers).get_json()["snapshot"]
    line = snap["basketItems"]["1"][0]
    assert line.pop("preferred_store") == "dixy"
    assert snap["connections"]["dixy"]["connected"]
    body.update(products=[], basketItems={"1": [line]}, connections={"dixy": {"connected": False}})
    assert client.post("/api/sync", json=body, headers=headers).status_code == 200
    fresh = client.get("/api/sync", headers=headers).get_json()["snapshot"]
    assert fresh["basketItems"]["1"][0]["preferred_store"] == "dixy"
    assert fresh["connections"]["dixy"]["connected"]
    body["connections"]["dixy"]["disconnectSeen"] = fresh["connections"]["dixy"]["connectedAt"]
    assert client.post("/api/sync", json=body, headers=headers).status_code == 200
    assert not client.get("/api/sync", headers=headers).get_json()["snapshot"]["connections"]["dixy"]["connected"]


def test_search_ranks_staples_above_derivatives_and_filters_connected_stores(spa_client, tmp_path, monkeypatch):
    from app.catalog import refresh, store
    from app.catalog.model import ChainProduct
    from app import store_accounts

    client, _ = spa_client
    monkeypatch.setattr(store, "path", lambda: str(tmp_path / "relevance.db"))
    store.init()
    store.upsert_products("magnit", [
        ChainProduct("101", "Молоко ультрапастеризованное 3,2% 1л", price=95, in_stock=True),
        ChainProduct("102", "Молоко сгущенное цельное 7г", price=7, in_stock=True),
        ChainProduct("103", "Хлопья овсяные Клубника с молоком 40г", price=25, in_stock=True),
        ChainProduct("104", "Напиток кофейный Сгущенное молоко 3в1", price=21, in_stock=True),
        ChainProduct("201", "Куриное яйцо С2 10шт", price=80, in_stock=True),
        ChainProduct("202", "Яйца декоративные, 6 шт.", price=35, in_stock=True),
        ChainProduct("203", "Шоколадное яйцо с сюрпризом 20г", price=40, in_stock=True),
    ])
    store.upsert_products("lenta", [
        ChainProduct("301", "Молоко ЛЕНТА 2,5% 930мл", price=69, in_stock=True),
    ])
    refresh.match_all()

    phone = "79995550199"
    auth = client.post("/api/auth/login", json={"phone": phone}).get_json()
    headers = {"Authorization": "Bearer " + auth["token"]}
    users.open_workspace(phone)
    try:
        store_accounts.mark_connected("magnit", device=True)
    finally:
        users.deactivate()

    milk = client.get("/api/search", query_string={"q": "Молоко"}, headers=headers).get_json()["results"]
    milk_names = [r["product"]["name"] for r in milk]
    assert milk_names[0] == "Молоко ультрапастеризованное 3,2% 1л"
    assert "Молоко ЛЕНТА 2,5% 930мл" not in milk_names

    eggs = client.get("/api/search", query_string={"q": "Яйца"}, headers=headers).get_json()["results"]
    egg_names = [r["product"]["name"] for r in eggs]
    assert egg_names[0] == "Куриное яйцо С2 10шт"


def test_repeat_other_store_receipt_builds_grocery_basket(spa_client):
    from app.importers.bundle import import_bundle

    client, _ = spa_client
    phone = "79995550198"
    auth = client.post("/api/auth/login", json={"phone": phone}).get_json()
    headers = {"Authorization": "Bearer " + auth["token"]}
    bundle = json.dumps({
        "source": "lkdr",
        "receipts": [{
            "key": "fiscal:1:2:3",
            "date": "2026-12-06",
            "store": 'ООО "О`КЕЙ"',
            "total": 300.0,
            "fiscalData": {
                "dateTime": "06.12.2026 12:00",
                "retailPlace": 'ООО "О`КЕЙ"',
                "totalSum": 30000,
                "items": [
                    {"name": "Пакет ЛЕНТА 12кг", "quantity": 1, "price": 1300, "sum": 1300},
                    {"name": "Йогурт TEOS Греческий 250г", "quantity": 1, "price": 9500, "sum": 9500},
                    {"name": "Йогурт TEOS Греческий 250г", "quantity": 1, "price": 9500, "sum": 9500},
                    {"name": "Сыр Бри 100г", "quantity": 1, "price": 18000, "sum": 18000},
                ],
            },
        }],
    })
    users.open_workspace(phone)
    try:
        import_bundle(bundle)
    finally:
        users.deactivate()

    resp = client.post("/api/receipts/other/repeat", json={"key": "fiscal:1:2:3"}, headers=headers)
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ok"] is True
    assert data["count"] == 2
    bid = str(data["basketId"])
    snap = data["snapshot"]
    by_id = {p["id"]: p["name"] for p in snap["products"]}
    items = {by_id[it["product_id"]]: it["qty"] for it in snap["basketItems"][bid]}
    assert items == {"Йогурт TEOS Греческий 250г": 2.0, "Сыр Бри 100г": 1.0}


def test_serialize_quotes_propagates_service_min_free_points_and_expires_stale_going(spa_client):
    """StoreCartSnapshot: service_fee, min_order, free_delivery_from, delivery=0, points и истечение зависшей сборки."""
    import time as _time
    from app import cartrun, phonecart, repo, users
    from app.web import spa_api

    client, _ = spa_client
    phone = "79995550191"
    client.post("/api/auth/login", json={"phone": phone})
    users.open_workspace(phone)
    try:
        # 1. Принять отчёт телефона с бесплатной доставкой (0), сборкой (39), минималкой (900), баллами (250)
        bid = repo.create_basket("Проверка снимка")
        stamp = "abcdef123456"
        phonecart.accept_report({
            "store": "magnit",
            "basket": bid,
            "stamp": stamp,
            "background": True,
            "items": [{"name": "Молоко", "sku": "100", "ok": True, "put": 1, "price": 100.0}],
            "page_totals": [
                {"kind": "total", "label": "Итого", "amount": 139.0},
                {"kind": "goods", "label": "Товары", "amount": 100.0},
                {"kind": "delivery", "label": "Доставка", "amount": 0.0},
                {"kind": "service", "label": "Сборка", "amount": 39.0},
                {"kind": "min", "label": "Минимальный заказ", "amount": 900.0},
                {"kind": "points", "label": "Баллы", "amount": 250.0},
            ],
            "api_totals": {
                "/webgate/v1/checkout/preview": {
                    "amount": 139.0, "goods": 100.0, "delivery": 0.0,
                    "service": 39.0, "min_order": 900.0, "free_delivery_from": 2200.0, "points": 250.0,
                }
            },
        })
        # 2. Зависшая строка GOING старше PHONE_STALE -> должна стать error/lost
        stale = cartrun.Row(
            code="dixy", name="Дикси", road=cartrun.PHONE, state=cartrun.GOING,
            by=cartrun.DEVICE, basket_id=bid, stamp=stamp,
            beat=_time.time() - cartrun.PHONE_STALE - 30,
        )
        stored = cartrun._all()
        stored["dixy"] = stale.as_dict()
        import json as _json
        repo.set_setting(cartrun.KEY, _json.dumps(stored, ensure_ascii=False))

        quotes = spa_api._serialize_quotes(repo.list_stores(), "Москва")
        mq = quotes["magnit"]
        assert mq["status"] == "ready"
        assert mq["delivery_fee"] == 0.0
        assert mq["service_fee"] == 39.0
        assert mq["min_order"] == 900.0
        assert mq["free_delivery_from"] == 2200.0
        assert mq["bonus_balance"] == 250.0
        assert mq["store_total"] == 139.0
        assert mq["source"] == "network"

        dq = quotes["dixy"]
        assert dq["status"] == "error"
        assert dq["reason"] == "lost"
    finally:
        users.deactivate()


def test_cartrun_accept_preserves_existing_mcp_link_for_same_stamp(spa_client):
    """MCP cart_link (например, Ленты) не затирается отчётом телефона по той же корзине."""
    from app import cartrun, repo, users

    client, _ = spa_client
    phone = "79995550192"
    client.post("/api/auth/login", json={"phone": phone})
    users.open_workspace(phone)
    try:
        bid = repo.create_basket("Лента MCP")
        stamp = "112233aabbcc"
        cartrun.save(cartrun.Row(
            code="lenta", name="Лента", road=cartrun.PHONE, state=cartrun.DONE,
            by=cartrun.SERVER, basket_id=bid, stamp=stamp,
            link="https://lenta.com/cart?share=abc",
        ))
        updated = cartrun.accept({
            "store": "lenta",
            "basket": bid,
            "stamp": stamp,
            "landed": ["Молоко"],
            "total": {"sum": 150.0, "source": "network", "delivery": 0.0},
        }, by=cartrun.DEVICE)
        assert updated.link == "https://lenta.com/cart?share=abc"
        assert updated.total is not None and updated.total.sum == 150.0
    finally:
        users.deactivate()


def test_login_sets_persistent_cookie_and_bearer_restores_session_for_device_api(spa_client):
    """После перезапуска Android WebView кука сессии не пропадает (permanent), а если пропала —
    восстанавливается по Bearer-токену при первом SPA-запросе, чтобы /api/device/* не давал 401."""
    client, app = spa_client
    phone = "79995550193"

    # 1. Вход ставит постоянную куку сессии (Expires / Max-Age) и выдаёт Bearer-токен
    r = client.post("/api/auth/login", json={"phone": phone})
    assert r.status_code == 200
    token = r.get_json()["token"]
    assert token
    set_cookie = "\n".join(r.headers.getlist("Set-Cookie"))
    assert "Expires=" in set_cookie or "Max-Age=" in set_cookie

    # 2. Имитируем чистый клиент после перезапуска WebView (куки стёрты, остался только Bearer)
    fresh = app.test_client()
    # Без куки и без Bearer /api/device/cartplans отказывает 401
    denied = fresh.post("/api/device/cartplans", json={"stores": ["pyaterochka", "magnit"]})
    assert denied.status_code == 401

    # Запрос SPA /api/auth/me с Bearer-токеном возвращает токен и восстанавливает постоянную куку сессии
    me = fresh.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    me_data = me.get_json()
    assert me_data["authenticated"] is True
    assert me_data["phone"] == phone
    assert me_data["token"]
    restored_cookie = "\n".join(me.headers.getlist("Set-Cookie"))
    assert "Expires=" in restored_cookie or "Max-Age=" in restored_cookie

    # Теперь нативный запрос Android (/api/device/cartplans) с одной только кукой (как в APK 1.90) проходит!
    ok_cookie = fresh.post("/api/device/cartplans", json={"stores": ["pyaterochka", "magnit"]})
    assert ok_cookie.status_code == 200

    # 3. И нативный запрос с Authorization: Bearer вообще без куки (как в APK 1.91+) тоже проходит!
    bare = app.test_client()
    ok_bearer = bare.post(
        "/api/device/cartplans",
        json={"stores": ["pyaterochka", "magnit"]},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert ok_bearer.status_code == 200


def test_spa_thumbnail_skips_workspace_open_and_vary_cookie(spa_client, monkeypatch):
    """Публичная миниатюра /api/catalog/images/<digest>.webp не открывает SQLite пользователя и не шлёт Vary: Cookie."""
    from app import users
    from app.catalog import photos

    client, _ = spa_client
    client.post("/api/auth/login", json={"phone": "79995550194"})

    digest = "a" * 64
    p = photos.path_for(digest)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"RIFF\x00\x00\x00\x00WEBP")

    opened = []
    monkeypatch.setattr(users, "open_workspace", lambda phone: opened.append(phone))

    resp = client.get(f"/api/catalog/images/{digest}.webp")
    assert resp.status_code == 200
    assert opened == []
    assert "Cookie" not in (resp.headers.get("Vary") or "")
