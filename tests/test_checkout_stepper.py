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
