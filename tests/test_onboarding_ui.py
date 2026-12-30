"""Проверка входа в сети и восстановления карты через настоящий SPA в Chrome."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import time
import urllib.request
from urllib.parse import urlparse

import pytest

ROOT = Path(__file__).resolve().parents[1]
pw = pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def spa_server(tmp_path_factory):
    node = shutil.which("node")
    tsx = ROOT / "node_modules/tsx/dist/cli.mjs"
    if not node or not tsx.exists():
        pytest.skip("Для проверки SPA нужны Node.js и установленные зависимости")

    task_dir = tmp_path_factory.mktemp("onboarding-spa")
    source = (ROOT / "src/server.ts").read_text(encoding="utf-8")
    for old, new in (
        ("from 'cookie-parser'", f"from '{(ROOT / 'node_modules/cookie-parser/index.js').as_uri()}'"),
        ("from 'express'", f"from '{(ROOT / 'node_modules/express/index.js').as_uri()}'"),
        ("from './middleware/auth.js'", f"from '{(ROOT / 'src/middleware/auth.ts').as_uri()}'"),
        ("from './routes/api.js'", f"from '{(ROOT / 'src/routes/api.ts').as_uri()}'"),
        ("import('vite')", f"import('{(ROOT / 'node_modules/vite/dist/node/index.js').as_uri()}')"),
    ):
        assert old in source
        source = source.replace(old, new)
    source = source.replace(
        "viteServer = await createViteServer({",
        f"viteServer = await createViteServer({{\n      cacheDir: {json.dumps(str(task_dir / 'vite-cache'))},",
    )
    server = task_dir / "server.mts"
    server.write_text(source, encoding="utf-8")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = os.environ.copy()
    env.update(PORT=str(port), TEMP=str(task_dir), TMP=str(task_dir))
    env.pop("INSTALL_PIN", None)
    process = subprocess.Popen(
        [node, str(tsx), str(server)], cwd=ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(300):
            if process.poll() is not None:
                pytest.fail("Локальный SPA-сервер завершился при запуске")
            try:
                with urllib.request.urlopen(base + "/api/health", timeout=1) as response:
                    if response.status == 200:
                        break
            except (OSError, TimeoutError):
                time.sleep(0.1)
        else:
            pytest.fail("Локальный SPA-сервер не запустился")
        yield base
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


@pytest.fixture
def browser():
    with pw.sync_playwright() as engine:
        try:
            instance = engine.chromium.launch(channel="chrome", headless=True)
        except pw.Error as exc:
            pytest.skip(f"Chrome недоступен: {exc}")
        yield instance
        instance.close()


def page_at(browser, base, *, bridge=False):
    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    if bridge:
        context.add_init_script("""window.__bridgeCalls=[]; window.Korzina={
          info:()=>JSON.stringify({version:'test'}),
          login:(s)=>{window.__bridgeCalls.push('login:'+s);return true},
          openStore:(s)=>{window.__bridgeCalls.push('open:'+s);return true},
          receiptStatus:()=>JSON.stringify({}), setAuthToken:()=>{},
          busy:()=>JSON.stringify({going:[],soon:[]})};""")
    page = context.new_page()
    return context, page


def block_external(route):
    host = urlparse(route.request.url).hostname
    if host not in ("127.0.0.1", "localhost"):
        route.abort()
    else:
        route.continue_()


def enter_settings(page, base, *, demo=False):
    page.goto(base, wait_until="domcontentloaded")
    if demo:
        page.get_by_role("button", name="Посмотреть демо-корзину").click()
    else:
        page.get_by_label("Номер телефона").fill("+7 999 170-99-91")
        page.get_by_role("button", name="Войти", exact=True).click()
    page.get_by_role("button", name="Настройки", exact=True).last.click()
    page.get_by_role("heading", name="Настройки", exact=True).wait_for()


def test_store_bonuses_do_not_create_a_session(browser, spa_server):
    context, page = page_at(browser, spa_server)
    try:
        page.route("**/*", block_external)
        enter_settings(page, spa_server)
        page.get_by_role("button", name="Магнит Войти / бонусы").click()
        dialog = page.get_by_role("dialog")
        assert dialog.locator("textarea").count() == 0
        dialog.get_by_label("Бонусы сети, ₽").fill("100")
        dialog.get_by_role("button", name="Сохранить", exact=True).click()
        assert page.get_by_text("0 из 10", exact=True).count() == 1
        assert page.get_by_text("Впрок", exact=True).count() == 0
        page.wait_for_timeout(1800)  # локальное сохранение и отложенная синхронизация
        page.reload(wait_until="domcontentloaded")
        page.get_by_role("button", name="Магнит", exact=False).first.click()
        dialog = page.get_by_role("dialog")
        assert dialog.get_by_label("Бонусы сети, ₽").input_value() == "100"
        assert dialog.get_by_text("Аккаунт подключён", exact=False).count() == 0
    finally:
        context.close()


@pytest.mark.parametrize("demo", [False, True])
def test_prices_shortcut_matches_available_stores(browser, spa_server, demo):
    context, page = page_at(browser, spa_server)
    try:
        page.route("**/*", block_external)
        enter_settings(page, spa_server, demo=demo)
        summary = page.get_by_role("progressbar", name="Подключённые магазины").locator("..")
        total = re.search(r"из\s+(\d+)", summary.inner_text())
        assert total and int(total[1]) > 0
        count = total[1]
        shortcut = page.get_by_role("button", name="Таблица цен и условия сетей")
        caption = shortcut.inner_text()
        for shown in re.findall(r"(\d+)\s+(?:магазин|сет)", caption):
            assert shown == count, caption
        shortcut.click()
        page.get_by_role("tab", name=f"Условия сетей ({count})", exact=True).click()
        page.get_by_text("Доставка:", exact=False).first.wait_for()
        assert page.get_by_text("Впрок", exact=True).count() == 0
    finally:
        context.close()


def test_demo_order_options_keep_both_store_names_and_price_visible(browser, spa_server):
    context, page = page_at(browser, spa_server, bridge=True)
    try:
        page.set_viewport_size({"width": 360, "height": 752})
        page.route("**/*", block_external)
        page.goto(spa_server, wait_until="domcontentloaded")
        page.get_by_role("button", name="Посмотреть демо-корзину").click()
        page.locator(".ub-variant-trigger").click()
        dialog = page.get_by_role("dialog", name="Варианты заказа")
        dialog.locator(".ub-vrow.is-selected").wait_for(timeout=6000)
        pairs = dialog.locator(".ub-vrow").filter(has=page.locator(".ub-vrow-title").filter(has_text="+"))
        assert pairs.count() > 0
        assert dialog.locator('.ub-vrow.is-selected[aria-pressed="true"]').count() == 1
        assert dialog.locator(".ub-vrow-diff.is-ok").filter(has_text="нет").count() == 0
        page.evaluate("document.fonts.ready")
        for width in (360, 320, 390, 520):
            page.set_viewport_size({"width": width, "height": 752})
            assert page.locator(".ub-vt-meta").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
            clipped = dialog.evaluate("""panel => [...panel.querySelectorAll('.ub-vrow')].flatMap(row => {
                const bounds = row.getBoundingClientRect();
                const parts = row.querySelectorAll('.ub-vrow-title, .ub-vrow-price, .ub-vrow-diff, .ub-vrow-kpi');
                const bad = [...parts].some(el => {
                    const box = el.getBoundingClientRect();
                    return box.left < bounds.left || box.right > bounds.right ||
                        box.width <= 0 || el.scrollWidth > el.clientWidth + 1;
                });
                return bad ? [row.querySelector('.ub-vrow-title').textContent] : [];
            })""")
            assert not clipped, (width, clipped)
            assert dialog.evaluate("panel => panel.scrollWidth <= panel.clientWidth + 1")
        pair = pairs.first
        title = pair.locator(".ub-vrow-title").inner_text()
        pair.click()
        dialog.wait_for(state="hidden")
        page.set_viewport_size({"width": 360, "height": 752})
        page.locator(".ub-variant-trigger").click()
        assert dialog.locator('.ub-vrow[aria-pressed="true"] .ub-vrow-title').inner_text() == title
    finally:
        context.close()


@pytest.mark.parametrize("again", [False, True])
def test_pyat_saved_login_and_expired_login_have_different_actions(browser, spa_server, again):
    context, page = page_at(browser, spa_server, bridge=True)

    def profile(route):
        response = route.fetch()
        data = response.json()
        data["snapshot"]["connections"]["pyaterochka"].update(
            connected=not again, mode="session", again=again,
        )
        route.fulfill(response=response, json=data)

    try:
        page.set_viewport_size({"width": 320, "height": 700})
        page.route("**/*", block_external)
        page.route(spa_server + "/api/auth/login", profile)
        enter_settings(page, spa_server)
        store = page.get_by_role("button", name="Пятёрочка", exact=False).first
        if again:
            assert "Войти снова" in store.inner_text()
            store.click()
            assert page.evaluate("window.__bridgeCalls") == ["login:pyaterochka"]
        else:
            store.click()
            dialog = page.get_by_role("dialog", name="Настройки сети Пятёрочка")
            assert "Вход сохранён на телефоне" in dialog.inner_text()
            assert dialog.get_by_role("button", name="Открыть магазин").count() == 1
            assert dialog.evaluate("e => e.scrollWidth <= e.clientWidth")
            dialog.get_by_role("button", name="Войти заново в «Пятёрочку»").click(timeout=3000)
            assert page.evaluate("window.__bridgeCalls") == ["login:pyaterochka"]
    finally:
        context.close()


def test_connected_store_can_be_opened_without_redistributing_baskets(browser, spa_server):
    context, page = page_at(browser, spa_server, bridge=True)

    def connected_profile(route):
        response = route.fetch()
        data = response.json()
        ws = data["snapshot"]
        ws["connections"]["perekrestok"].update(connected=True, mode="session", again=False)
        ws["basketStamp"] = "active"
        ws["storeQuotes"] = {
            "perekrestok": dict(store_code="perekrestok", status="collecting", stamp="previous")
        }
        route.fulfill(response=response, json=data)

    try:
        page.set_viewport_size({"width": 360, "height": 734})
        page.route("**/*", block_external)
        page.route(spa_server + "/api/auth/login", connected_profile)
        enter_settings(page, spa_server)
        page.evaluate("""() => {
          window.Korzina.openStore = (...args) => { window.__bridgeCalls.push(args); return false };
          window.Korzina.ordered = () => { window.__bridgeCalls.push('order'); return true };
          window.Korzina.collect = () => { window.__bridgeCalls.push('collect'); return '{}' };
        }""")
        store = page.get_by_role("button", name="Перекрёсток", exact=False).first
        store.click()
        dialog = page.get_by_role("dialog", name="Настройки сети Перекрёсток")
        dialog.get_by_role("button", name="Войти заново в Перекрёсток").wait_for()
        action = dialog.get_by_role("button", name="Открыть магазин", exact=True)
        assert action.count() == 1
        assert "Состав корзины не подтверждён" in store.inner_text()
        assert dialog.evaluate("e => e.scrollWidth <= e.clientWidth")
        action.click()
        assert "Не удалось открыть магазин" in dialog.get_by_role("alert").inner_text(timeout=3000)
        assert page.evaluate("window.__bridgeCalls") == [["perekrestok"]]
        page.evaluate("""() => {
          window.Korzina.openStore = (...args) => { window.__bridgeCalls.push(args); return true };
        }""")
        action.click()
        dialog.wait_for(state="hidden")
        assert page.evaluate("window.__bridgeCalls") == [["perekrestok"], ["perekrestok"]]
    finally:
        context.close()


def test_unpriced_good_is_not_described_as_out_of_stock(browser, spa_server):
    context, page = page_at(browser, spa_server, bridge=True)

    def incomplete_basket(route):
        response = route.fetch()
        data = response.json()
        ws = data["snapshot"]
        code = "pyaterochka"
        store = next(row for row in ws["stores"] if row["code"] == code)
        price = dict(store_code=code, price=99.9, sku="111", raw_name="Молоко", unit="pcs",
                     in_stock=True, expires_at_ms=int(time.time() * 1000) + 3600000, source="live")
        ws.update(stores=[store], connections={code: dict(store_code=code, connected=True, mode="session")},
                  baskets=[dict(id=1, name="Список", source="manual")], lastBasketId=1,
                  products=[dict(id=i, name=n, title=n, unit="pcs", active=True)
                            for i, n in [(1, "Молоко"), (2, "Кефир")]],
                  basketItems={"1": [dict(basket_id=1, product_id=i, qty=1) for i in (1, 2)]},
                  prices={"1": {code: price}}, storeQuotes={}, basketStamp="partial")
        route.fulfill(response=response, json=data)

    try:
        page.set_viewport_size({"width": 320, "height": 700})
        page.route("**/*", block_external)
        page.route(spa_server + "/api/auth/login", incomplete_basket)
        page.goto(spa_server, wait_until="domcontentloaded")
        page.get_by_label("Номер телефона").fill("+7 999 170-99-92")
        page.get_by_role("button", name="Войти", exact=True).click()
        missing = page.locator(".ub-store-missing")
        assert "Кефир" in missing.inner_text(timeout=6000)
        assert "не вошло в расчёт" in missing.inner_text().lower()
        assert "вне расчёта" in page.locator(".ub-store-sub-inline").first.inner_text().lower()
        assert "Нет в Пятёрочке" not in missing.inner_text()
        assert page.locator(".ub-store-head").first.evaluate("e => e.scrollWidth <= e.clientWidth")
    finally:
        context.close()


@pytest.mark.parametrize("code,host", [("lenta", "lenta.com"), ("vkusvill", "vkusvill.ru")])
def test_link_order_distinguishes_estimate_from_store_total(browser, spa_server, code, host):
    context, page = page_at(browser, spa_server, bridge=True)
    product_name = "Молоко ультрапастеризованное М 3,2%, без змж, 950 г"

    def linked_basket(route):
        response = route.fetch()
        data = response.json()
        ws = data["snapshot"]
        store = next(row for row in ws["stores"] if row["code"] == code)
        store.update(delivery_fee=0, free_delivery_from=0, min_order=0)
        quote = dict(store_code=code, status="ready", stamp="link-check", available_count=0,
                     basket_id=1, expires_at_ms=int(time.time() * 1000) + 3600000,
                     total_count=1, missing_names=[], cart_link=f"https://{host}/basket/?share=test",
                     source="ours", totals_usable=False, items_confirmed=False)
        price = dict(store_code=code, price=119.99, sku="3390", raw_name=product_name, unit="pcs",
                     in_stock=True, expires_at_ms=int(time.time() * 1000) + 3600000, source="live")
        ws.update(stores=[store], connections={code: dict(store_code=code, connected=True, mode="session")},
                  address="Москва, Тверская улица, 1",
                  baskets=[dict(id=1, name="Список", source="manual")], lastBasketId=1,
                  products=[dict(id=1, name=product_name, title=product_name, unit="pcs", active=True)],
                  basketItems={"1": [dict(basket_id=1, product_id=1, qty=2)]},
                  prices={"1": {code: price}}, storeQuotes={code: quote}, basketStamp=quote["stamp"])
        route.fulfill(response=response, json=data)

    try:
        page.set_viewport_size({"width": 360, "height": 734})
        page.route("**/*", block_external)
        page.route(spa_server + "/api/auth/login", linked_basket)
        page.goto(spa_server, wait_until="domcontentloaded")
        page.get_by_label("Номер телефона").fill("+7 999 170-99-92")
        page.get_by_role("button", name="Войти", exact=True).click()
        assert page.locator(".ub-vt-del").inner_text(timeout=6000).strip() == "уточнить"
        row = page.locator(".ub-split-row").first
        row.wait_for(timeout=5000)
        assert "950\u00a0г" in row.locator(".ub-split-row-name").text_content()
        assert row.evaluate("""e => {
            const label = e.querySelector('.ub-split-row-name');
            const stepper = e.querySelector('.ub-mini-step').getBoundingClientRect();
            const word = 'ультрапастеризованное';
            const start = label.textContent.indexOf(word);
            if (start < 0) return false;
            const range = document.createRange();
            range.setStart(label.firstChild, start);
            range.setEnd(label.firstChild, start + word.length);
            return range.getClientRects().length === 1 &&
                label.getBoundingClientRect().bottom <= stepper.top &&
                e.scrollWidth <= e.clientWidth + 1;
        }""")
        page.locator(".ub-variant-trigger").click()
        assert "уточнить" in page.get_by_role("dialog", name="Варианты заказа").inner_text()
        page.get_by_role("button", name="Свернуть варианты", exact=True).click()
        page.locator(".ub-total-trigger").click(timeout=6000)
        receipt = page.get_by_role("dialog", name="Расчёт заказа")
        assert "Предварительно" in receipt.inner_text()
        assert "Уточните в магазине" in receipt.inner_text()
        assert "Бесплатно" not in receipt.inner_text()
        assert "К оплате" not in receipt.inner_text()
        receipt.get_by_role("button", name="Закрыть расчёт").click()
        page.locator(".ub-cta-lime").click(timeout=6000)
        dialog = page.get_by_role("dialog", name="Проверка корзины")
        dialog.get_by_role("button", name="Открыть корзину", exact=True).wait_for(timeout=5000)
        title = dialog.locator(".checkout-title").inner_text()
        assert "Расчёт" in title and "239,98" in title
        assert dialog.evaluate("e => e.scrollWidth <= e.clientWidth")
        wording = dialog.inner_text()
        if code == "lenta":
            for term in ("Добавить в корзину", "самовывоз", "Обновите", "миним", "Подробнее", "сборк", "доставк"):
                assert term in wording
        else:
            assert "самовывоз" not in wording and "Подробнее" not in wording
        dialog.get_by_role("button", name="Закрыть", exact=True).click()
        page.get_by_role("button", name="Настройки", exact=True).last.click()
        row = page.locator(".spa-store-row").first
        assert "По расчёту" in row.inner_text(timeout=3000)
        assert "Доступно 0" not in row.inner_text()
    finally:
        context.close()


def test_demo_store_settings_never_open_real_store(browser, spa_server):
    context, page = page_at(browser, spa_server, bridge=True)
    try:
        page.route("**/*", block_external)
        enter_settings(page, spa_server, demo=True)
        for name in ("Монетка", "Лента"):
            page.get_by_role("button", name=name, exact=False).first.click()
            dialog = page.get_by_role("dialog")
            dialog.get_by_text("В демо вход в магазины недоступен", exact=False).wait_for()
            assert dialog.get_by_text("Аккаунт подключён").count() == 0
            assert dialog.get_by_text("Отключить", exact=True).count() == 0
            assert dialog.get_by_role("button", name="Открыть магазин", exact=True).count() == 0
            assert dialog.locator("a").count() == 0
            assert page.evaluate("window.__bridgeCalls") == []
            dialog.get_by_role("button", name="Закрыть").click()
    finally:
        context.close()


@pytest.mark.parametrize("failure", ["network", "empty_script"])
def test_map_script_failure_can_be_retried(browser, spa_server, failure):
    context, page = page_at(browser, spa_server)
    attempted = []

    def network(route):
        url = urlparse(route.request.url)
        if url.path.endswith("/static/leaflet/leaflet.js"):
            attempted.append(url.path)
            if len(attempted) == 1:
                if failure == "network":
                    return route.abort()
                return route.fulfill(status=200, content_type="application/javascript", body="/* empty */")
        if "/api/map/tile/" in url.path:
            return route.fulfill(status=503, body="")
        return block_external(route)

    try:
        page.route("**/*", network)
        enter_settings(page, spa_server)
        page.get_by_role("button", name="Указать на карте").click()
        page.get_by_text("Не удалось загрузить карту.", exact=True).wait_for()
        page.get_by_role("button", name="Повторить", exact=True).click()
        page.get_by_text("Нажмите на дом или перетащите точку", exact=True).wait_for()
        assert len(attempted) == 2
    finally:
        context.close()


def test_login_failure_allows_retry_and_invalid_discount_cannot_be_saved(browser, spa_server):
    context, page = page_at(browser, spa_server, bridge=True)
    try:
        page.route("**/*", block_external)
        enter_settings(page, spa_server)
        page.evaluate("window.Korzina.login=()=>false")
        page.get_by_role("button", name="Магнит Войти в приложении").click()
        dialog = page.get_by_role("dialog")
        dialog.get_by_text("Не удалось открыть вход", exact=False).wait_for()
        dialog.get_by_role("button", name="Войти в Магнит").click()
        assert dialog.is_visible()
        save = dialog.get_by_role("button", name="Сохранить", exact=True)
        for label, value, warning in [
            ("Скидка, %", "91", "90 %"),
            ("Бонусы сети, ₽", "-1", "не ниже нуля"),
            ("Списание бонусов, %", "105", "100 %"),
        ]:
            field = dialog.get_by_label(label, exact=True)
            field.fill(value)
            dialog.get_by_text(warning, exact=False).wait_for()
            assert save.is_disabled()
            field.fill("0")
            assert save.is_enabled()
        page.evaluate("window.Korzina.login=()=>true")
        dialog.get_by_role("button", name="Войти в Магнит").click()
        dialog.wait_for(state="hidden")
    finally:
        context.close()
