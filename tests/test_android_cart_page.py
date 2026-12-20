"""Проверка кода, которым Android читает страницу корзины после нажатий."""
from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from app import phonecart


MAIN = Path(__file__).resolve().parents[1] / "android/app/app/src/main/java/ru/moyakorzina/app/MainActivity.java"


def script(name: str) -> str:
    """Исполняем строку из приложения, сохраняя экранирование скрипта в Java."""
    source = MAIN.read_text(encoding="utf-8").split(f"private static final String {name} =", 1)[1]
    result = []
    for line in source.splitlines():
        part = re.fullmatch(r'\s*\+?\s*(".*")(;?)\s*', line)
        if part:
            result.append(json.loads(part[1]))
            if part[2]:
                return "".join(result)
        else:
            assert not line.strip() or line.strip().startswith("//"), line
    raise AssertionError(name)


@pytest.fixture(scope="module")
def cart_page():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch(headless=True)
        except pw.Error:
            try:
                browser = driver.chromium.launch(headless=True, channel="chrome")
            except pw.Error as exc:
                pytest.skip(f"Для проверки страницы корзины нужен Chromium или Chrome ({exc})")
        try:
            yield browser.new_page(viewport={"width": 360, "height": 734})
        finally:
            browser.close()


def read(page, html: str):
    page.set_content(html)
    result = json.loads(page.evaluate(script("READ_JS")))
    assert "error" not in result, result
    return [(v["kind"], v["amount"]) for v in result["totals"]]


def seen(page, names, html):
    page.set_content(html)
    args = json.dumps({"names": names, "gone": "нет в наличии"}, ensure_ascii=False)
    result = json.loads(page.evaluate(script("CART_GONE_JS").replace("%s", args)))
    assert "error" not in result, result
    return result


def test_separate_products_fees_and_payable_amount(cart_page):
    rows = read(cart_page, """
        <p>Сумма сборки 50 ₽</p><p>Сумма товаров 1 000 ₽</p>
        <p>Сумма доставки 100 ₽</p><p>Итого 1 150 ₽</p>""")
    assert rows == [("service", 50), ("goods", 1000), ("delivery", 100), ("total", 1150)]
    report = {"page_totals": [{"kind": kind, "amount": amount} for kind, amount in rows]}
    assert phonecart.total_of(report) == 1150


def test_split_labels_and_discount_are_not_total(cart_page):
    rows = read(cart_page, """
        <div><span>Сумма</span> <span>сборки</span> <span>20 ₽</span></div>
        <p>Сумма скидки 100 ₽</p><p>Всего товаров 900 ₽</p>
        <div><span>К оплате</span><strong>920 ₽</strong></div>""")
    assert [v for k, v in rows if k == "total"] == [920]
    assert ("service", 20) in rows
    assert ("discount", 100) in rows


def test_only_component_on_screen_is_not_total(cart_page):
    for text in ("Сумма сборки 50 ₽", "Сумма товаров 300 ₽", "Всего скидок 200 ₽",
                 "Общая сумма скидки 50 ₽", "Сумма бонусов 20 ₽", "Сумма доставки 90 ₽"):
        assert not any(k == "total" for k, _ in read(cart_page, f"<div>{text}</div>")), text


def test_regular_total_labels_and_checkout_button(cart_page):
    for text in ("Сумма", "Сумма заказа", "Общая сумма", "Всего", "Итого", "Сумма к оплате",
                 "К оформлению", "Перейти к оформлению", "Итого к оплате"):
        rows = read(cart_page, f"<button>{text} 1 600,40 ₽</button>")
        assert rows == [("total", 1600.4)], text


def test_total_follows_price_in_checkout_button(cart_page):
    rows = read(cart_page, """<button>826,35 ₽ <span>Доставка сегодня</span>
        <span>Оформить заказ</span></button>""")
    assert [v for k, v in rows if k == "total"] == [826.35]


def test_generic_sum_before_amount_due(cart_page):
    rows = read(cart_page, "<p>Сумма 900 ₽</p><p>Доставка 50 ₽</p><p>К оплате 950 ₽</p>")
    assert [v for k, v in rows if k == "total"] == [950]


def test_two_fat_contents_are_two_different_products(cart_page):
    names = ["Молоко 2,5%", "Молоко 3,2%"]
    assert seen(cart_page, names, "<p>Молоко 2.5 %</p>")["seen"] == [0]
    assert seen(cart_page, names, "<p>Молоко 2,5%</p><p>Молоко 3,2%</p>")["seen"] == [0, 1]
    assert seen(cart_page, names, "<p>Молоко</p>")["seen"] == []


def test_other_weight_and_unavailable_product(cart_page):
    names = ["Сыр российский 200 г", "Сыр российский 400 г"]
    assert seen(cart_page, names, "<p>Сыр российский 400 г</p>")["seen"] == [1]
    matched = seen(cart_page, names, """
        <div class="row">Сыр российский 200 г <span>Нет в наличии</span></div>
        <div class="row">Сыр российский 400 г</div>""")
    assert matched["gone"] == [0]
    assert matched["seen"] == [0, 1]


def test_one_name_cannot_confirm_two_skus(cart_page):
    assert seen(cart_page, ["Молоко", "Молоко 3%"], "<p>Молоко 3%</p>")["seen"] == [1]
    assert seen(cart_page, ["Кефир", "Кефир"], "<p>Кефир</p>")["seen"] == []


def test_distinct_items_allow_shortened_names_and_transliteration(cart_page):
    names = ["Овсянка крупа высший сорт 400 г", "shokolad alenka molochnyy 75g"]
    assert seen(cart_page, names, "<p>Овсянка высший сорт</p><p>Шоколад Алёнка молочный 75 г</p>")["seen"] == [0, 1]


def test_read_piece_count_only_for_a_unique_product_row(cart_page):
    names = ["Йогурт 200 г", "Яйца 10 шт.", "Сыр 0,7 кг"]
    result = seen(cart_page, names, '''
        <p>Йогурт 200 г<br>3 шт. · 270 ₽</p>
        <p>Яйца 10 шт.<br>1 шт.</p>
        <p>Сыр 0,7 кг<br>0,7 кг · 525 ₽</p>''')
    assert result["pieces"] == {"0": 3, "1": 1}
    unclear = seen(cart_page, names, '''
        <p>Йогурт 200 г<br>3 шт.</p><p>Йогурт 200 г<br>2 шт.</p>
        <p>Яйца 10 шт.<br>10 шт. в упаковке</p>''')
    assert unclear["pieces"] == {}
