"""Восстановление SPA через подменённый HTTPS, без магазина и сервера."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
from urllib.parse import urlparse

import pytest

pw = pytest.importorskip("playwright.sync_api")
ROOT = Path(__file__).resolve().parents[1]
PHONE = "79990000123"
ORIGIN = "https://fixture.invalid"


@pytest.fixture(scope="module")
def app_script():
    node = shutil.which("node")
    esbuild = ROOT / "node_modules" / "esbuild" / "bin" / "esbuild"
    if not node or not esbuild.exists():
        pytest.skip("Нужны Node.js и зависимости проекта")
    entry = """
import React from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './client/App';
createRoot(document.getElementById('root')).render(<App />);
"""
    result = subprocess.run(
        [node, str(esbuild), "--bundle", "--format=iife", "--platform=browser",
         "--loader=tsx", "--loader:.csv=text", "--sourcefile=offline_fixture.tsx"],
        cwd=ROOT, input=entry, text=True, encoding="utf-8", capture_output=True,
        timeout=30, check=True,
    )
    return result.stdout


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as engine:
        try:
            instance = engine.chromium.launch(channel="chrome", headless=True, args=[
                "--disable-background-networking", "--disable-component-update",
                "--host-resolver-rules=MAP * ~NOTFOUND",
            ])
        except pw.Error as exc:
            pytest.skip(f"Chrome недоступен: {exc}")
        yield instance
        instance.close()


def workspace(*, items=True):
    return {
        "phone": PHONE, "phoneLabel": "+7 999 000-01-23", "isDemo": False,
        "address": None, "point": None,
        "stores": [{"id": 1, "code": "pyaterochka", "name": "Пятёрочка",
                    "min_order": 0, "delivery_fee": 0, "free_delivery_from": 0}],
        "products": [{"id": 1, "name": "Тестовый товар", "unit": "pcs", "active": True}],
        "nextProductId": 2, "prices": {}, "cards": [], "offers": [],
        "baskets": [{"id": 1, "name": "Тестовая корзина", "created_at": "2026-01-01", "source": "manual"}],
        "nextBasketId": 2,
        "basketItems": {"1": [{"basket_id": 1, "product_id": 1, "qty": 1}] if items else []},
        "history": [], "receipts": [], "connections": {"pyaterochka": {"connected": False, "again": False}},
        "storeQuotes": {}, "storePerks": {}, "lastBasketId": 1, "basketStamp": "stamp",
        "repeated": None, "fnsConnected": False, "fnsPhone": None, "fnsSyncedAt": None,
        "syncedAt": "2026-01-01T00:00:00Z",
    }


@pytest.fixture
def app(browser, app_script):
    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    data = workspace()
    auth = {"authenticated": True, "phone": PHONE, "phoneLabel": data["phoneLabel"],
            "isDemo": False, "pinRequired": False}
    context.add_init_script(f"const {{auth, data}} = {json.dumps({'auth': auth, 'data': data})};" + """
      if (!localStorage.getItem('korzina.spa.auth.v1'))
        localStorage.setItem('korzina.spa.auth.v1', JSON.stringify(auth));
      if (!localStorage.getItem('korzina.spa.ws.v1.' + auth.phone))
        localStorage.setItem('korzina.spa.ws.v1.' + auth.phone, JSON.stringify(data));
      window.__actions = [];
      window.Korzina = {
        info: () => JSON.stringify({version:'test'}), setAuthToken: () => {},
        busy: () => JSON.stringify({going:[], soon:[]}),
        collect: () => { window.__actions.push('collect'); return JSON.stringify({starting:[]}); },
        ordered: () => { window.__actions.push('ordered'); return true; },
        receiptStatus: () => '{}', cartReviews: () => '[]',
      };
    """)
    state = {"up": True, "posts": [], "workspace": data, "auth": auth, "reads": []}

    def handle(route):
        request = route.request
        url = urlparse(request.url)
        if url.scheme != "https" or url.netloc != "fixture.invalid":
            return route.abort()
        if not url.path.startswith("/api/"):
            return route.fulfill(content_type="text/html", body='<div id="root"></div>')
        if request.method == "POST":
            state["posts"].append({"path": url.path, "body": request.post_data_json})
        else:
            state["reads"].append(url.path)
        if not state["up"]:
            return route.abort("failed")
        if url.path == "/api/auth/me":
            return route.fulfill(json={"ok": True, **state["auth"]})
        if url.path == "/api/auth/login" and state.get("login_enabled"):
            body = request.post_data_json
            if state["auth"]["pinRequired"] and body.get("pin") != "2468":
                return route.fulfill(status=401, json={"error": "Неверный PIN"})
            state["auth"] = {**state["auth"], "authenticated": True, "phone": PHONE,
                             "phoneLabel": "+7 999 000-01-23"}
            return route.fulfill(json={"ok": True, "auth": state["auth"],
                                       "snapshot": state["workspace"], "token": "test-token"})
        if url.path == "/api/sync" and request.method == "GET":
            return route.fulfill(json={"ok": True, "snapshot": state["workspace"]})
        if url.path == "/api/sync" and request.method == "POST":
            if status := state.pop("sync_gateway", None):
                # The server may already have processed the basket and launched
                # a shop job before its reverse proxy lost the response.
                return route.fulfill(status=status, body="Gateway error")
            body = request.post_data_json
            items = body.get("basketItems", {})
            stamp = "new-stamp" if any(items.values()) else ""
            for key, value in body.items():
                if key != "workspacePhone":
                    state["workspace"][key] = value
            state["workspace"]["basketStamp"] = stamp or None
            return route.fulfill(json={"ok": True, "syncedAt": "2026-01-01T00:00:00Z",
                                       "basketStamp": stamp,
                                       "serverStarted": []})
        if url.path == "/api/runs":
            return route.fulfill(json={"storeQuotes": {}, "connections": state["workspace"]["connections"],
                                       "prices": state.get("runs_prices", {}), "storePerks": {},
                                       "basketStamp": state["workspace"]["basketStamp"],
                                       "syncedAt": "2026-01-01T00:00:00Z"})
        return route.abort()

    context.route("**/*", handle)
    page = context.new_page()
    page.set_default_timeout(6000)
    page.goto(ORIGIN + "/phone/basket", wait_until="domcontentloaded")
    page.add_script_tag(content=app_script)
    page.get_by_text("Тестовый товар", exact=False).first.wait_for()
    page.wait_for_timeout(700)
    state["initial_actions"] = page.evaluate("window.__actions")
    page.evaluate("window.__actions = []")
    state["posts"].clear()
    yield page, state
    context.close()


def test_healthy_start_and_edit_keep_automatic_collection(app):
    page, state = app
    assert "collect" in state["initial_actions"]
    page.get_by_role("button", name="Настройки", exact=True).last.click()
    page.get_by_label("Адрес доставки").fill("Тестовый адрес")
    page.get_by_role("button", name="Сохранить", exact=True).click()
    assert page.get_by_text("Адрес сохранён", exact=True).count() == 1
    page.wait_for_function("() => window.__actions.includes('collect')")
    assert any(request["path"] == "/api/sync" for request in state["posts"])

    page.get_by_label("Очистить адрес", exact=True).click()
    page.get_by_role("button", name="Сохранить", exact=True).click()
    page.get_by_text("Адрес очищен", exact=True).wait_for()
    assert not page.get_by_text("Адрес сохранён", exact=True).count()


@pytest.mark.parametrize("status", [502, 503, 504])
def test_gateway_must_not_automatically_repost_a_cart(app, status):
    page, state = app
    state["sync_gateway"] = status
    page.get_by_role("button", name="Настройки", exact=True).last.click()
    page.get_by_label("Адрес доставки").fill("Тестовый адрес")
    page.get_by_role("button", name="Сохранить", exact=True).click()
    page.wait_for_timeout(1750)
    assert [r["path"] for r in state["posts"]] == ["/api/sync"]
    assert page.evaluate("window.__actions") == []
    page.get_by_role("button", name="Повторить", exact=True).click()
    page.wait_for_function("() => window.__actions.includes('collect')")
    assert [r["path"] for r in state["posts"]] == ["/api/sync", "/api/sync"]


@pytest.mark.parametrize("dirty", [False, True])
def test_expired_session_with_pin_never_starts_from_cached_profile(app, app_script, dirty):
    page, state = app
    if dirty:
        page.evaluate("phone => localStorage.setItem('korzina.spa.dirty.v1.' + phone, '1')", PHONE)
    state["auth"] = {**state["auth"], "authenticated": False, "phone": None, "pinRequired": True}
    page.reload()
    page.add_script_tag(content=app_script)
    page.wait_for_timeout(900)
    assert page.evaluate("window.__actions") == []
    assert state["posts"] == []
    assert page.get_by_label("Номер телефона").is_visible()
    if dirty:
        assert page.evaluate("phone => localStorage.getItem('korzina.spa.dirty.v1.' + phone)", PHONE) == "1"
        assert page.evaluate("phone => !!localStorage.getItem('korzina.spa.ws.v1.' + phone)", PHONE)


def test_failed_silent_reauthentication_never_starts_collection(app, app_script):
    page, state = app
    state["auth"] = {**state["auth"], "authenticated": False, "phone": None, "pinRequired": False}
    page.reload()
    page.add_script_tag(content=app_script)
    page.get_by_text("Не удалось связаться с сервером", exact=False).wait_for()
    page.wait_for_timeout(800)
    assert page.evaluate("window.__actions") == []
    assert [r["path"] for r in state["posts"]] == ["/api/auth/login"]


@pytest.mark.parametrize("offline", [False, True])
def test_another_device_changed_clean_basket_never_collects_old_items(app, offline):
    page, state = app
    state["up"] = not offline
    state["workspace"] = {**workspace(items=False), "basketStamp": None}
    page.evaluate("window.kzRunsChanged()")
    if offline:
        page.get_by_text("Не удалось связаться с сервером", exact=False).wait_for()
        state["up"] = True
    page.get_by_text("Корзина пока пустая", exact=True).wait_for()
    page.wait_for_timeout(600)
    assert page.evaluate("window.__actions") == []
    assert state["posts"] == []


def test_another_device_new_stamp_loads_snapshot_without_mixing_old_prices(app):
    page, state = app
    fresh = workspace()
    fresh["products"] = [{"id": 2, "name": "Новый товар", "unit": "pcs", "active": True}]
    fresh["basketItems"] = {"1": [{"basket_id": 1, "product_id": 2, "qty": 1}]}
    fresh["basketStamp"] = "other-stamp"
    fresh["prices"] = {}
    state["workspace"] = fresh
    state["runs_prices"] = {"1": {"pyaterochka": {"price": 999, "in_stock": True}}}
    page.evaluate("window.kzRunsChanged()")
    page.get_by_text("Новый товар", exact=False).first.wait_for()
    page.wait_for_timeout(500)
    snapshot = page.evaluate("phone => JSON.parse(localStorage.getItem('korzina.spa.ws.v1.' + phone))", PHONE)
    assert snapshot["basketItems"]["1"][0]["product_id"] == 2
    assert snapshot["basketStamp"] == "other-stamp"
    assert snapshot["prices"] == {}
    assert page.get_by_text("Тестовый товар", exact=False).count() == 0
    assert page.evaluate("window.__actions") == []
    assert state["posts"] == []


@pytest.mark.parametrize("android", [False, True])
def test_refresh_does_not_send_pending_edits(app, android):
    page, state = app
    state["up"] = False
    page.get_by_role("button", name="Настройки", exact=True).last.click()
    page.get_by_label("Адрес доставки").fill("Тестовый адрес")
    page.get_by_role("button", name="Сохранить", exact=True).click()
    page.get_by_text("Изменения сохранены на телефоне", exact=False).wait_for()
    assert page.get_by_text("проверяем наличие", exact=False).count() == 0
    page.get_by_role("button", name="Корзина", exact=True).first.click()
    if not android:
        page.evaluate("delete window.Korzina")
    state["posts"].clear()
    state["up"] = True
    page.get_by_role("button", name="Обновить цены", exact=True).first.click()
    page.wait_for_timeout(700)
    assert state["posts"] == []
    assert page.evaluate("phone => localStorage.getItem('korzina.spa.dirty.v1.' + phone)", PHONE) == "1"
    assert page.get_by_text("Изменения сохранены на телефоне. Повторите отправку, чтобы обновить корзины.", exact=True).is_visible()


def test_changed_snapshot_arriving_after_edit_does_not_replace_local_work(app):
    page, state = app
    fresh = workspace()
    fresh["products"] = [{"id": 2, "name": "Новый товар", "unit": "pcs", "active": True}]
    fresh["basketItems"] = {"1": [{"basket_id": 1, "product_id": 2, "qty": 1}]}
    fresh["basketStamp"] = "other-stamp"
    state["workspace"] = fresh
    page.evaluate("""snapshot => {
      const original = window.fetch;
      window.fetch = (...args) => {
        if (String(args[0]).includes('/api/sync') && (!args[1]?.method || args[1].method === 'GET')) {
          return new Promise(resolve => {
            window.__finishSnapshot = () => resolve(new Response(JSON.stringify({ok:true, snapshot}),
              {status:200, headers:{'content-type':'application/json'}}));
          });
        }
        return original(...args);
      };
    }""", fresh)
    page.evaluate("window.kzRunsChanged()")
    page.wait_for_function("() => typeof window.__finishSnapshot === 'function'")
    page.get_by_role("button", name="Ещё действия").click()
    page.get_by_role("menuitem", name="Очистить корзину", exact=True).click()
    page.get_by_role("menuitem", name="Точно очистить корзину?").click()
    page.get_by_text("Изменения сохранены на телефоне", exact=False).wait_for()
    page.evaluate("window.__finishSnapshot()")
    page.wait_for_timeout(500)
    assert page.get_by_text("Корзина пока пустая").is_visible()
    assert page.get_by_text("Новый товар", exact=False).count() == 0
    assert page.evaluate("phone => localStorage.getItem('korzina.spa.dirty.v1.' + phone)", PHONE) == "1"
    assert state["posts"] == []


def test_changed_snapshot_for_another_phone_is_never_applied(app):
    page, state = app
    other = workspace()
    other["phone"] = "79990000456"
    other["basketStamp"] = "other-stamp"
    other["products"][0]["name"] = "Чужой тестовый товар"
    state["workspace"] = other
    page.evaluate("window.kzRunsChanged()")
    page.get_by_text("Не удалось связаться с сервером", exact=False).wait_for()
    assert page.get_by_text("Тестовый товар", exact=True).is_visible()
    assert page.get_by_text("Чужой тестовый товар", exact=False).count() == 0
    assert page.evaluate("window.__actions") == []
    assert state["posts"] == []


def test_recovery_with_expired_session_does_not_silently_post(app):
    page, state = app
    state["up"] = False
    page.evaluate("window.kzRunsChanged()")
    page.get_by_text("Не удалось связаться с сервером", exact=False).wait_for()
    state["auth"] = {**state["auth"], "authenticated": False, "phone": None}
    state["posts"].clear()
    state["up"] = True
    page.wait_for_timeout(2200)
    assert state["posts"] == []
    assert page.evaluate("window.__actions") == []


@pytest.mark.parametrize("dirty", [False, True])
@pytest.mark.parametrize("pin_required", [False, True])
def test_expired_recovery_offers_login_and_preserves_pending_edits(app, dirty, pin_required):
    page, state = app
    state["up"] = False
    if dirty:
        page.get_by_role("button", name="Настройки", exact=True).last.click()
        page.get_by_label("Адрес доставки").fill("Адрес без сети")
        page.get_by_role("button", name="Сохранить", exact=True).click()
        page.get_by_text("Изменения сохранены на телефоне", exact=False).wait_for()
    else:
        page.evaluate("window.kzRunsChanged()")
        page.get_by_text("Не удалось связаться с сервером", exact=False).wait_for()
    state["auth"] = {**state["auth"], "authenticated": False, "phone": None,
                     "pinRequired": pin_required}
    state["login_enabled"] = True
    state["posts"].clear()
    state["up"] = True

    page.get_by_text("Сеанс завершён. Войдите снова", exact=False).wait_for(timeout=15000)
    assert not state["posts"]
    assert page.evaluate("window.__actions") == []
    page.locator(".spa-recovery-notice").get_by_role("button", name="Войти снова в Мою корзину", exact=True).click()
    page.get_by_label("Номер телефона").fill(PHONE)
    if pin_required:
        page.get_by_label("PIN-код").fill("2468")
    else:
        assert page.get_by_label("PIN-код").count() == 0
    page.get_by_role("button", name="Войти", exact=True).click()
    page.get_by_text("Тестовый товар", exact=False).first.wait_for()
    page.wait_for_timeout(800)
    assert [request["path"] for request in state["posts"]] == ["/api/auth/login"]
    assert page.evaluate("window.__actions") == []
    if dirty:
        snapshot = page.evaluate("phone => JSON.parse(localStorage.getItem('korzina.spa.ws.v1.' + phone))", PHONE)
        assert snapshot["address"] == "Адрес без сети"
        assert page.evaluate("phone => localStorage.getItem('korzina.spa.dirty.v1.' + phone)", PHONE) == "1"
        page.get_by_role("button", name="Повторить", exact=True).click()
        page.wait_for_function("phone => !localStorage.getItem('korzina.spa.dirty.v1.' + phone)", arg=PHONE)
        assert state["posts"][-1]["path"] == "/api/sync"
        assert state["posts"][-1]["body"]["address"] == "Адрес без сети"


@pytest.mark.parametrize("query", [
    "list=pyaterochka", "choose=1", "saved=connected&store=pyaterochka", "shopReturn=1", "afterUpdate=1",
])
def test_view_after_store_or_apk_update_never_restarts_collection_until_edit(app, app_script, query):
    page, state = app
    page.goto(ORIGIN + "/phone/basket?" + query)
    page.add_script_tag(content=app_script)
    page.get_by_text("Тестовый товар", exact=False).first.wait_for()
    page.wait_for_timeout(750)
    assert page.evaluate("window.__actions") == []
    assert state["posts"] == []
    # A subsequent intentional change must still start collection.
    page.get_by_role("button", name="Настройки", exact=True).last.click()
    page.get_by_label("Адрес доставки").fill("Другой тестовый адрес")
    page.get_by_role("button", name="Сохранить", exact=True).click()
    page.wait_for_function("() => window.__actions.includes('collect')")


def test_empty_unsaved_basket_waits_for_explicit_retry_after_https_recovers(app):
    page, state = app
    state["up"] = False
    page.get_by_role("button", name="Ещё действия").click()
    page.get_by_role("menuitem", name="Очистить корзину", exact=True).click()
    page.get_by_role("menuitem", name="Точно очистить корзину?").click()
    page.get_by_text("Корзина пока пустая").wait_for()
    page.get_by_text("Изменения сохранены на телефоне", exact=False).wait_for()
    retry = page.get_by_role("button", name="Повторить", exact=True)
    assert retry.is_visible()
    page.wait_for_timeout(1000)
    state["posts"].clear()
    state["up"] = True
    page.wait_for_timeout(3500)
    assert not state["posts"]
    assert page.evaluate("window.__actions") == []
    assert page.evaluate("phone => localStorage.getItem('korzina.spa.dirty.v1.' + phone)", PHONE) == "1"
    retry.click()
    page.wait_for_function("phone => !localStorage.getItem('korzina.spa.dirty.v1.' + phone)", arg=PHONE)
    assert len(state["posts"]) == 1
    assert state["posts"][0]["body"]["basketItems"]["1"] == []
    assert page.get_by_text("Изменения сохранены на телефоне", exact=False).count() == 0


def test_store_status_recovers_after_return_without_ordering(app, app_script):
    page, state = app
    state["up"] = False
    state["workspace"]["connections"]["pyaterochka"]["connected"] = True
    page.goto(ORIGIN + "/phone/settings?saved=connected&store=pyaterochka", wait_until="domcontentloaded")
    page.add_script_tag(content=app_script)
    page.get_by_text("Войти в приложении", exact=False).first.wait_for()
    page.get_by_text("Не удалось связаться с сервером", exact=False).wait_for()
    page.wait_for_timeout(5600)
    assert page.evaluate("window.__actions") == []
    page.evaluate("window.__actions = []")
    state["posts"].clear()
    state["up"] = True
    page.get_by_text("Состав корзины не подтверждён", exact=False).first.wait_for(timeout=15000)
    assert page.get_by_text("Не удалось связаться с сервером", exact=False).count() == 0
    assert state["posts"] == []
    assert page.evaluate("window.__actions") == []


def test_reopening_other_empty_profile_keeps_unsent_edits_with_original_profile(app, app_script):
    page, state = app
    state["up"] = False
    page.get_by_role("button", name="Ещё действия").click()
    page.get_by_role("menuitem", name="Очистить корзину", exact=True).click()
    page.get_by_role("menuitem", name="Точно очистить корзину?").click()
    page.get_by_text("Изменения сохранены на телефоне", exact=False).wait_for()

    other_phone = "79990000456"
    other = workspace(items=False)
    other.update(phone=other_phone, phoneLabel="Другой профиль", baskets=[], basketItems={},
                 nextBasketId=1, lastBasketId=None, basketStamp=None)
    state["workspace"] = other
    state["auth"] = {**state["auth"], "phone": other_phone, "phoneLabel": "Другой профиль"}
    state["up"] = True
    state["posts"].clear()
    page.goto(ORIGIN + "/phone/basket", wait_until="domcontentloaded")
    page.add_script_tag(content=app_script)
    page.wait_for_function("phone => JSON.parse(localStorage.getItem('korzina.spa.auth.v1')).phone === phone", arg=other_phone)
    page.wait_for_function("phone => !!localStorage.getItem('korzina.spa.ws.v1.' + phone)", arg=other_phone)
    page.get_by_text("Корзина пока пустая").wait_for()
    assert page.get_by_text("Изменения сохранены на телефоне", exact=False).count() == 0
    assert page.evaluate("phone => localStorage.getItem('korzina.spa.dirty.v1.' + phone)", PHONE) == "1"
    assert state["posts"] == []


def test_stale_recovery_response_does_not_replace_a_new_edit(app):
    page, state = app
    state["up"] = False
    page.evaluate("window.kzRunsChanged()")
    page.get_by_text("Не удалось связаться с сервером", exact=False).wait_for()
    page.evaluate("""() => {
      const original = window.fetch;
      window.fetch = (...args) => {
        if (String(args[0]).includes('/api/runs') && !window.__held) {
          window.__held = true;
          return new Promise(resolve => {
            window.__release = () => resolve(new Response(JSON.stringify({
              storeQuotes: {}, connections: {pyaterochka:{connected:true}}, prices:{},
              storePerks:{}, basketStamp:'old-stamp', syncedAt:'2026-01-01T00:00:00Z'
            }), {status:200, headers:{'content-type':'application/json'}}));
          });
        }
        return original(...args);
      };
    }""")
    state["up"] = True
    page.wait_for_function("() => typeof window.__release === 'function'", timeout=10000)
    page.get_by_role("button", name="Ещё действия").click()
    page.get_by_role("menuitem", name="Очистить корзину", exact=True).click()
    page.get_by_role("menuitem", name="Точно очистить корзину?").click()
    page.get_by_text("Изменения сохранены на телефоне", exact=False).wait_for()
    page.evaluate("window.__release()")
    page.wait_for_timeout(500)
    snapshot = page.evaluate("phone => JSON.parse(localStorage.getItem('korzina.spa.ws.v1.' + phone))", PHONE)
    assert snapshot["basketItems"]["1"] == []
    assert snapshot["connections"]["pyaterochka"]["connected"] is False
    assert page.evaluate("phone => localStorage.getItem('korzina.spa.dirty.v1.' + phone)", PHONE) == "1"
    assert state["posts"] == []


def test_slow_server_check_does_not_start_store_actions_on_return(app, app_script):
    page, state = app
    page.evaluate("""phone => {
      const key = 'korzina.spa.ws.v1.' + phone;
      const snapshot = JSON.parse(localStorage.getItem(key));
      snapshot.connections.pyaterochka.connected = true;
      localStorage.setItem(key, JSON.stringify(snapshot));
    }""", PHONE)
    state["up"] = False
    page.goto(ORIGIN + "/phone/basket", wait_until="domcontentloaded")
    page.evaluate("""() => {
      const original = window.fetch;
      window.fetch = (...args) => String(args[0]).includes('/api/auth/me')
        ? new Promise(() => {}) : original(...args);
    }""")
    page.add_script_tag(content=app_script)
    page.get_by_text("Тестовый товар", exact=False).first.wait_for()
    page.wait_for_timeout(800)
    assert page.evaluate("window.__actions") == []


def test_early_edit_does_not_leave_bootstrap_blocked_when_auth_hangs(app, app_script):
    page, state = app
    page.goto(ORIGIN + "/phone/basket", wait_until="domcontentloaded")
    page.evaluate("""() => {
      const original = window.fetch;
      let first = true;
      window.fetch = (...args) => {
        if (first && String(args[0]).includes('/api/auth/me')) {
          first = false;
          return new Promise(() => {});
        }
        return original(...args);
      };
    }""")
    page.add_script_tag(content=app_script)
    page.get_by_role("button", name="Настройки", exact=True).last.click()
    address = page.get_by_label("Адрес доставки")
    address.fill("Ранняя правка")
    page.get_by_role("button", name="Сохранить", exact=True).click()
    page.get_by_text("Не удалось связаться с сервером", exact=False).wait_for(timeout=11000)
    page.get_by_text("Не удалось связаться с сервером", exact=False).wait_for(state="hidden", timeout=6000)
    page.evaluate("window.__actions = []")
    address.fill("Правка после восстановления")
    page.get_by_role("button", name="Сохранить", exact=True).click()
    page.wait_for_function("() => window.__actions.includes('collect')")


@pytest.mark.parametrize("retry_before_timer", [False, True])
def test_failure_before_second_edit_timer_requires_explicit_retry(app, retry_before_timer):
    page, state = app
    page.get_by_role("button", name="Настройки", exact=True).last.click()
    address = page.get_by_label("Адрес доставки")
    page.evaluate("""() => {
      const original = window.fetch;
      const originalSetTimeout = window.setTimeout.bind(window);
      const originalClearTimeout = window.clearTimeout.bind(window);
      let heldCallback = null, heldHandle = null;
      window.__holdNextSync = false;
      window.setTimeout = (fn, ms, ...args) => {
        if (window.__holdNextSync && ms === 450) {
          window.__holdNextSync = false;
          heldCallback = () => fn(...args);
          heldHandle = originalSetTimeout(() => {}, 60000);
          window.__releaseSecondTimer = () => {
            originalClearTimeout(heldHandle);
            const callback = heldCallback;
            heldCallback = null;
            if (callback) callback();
          };
          return heldHandle;
        }
        return originalSetTimeout(fn, ms, ...args);
      };
      window.clearTimeout = id => {
        if (id === heldHandle) heldCallback = null;
        originalClearTimeout(id);
      };
      window.__postCalls = 0;
      window.fetch = (...args) => {
        if (String(args[0]).includes('/api/sync') && args[1]?.method === 'POST') {
          window.__postCalls++;
          if (window.__postCalls === 1) return new Promise((resolve, reject) => {
            window.__rejectSync = () => reject(new TypeError('connection failed'));
          });
        }
        return original(...args);
      };
    }""")
    address.fill("Первая правка")
    page.get_by_role("button", name="Сохранить", exact=True).click()
    page.wait_for_function("() => typeof window.__rejectSync === 'function'")
    page.evaluate("window.__holdNextSync = true")
    address.fill("Вторая правка")
    page.get_by_role("button", name="Сохранить", exact=True).click()
    page.wait_for_function("() => typeof window.__releaseSecondTimer === 'function'")
    assert page.evaluate("window.__postCalls") == 1
    page.evaluate("window.__rejectSync()")
    page.get_by_text("Изменения сохранены на телефоне", exact=False).wait_for()
    assert page.evaluate("window.__postCalls") == 1
    assert state["posts"] == []
    if not retry_before_timer:
        page.evaluate("window.__releaseSecondTimer()")
        page.wait_for_timeout(200)
        assert page.evaluate("window.__postCalls") == 1
    page.get_by_role("button", name="Повторить", exact=True).click()
    page.wait_for_function("phone => !localStorage.getItem('korzina.spa.dirty.v1.' + phone)", arg=PHONE)
    if retry_before_timer:
        # Release the delayed callback after the successful retry. It must have
        # been cancelled, otherwise it posts the same snapshot for a second time.
        page.evaluate("window.__releaseSecondTimer()")
    page.wait_for_timeout(300)
    assert len(state["posts"]) == 1
    assert page.evaluate("window.__postCalls") == 2
    assert state["posts"][0]["body"]["address"] == "Вторая правка"


def test_queued_edit_is_not_sent_automatically_after_previous_save_fails(app):
    page, state = app
    page.get_by_role("button", name="Настройки", exact=True).last.click()
    address = page.get_by_label("Адрес доставки")
    address.wait_for()
    page.evaluate("""() => {
      const original = window.fetch;
      window.__postCalls = 0;
      window.fetch = (...args) => {
        if (String(args[0]).includes('/api/sync') && args[1]?.method === 'POST') {
          window.__postCalls++;
          if (window.__postCalls === 1) return new Promise((resolve, reject) => {
            window.__rejectSync = () => reject(new TypeError('connection failed'));
          });
        }
        return original(...args);
      };
    }""")
    state["up"] = False
    address.fill("Тестовый адрес 1")
    page.get_by_role("button", name="Сохранить", exact=True).click()
    page.wait_for_function("() => typeof window.__rejectSync === 'function'")
    address.fill("Тестовый адрес 2")
    page.get_by_role("button", name="Сохранить", exact=True).click()
    page.wait_for_timeout(700)
    state["posts"].clear()
    state["up"] = True
    page.evaluate("window.__rejectSync()")
    page.get_by_text("Изменения сохранены на телефоне", exact=False).wait_for()
    page.wait_for_timeout(800)
    assert state["posts"] == []
    assert page.evaluate("window.__postCalls") == 1
    snapshot = page.evaluate("phone => JSON.parse(localStorage.getItem('korzina.spa.ws.v1.' + phone))", PHONE)
    assert snapshot["address"] == "Тестовый адрес 2"
    assert page.evaluate("phone => localStorage.getItem('korzina.spa.dirty.v1.' + phone)", PHONE) == "1"


def test_edit_during_explicit_retry_stays_pending_and_next_retry_sends_latest(app):
    page, state = app
    state["up"] = False
    page.get_by_role("button", name="Ещё действия").click()
    page.get_by_role("menuitem", name="Очистить корзину", exact=True).click()
    page.get_by_role("menuitem", name="Точно очистить корзину?").click()
    page.get_by_text("Изменения сохранены на телефоне", exact=False).wait_for()
    state["up"] = True
    state["posts"].clear()
    page.evaluate("""() => {
      const original = window.fetch;
      let held = false;
      window.fetch = (...args) => {
        if (!held && String(args[0]).includes('/api/sync') && args[1]?.method === 'POST') {
          held = true;
          return new Promise(resolve => {
            window.__finishSync = () => resolve(new Response(JSON.stringify({ok:true,
              syncedAt:'2026-01-01T00:00:00Z', basketStamp:'', serverStarted:[]}),
              {status:200, headers:{'content-type':'application/json'}}));
          });
        }
        return original(...args);
      };
    }""")
    page.get_by_role("button", name="Повторить", exact=True).click()
    page.wait_for_function("() => typeof window.__finishSync === 'function'")
    page.get_by_role("button", name="Настройки", exact=True).last.click()
    page.get_by_label("Адрес доставки").fill("Новый тестовый адрес")
    page.get_by_role("button", name="Сохранить", exact=True).click()
    page.evaluate("window.__finishSync()")
    page.get_by_role("button", name="Повторить", exact=True).wait_for()
    assert page.get_by_text("Изменения сохранены на телефоне", exact=False).is_visible()
    assert page.evaluate("phone => localStorage.getItem('korzina.spa.dirty.v1.' + phone)", PHONE) == "1"
    page.get_by_role("button", name="Повторить", exact=True).click()
    page.wait_for_function("phone => !localStorage.getItem('korzina.spa.dirty.v1.' + phone)", arg=PHONE)
    assert len(state["posts"]) == 1
    assert state["posts"][0]["body"]["address"] == "Новый тестовый адрес"


def test_stale_recovery_response_cannot_restore_logged_out_profile(app):
    page, state = app
    state["up"] = False
    page.evaluate("window.kzRunsChanged()")
    page.get_by_text("Не удалось связаться с сервером", exact=False).wait_for()
    page.evaluate("""() => {
      const original = window.fetch;
      window.fetch = (...args) => {
        if (String(args[0]).includes('/api/runs') && !window.__held) {
          window.__held = true;
          return new Promise(resolve => {
            window.__release = () => resolve(new Response(JSON.stringify({
              storeQuotes:{}, connections:{pyaterochka:{connected:true}}, prices:{},
              storePerks:{}, basketStamp:'old-stamp', syncedAt:'2026-01-01T00:00:00Z'
            }), {status:200, headers:{'content-type':'application/json'}}));
          });
        }
        return original(...args);
      };
    }""")
    state["up"] = True
    page.wait_for_function("() => typeof window.__release === 'function'", timeout=10000)
    page.get_by_role("button", name="Настройки", exact=True).last.click()
    page.get_by_role("button", name="Выйти", exact=True).click()
    page.get_by_label("Номер телефона").wait_for()
    page.evaluate("window.__release()")
    page.wait_for_timeout(500)
    assert page.get_by_label("Номер телефона").is_visible()
    assert page.evaluate("localStorage.getItem('korzina.spa.auth.v1')") is None
    assert all(request["path"] != "/api/sync" for request in state["posts"])
