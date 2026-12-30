"""Считывание количества на настоящей разметке карточки без обращений к магазину."""
import json
from pathlib import Path
import re

import pytest

pw = pytest.importorskip("playwright.sync_api")
JAVA = (Path(__file__).resolve().parents[1] /
        "android/app/app/src/main/java/ru/moyakorzina/app/MainActivity.java")


def _script(name="PICK_JS"):
    lines = JAVA.read_text(encoding="utf-8").split("private static final String " + name + " =", 1)[1]
    lines = lines.split("\n\n", 1)[0]
    parts = re.findall(r'^\s*(?:\+\s*)?("(?:[^"\\]|\\.)*")\s*;?\s*$', lines, re.M)
    return "".join(json.loads(s) for s in parts)


@pytest.fixture(scope="module")
def chromium():
    with pw.sync_playwright() as engine:
        try:
            browser = engine.chromium.launch(channel="chrome", headless=True)
        except pw.Error as exc:
            pytest.skip(f"Chrome недоступен: {exc}")
        yield browser
        browser.close()


def test_pyat_cart_explains_missing_items_and_delivery_time_without_clicking(chromium):
    script = _script("CHECKOUT_PAGE_JS").replace("%s", "false")
    page = chromium.new_page(viewport={"width": 360, "height": 740})
    page.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8", body="""
        <script>window.taps = []</script>
        <main>Корзина<br>Здесь пока пусто</main>
        <button onclick="taps.push('add')">Добавить</button>
        <button onclick="taps.push('time')">Сегодня 07:00–08:00</button>
        <button id="order" disabled onclick="taps.push('buy')">Оформить заказ</button>
    """))
    page.goto("https://5ka.ru/cart/")
    assert page.evaluate(script) == "cart-empty"
    page.locator("main").evaluate("n => n.innerText='Выберите время доставки\\nВаш заказ'")
    assert page.evaluate(script) == "pyat-time"
    page.locator("#order").evaluate("n=>n.disabled=false")
    assert page.evaluate(script) == "cart-ready"
    page.locator("main").evaluate("n => n.innerText='Проверьте подключение к интернету и повторите попытку'")
    assert page.evaluate(script) == "cart-unavailable"
    page.locator("main").evaluate("n => n.innerText='Подтвердите, что вы не робот'")
    assert page.evaluate(script) == "challenge"
    assert page.evaluate("taps") == []
    for url in ("https://5ka.ru/cart/checkout/", "https://example.org/cart/"):
        page.goto(url)
        assert page.evaluate(script) == ""
        assert page.evaluate("taps") == []
    page.close()


def test_pyat_delivery_pause_takes_priority_and_never_changes_the_order(chromium):
    script = _script("CHECKOUT_PAGE_JS").replace("%s", "false")
    page = chromium.new_page(viewport={"width": 360, "height": 740})
    page.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8", body="""
        <script>window.taps = []</script>
        <main>Корзина<br>Выберите время доставки<br>
          <strong>Временно без доставки</strong>
          <span>Скоро всё заработает, а пока можно собрать корзину</span>
          <button onclick="taps.push('refresh')">Обновить</button>
          <div>Ваш заказ</div>
          <button disabled onclick="taps.push('order')">Оформить заказ</button>
        </main>
    """))
    page.goto("https://5ka.ru/")
    assert page.evaluate(script) == ""
    page.evaluate("history.pushState({}, '', '/cart?from=menu')")
    assert page.evaluate(script) == "pyat-paused"
    assert page.evaluate("taps") == []
    page.locator("strong").evaluate("n => n.innerText='Временно\\nбез\\u00a0доставки'")
    assert page.evaluate(script) == "pyat-paused"
    page.locator("main").evaluate("n => n.prepend('Товар '.repeat(220))")
    assert page.evaluate(script) == "pyat-paused"
    page.locator("main").evaluate("n => n.firstChild.remove()")
    page.locator("strong").evaluate("n => n.hidden=true")
    assert page.evaluate(script) == "pyat-time"
    page.locator("strong").evaluate("n => n.hidden=false")
    page.locator("main").evaluate("n => n.prepend('Товар '.repeat(220)+'Подтвердите, что вы не робот')")
    assert page.evaluate(script) == "challenge"
    page.locator("main").evaluate("n => n.firstChild.replaceWith('Товар '.repeat(220)+'403 Forbidden')")
    assert page.evaluate(script) == "blocked"
    page.locator("main").evaluate("n => n.firstChild.remove()")
    page.evaluate("history.replaceState({}, '', '/cart/checkout/')")
    assert page.evaluate(script) == ""
    page.goto("https://example.org/cart/")
    assert page.evaluate(script) == ""
    assert page.evaluate("taps") == []
    page.close()


@pytest.mark.parametrize("origin", ["https://www.perekrestok.ru", "https://perekrestok.ru"])
def test_cross_cart_error_and_empty_state_do_not_trigger_a_repeat(chromium, origin):
    script = _script("CHECKOUT_PAGE_JS").replace("%s", "false")
    page = chromium.new_page(viewport={"width": 360, "height": 740})
    page.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8", body="""
        <script>window.taps = []</script>
        <main class="cart-container">
          <h1>Корзина</h1>
          <section>Проблемы с подключением<br>Проверьте интернет или попробуйте позже</section>
          <button onclick="taps.push('retry')">Повторить</button>
          <button onclick="taps.push('add')">Добавить</button>
          <button onclick="taps.push('place')">Оформить заказ</button>
        </main>
    """))
    try:
        page.goto(origin + "/")
        assert page.evaluate(script) == ""
        page.evaluate("history.pushState({}, '', '/cart?from=menu')")
        assert page.evaluate(script) == "cart-unavailable"
        message = page.locator("section")
        message.evaluate("n => n.innerText='Здесь пока пусто'")
        assert page.evaluate(script) == "cart-empty"
        message.evaluate("n => n.innerText='Здесь пока пусто\\nРазверните картинку'")
        assert page.evaluate(script) == "challenge"
        message.evaluate("n => n.innerText='Здесь пока пусто\\nПроблемы с подключением'")
        assert page.evaluate(script) == "cart-unavailable"
        message.evaluate("n => n.innerText='Здесь пока пусто\\nУкажите адрес доставки, чтобы увидеть товары'")
        assert page.evaluate(script) == "address"
        message.evaluate("n => n.innerText='Сборка и упаковка 59 ₽\\nИтого 1 042,95 ₽'")
        assert page.evaluate(script) == "cart-ready"
        message.evaluate("n => n.innerText='Корзина загружается'")
        assert page.evaluate(script) == ""
        page.evaluate("history.replaceState({}, '', '/cart/')")
        message.evaluate("n => n.innerText='Здесь\\nпока\\u00a0пусто'")
        assert page.evaluate(script) == "cart-empty"
        page.evaluate("history.pushState({}, '', '/cart/checkout')")
        assert page.evaluate(script) == ""
        assert page.evaluate("taps") == []
        # Chrome may upgrade an HTTP navigation to HTTPS before serving the fixture.
        http = "(location => " + script + ")(new URL('http://www.perekrestok.ru/cart'))"
        assert page.evaluate(http) == ""
        for wrong in ("https://example.org/cart", "https://perekrestok.ru.example.org/cart",
                      "https://www.perekrestok.ru:8443/cart"):
            page.goto(wrong)
            assert page.evaluate(script) == ""
            assert page.evaluate("taps") == []
    finally:
        page.close()


def test_dixy_cart_waits_for_the_panel_and_never_accepts_a_banner(chromium):
    page = chromium.new_page(viewport={"width": 360, "height": 740})
    page.set_content("""
      <script>window.taps=[]</script>
      <button onclick="taps.push('cart')">Корзина<br>1</button>
      <button onclick="taps.push('buy')">К оформлению</button>
      <button id="banner" style="position:fixed;inset:0" onclick="taps.push('accept')">Согласен</button>
      <div class="cart cart-js" hidden>Товары</div>
    """)
    menu = _script("CHECKOUT_PAGE_JS").replace("%s", "true")
    assert page.evaluate(menu) == "covered"
    assert page.evaluate("taps") == []
    page.locator("#banner").evaluate("e => e.remove()")
    assert page.evaluate(menu) == "opened"
    assert page.evaluate(menu) == "waiting"
    page.evaluate("window.__kzCartAttemptAt -= 5000")
    assert page.evaluate(menu) == "opened"
    page.evaluate("window.__kzCartAttemptAt -= 5000")
    assert page.evaluate(menu) == "manual"
    page.locator(".cart-js").evaluate("e => {e.hidden=false; e.classList.add('active')}")
    assert page.evaluate(menu) == "active"
    page.evaluate("""() => {
      const banner = document.createElement('div');
      banner.style.cssText = "position:fixed;inset:0;z-index:7";
      banner.innerText = "График работы в праздники";
      document.body.appendChild(banner);
    }""")
    assert page.evaluate(menu) == "covered"
    assert page.evaluate("taps") == ["cart", "cart"]
    page.close()


def test_readable_existing_pack_count_and_safe_recheck(chromium):
    script = _script()
    options = dict(add="^в корзину$", plus=r"^\+$", again=False, below=700)
    page = chromium.new_page(viewport={"width": 360, "height": 740})
    page.set_content("""
        <h1>Овсянка 400 г</h1><p>76,25 ₽</p>
        <div class="quantity-stepper">
          <button>−</button><span id="qty">1 шт.</span>
          <button id="more" onclick="qty.innerText = '4 шт.'">+</button>
        </div><h2>Похожие</h2>
        <div class="stepper"><button>−</button>6 шт.<button>+</button></div>
    """)

    def read(**extra):
        return json.loads(page.evaluate(script.replace("%s", json.dumps(options | extra))))

    before = read()
    assert before["inCart"] and not before["found"] and before["pcs"] == 1
    assert read(again=True, knownPacks=True)["pcs"] == 1
    assert page.locator("[data-korzina-add]").get_attribute("id") == "more"
    page.locator("#more").click()
    assert read(again=True, countOnly=True)["pcs"] == 4
    for label in ("", "1,2 кг", "500 г", "79 ₽", "от 2 шт.", "1/3", "0"):
        page.locator("#qty").evaluate("(e,v)=>e.innerText=v", label)
        assert read()["pcs"] is None, label
    page.locator(".quantity-stepper").evaluate("(e)=>e.remove()")
    assert read(again=True, countOnly=True)["pcs"] is None
    page.close()


def test_open_cart_uses_only_the_menu_and_never_places_an_order(chromium):
    from app.phonecart import CART_PAGES

    assert CART_PAGES["dixy"] == ("https://dixy.ru/",)
    script = _script("CHECKOUT_PAGE_JS")
    page = chromium.new_page(viewport={"width": 360, "height": 740})
    page.set_content("""
        <script>window.taps = []</script>
        <button onclick="taps.push('add')">В корзину</button>
        <button onclick="taps.push('buy')">Оформить заказ</button>
        <button onclick="taps.push('empty')">Очистить корзину</button>
        <button style="display:none" onclick="taps.push('hidden')">Корзина</button>
        <button disabled onclick="taps.push('disabled')">Корзина</button>
        <button onclick="taps.push('open')">Корзина<br>2</button>
    """)
    assert page.evaluate(script.replace("%s", "false")) == ""
    assert page.evaluate("taps") == []
    assert page.evaluate(script.replace("%s", "true")) == "opened"
    page.evaluate(script.replace("%s", "true"))
    assert page.evaluate("taps") == ["open"]
    for message, state in (
        ("Разверните картинку горизонтально", "challenge"),
        ("Проблемы со связью. Проверьте настройки интернета и VPN", "blocked"),
        ("Выберите магазин или адрес", "address"),
        ("403 Error Forbidden", "blocked"),
    ):
        page.locator("body").evaluate("(e,v)=>e.innerText=v", message)
        assert page.evaluate(script.replace("%s", "true")) == state
    page.close()


def test_dixy_cart_is_a_panel_on_the_same_page(chromium):
    """После «Собрать» на главной видны товары и баннер, корзина появляется позже."""
    import json
    page = chromium.new_page(viewport={"width": 360, "height": 740})
    page.set_content("""
      <script>window.taps=[]</script>
      <p>Итого 900 ₽</p><p>Кефир 900 мл</p>
      <button onclick="taps.push('add')">В корзину</button>
      <button onclick="taps.push('checkout')">Оформить заказ</button>
      <button class="fixed-cart" onclick="taps.push('cart')">Корзина<br>1</button>
      <div class="cart cart-js" hidden>
        <div class="items"><div class="item">
          <div>Молоко Лебедянь 3,4-6% 1,4л отборное пастеризованное</div>
          <div>1 ШТ</div>
        </div></div>
        <div>Минимальная сумма заказа - 1000 руб.</div>
        <div>1 товар<br>1.43 кг<br>189.99 руб.</div>
        <div>Экономия<br>-20.00 руб.</div><div>Сервисный сбор<br>29.00 руб.</div>
        <div>Итого<br>198.99 руб.</div>
        <div>Минимальный заказ - 1000 руб.</div><div>Не хватает 830.01 руб.</div>
      </div>
    """)
    menu = _script("CHECKOUT_PAGE_JS").replace("%s", "true")
    assert page.evaluate(menu) == "opened"
    assert page.evaluate(menu) != "opened"
    page.locator(".cart-js").evaluate("(e)=>{e.hidden=false; e.classList.add('active')}")
    assert page.evaluate(menu) == "active"
    assert page.evaluate("taps") == ["cart"]
    info = json.loads(page.evaluate(_script("READ_JS")))
    assert {t["kind"]: t["amount"] for t in info["totals"]} == {
        "min": 1000, "goods": 189.99, "discount": 20, "service": 29, "total": 198.99,
    }
    assert [v["amount"] for v in info["totals"] if v["kind"] == "total"] == [198.99]
    args = json.dumps({"names": ["Молоко Лебедянь 3,4-6% 1,4л отборное пастеризованное",
                                 "Кефир 900 мл"], "gone": "нет в наличии"}, ensure_ascii=False)
    checked = json.loads(page.evaluate(_script("CART_GONE_JS").replace("%s", args)))
    assert checked["seen"] == [0]
    assert checked["pieces"] == {"0": 1}
    page.close()
