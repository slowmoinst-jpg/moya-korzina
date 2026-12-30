"""Проверка перехода к корзине без магазина и без записи в него."""
from pathlib import Path
import shutil
import subprocess

import pytest

pw = pytest.importorskip("playwright.sync_api")
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def checkout_script():
    node = shutil.which("node")
    esbuild = ROOT / "node_modules" / "esbuild" / "bin" / "esbuild"
    if not node or not esbuild.exists():
        pytest.skip("Нужны Node.js и зависимости проекта")
    entry = r"""
import React from 'react';
import { createRoot } from 'react-dom/client';
import { CheckoutDialog } from './client/components/CheckoutDialog';

window.calls = [];
window.going = [];
window.soon = [];
window.warningCodes = [];
window.warningSelections = [];
window.completedCodes = [];
window.Korzina = {
  loginForCheckout: () => true,
  busy: () => JSON.stringify({going: window.going, soon: window.soon}),
  orderResults: () => JSON.stringify(window.completedCodes),
  orderWarnings: (selection) => { window.warningSelections.push(JSON.parse(selection)); return JSON.stringify(window.warningCodes); },
  cartReviews: basket => JSON.stringify(basket === 1 ? window.visited : []),
  ordered: (selection) => { window.calls.push({method: 'ordered', selection}); return true; },
  openStore: (code, options) => { window.calls.push({method: 'openStore', code, options: JSON.parse(options)}); return true; },
};
const root = createRoot(document.getElementById('root'));
window.mountCheckout = (mode) => {
  const code = mode === 'link' ? 'lenta' : 'pyaterochka';
  const name = code === 'lenta' ? 'Лента' : 'Пятёрочка';
  const stamp = 'basket-stamp';
  const split = mode === 'split' || mode === 'split-warning' || mode === 'split-legacy';
  const quote = {store_code: code, stamp: mode === 'stale' ? 'old' :
      mode === 'split-warning' || mode === 'split-legacy' ? 'partial-stamp' : stamp,
    basket_id: mode === 'other-basket' ? 2 : 1,
    status: 'ready', available_count: 1, total_count: 1, missing_names: [],
    items_confirmed: mode === 'changed' || mode === 'ready', totals_usable: false,
    has_extra_items: !['link', 'changed', 'ready'].includes(mode),
    expires_at_ms: Date.now() + (mode === 'expired' ? -1000 : 60000),
    cart_link: mode === 'link' ? 'https://lenta.com/basket/?share_id=test' : null};
  const line = {product_id: 1, product_name: 'Молоко', qty: 1, unit: 'pcs', price: 100};
  const part = {store_code: code, store_name: name, lines: [line], subtotal: 100,
    total: 100, discount: 0, delivery: 0};
  const stores = [part];
  const products = [{id: 1, name: 'Молоко', unit: 'pcs'}];
  const connections = {[code]: {connected: mode !== 'login', again: false, mode: 'session'}};
  if (split) {
    products.push({id: 2, name: 'Хлеб', unit: 'pcs'});
    stores.push({...part, store_code: 'magnit', store_name: 'Магнит',
      lines: [{...line, product_id: 2, product_name: 'Хлеб'}]});
    connections.magnit = {connected: true, again: false, mode: 'session'};
  }
  window.going = mode === 'busy' ? [code] : [];
  window.visited = mode === 'changed' || mode === 'changed-extra' ? [code] : [];
  window.warningCodes = mode === 'split-warning' ? [code] : [];
  if (mode === 'split-legacy') delete window.Korzina.orderWarnings;
  const ws = {phone: 'fixture', isDemo: mode === 'demo', address: 'Тестовый адрес',
    basketStamp: stamp, products, prices: {},
    basketItems: {'1': products.map(p => ({basket_id: 1, product_id: p.id, qty: 1}))},
    stores: [{id: 1, code, name, min_order: 0, free_delivery_from: 0}],
    connections, storeQuotes: {[code]: quote}};
  root.render(<CheckoutDialog key={mode} ws={ws} variant={{stores, missing_products: []}} basket={1}
    close={() => {}} login={() => {}} settings={() => {}} refresh={async () => 'read'} />);
};
"""
    built = subprocess.run(
        [node, str(esbuild), "--bundle", "--format=iife", "--platform=browser",
         "--loader=tsx", "--sourcefile=checkout_fixture.tsx"],
        cwd=ROOT, input=entry, text=True, encoding="utf-8", capture_output=True,
        timeout=30, check=True,
    )
    return built.stdout


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as engine:
        try:
            instance = engine.chromium.launch(channel="chrome", headless=True)
        except pw.Error as exc:
            pytest.skip(f"Chrome недоступен: {exc}")
        yield instance
        instance.close()


@pytest.fixture
def page(browser, checkout_script):
    context = browser.new_context()
    context.route("**/*", lambda route: route.abort())
    page = context.new_page()
    page.set_default_timeout(3000)
    page.set_content('<div id="root"></div>')
    page.add_script_tag(content=checkout_script)
    yield page
    context.close()


@pytest.mark.parametrize("mode", ["changed", "changed-extra"])
def test_after_shop_edit_old_report_is_not_proof_and_review_does_not_order(page, mode):
    page.evaluate("mode => window.mountCheckout(mode)", mode)
    page.get_by_text("Корзина магазина могла измениться.", exact=False).wait_for(state="visible")
    assert not page.get_by_text("В отчёте есть все позиции", exact=False).count()
    assert not page.get_by_text("товары сверх списка", exact=False).count()
    page.get_by_role("button", name="Проверить в магазине").click()
    calls = page.evaluate("window.calls")
    assert [call["method"] for call in calls] == ["openStore"]
    assert calls[0]["options"]["ready"] is True


@pytest.mark.parametrize("mode", ["single", "split"])
def test_review_opens_shop_cart_without_ordering(page, mode):
    page.evaluate("mode => window.mountCheckout(mode)", mode)
    page.get_by_text("В корзине магазина есть товары сверх списка.", exact=False).wait_for(state="visible")
    assert page.get_by_text("В корзине магазина есть товары сверх списка.", exact=False).is_visible()
    assert not page.get_by_text("В отчёте есть все позиции", exact=False).count()
    if mode == "split":
        assert page.get_by_role("button", name="Распределить по магазинам").is_visible()
    page.get_by_role("button", name="Проверить в магазине").click()
    calls = page.evaluate("window.calls")
    assert len(calls) == 1 and calls[0]["method"] == "openStore"
    assert calls[0]["code"] == "pyaterochka"
    assert calls[0]["options"]["ready"] is True
    assert calls[0]["options"]["link"] is None
    assert calls[0]["options"]["basket"] == 1
    assert calls[0]["options"]["lines"][0]["product_id"] == 1


def test_unrelated_states_keep_existing_actions(page):
    for mode in ("stale", "expired", "other-basket"):
        page.evaluate("mode => window.mountCheckout(mode)", mode)
        page.get_by_role("button", name="Открыть магазин").wait_for(state="visible")
        assert not page.get_by_text("товары сверх списка", exact=False).count()
    page.evaluate("window.mountCheckout('demo')")
    page.get_by_text("Это пример покупки.", exact=False).wait_for(state="visible")
    assert page.get_by_text("Это пример покупки.", exact=False).is_visible()
    assert not page.get_by_role("button", name="Проверить в магазине").count()
    page.evaluate("window.mountCheckout('login')")
    page.get_by_role("button", name="Войти в магазин").wait_for(state="visible")
    page.evaluate("window.mountCheckout('link')")
    page.get_by_role("button", name="Открыть корзину").click()
    calls = page.evaluate("window.calls")
    assert len(calls) == 1 and calls[0]["method"] == "openStore"
    assert calls[0]["options"]["link"] == "https://lenta.com/basket/?share_id=test"
    assert calls[0]["options"]["ready"] is False


def test_in_progress_attempt_does_not_offer_review_of_old_report(page):
    page.evaluate("window.mountCheckout('busy')")
    page.get_by_text("Собираем корзину…", exact=True).wait_for(state="visible")
    assert page.get_by_text("Собираем корзину…", exact=True).is_visible()
    assert page.get_by_role("button", name="Открыть магазин").is_disabled()
    assert not page.get_by_role("button", name="Проверить в магазине").count()


def test_saving_a_selection_queues_work_even_with_a_ready_quote(page):
    page.evaluate("""() => {
      window.mountCheckout('ready');
      const save = window.Korzina.ordered;
      window.Korzina.ordered = selection => {
        window.soon = ['pyaterochka'];
        return save(selection);
      };
    }""")
    button = page.get_by_role("button", name="Открыть корзину")
    button.click()
    assert [call["method"] for call in page.evaluate("window.calls")] == ["ordered"]
    message = page.get_by_text("Собираем корзину. Когда магазин ответит, её можно будет открыть.", exact=True)
    message.wait_for(state="visible")
    assert button.is_disabled()
    page.evaluate("() => { window.going = window.soon; window.soon = []; }")
    page.get_by_text("Собираем корзину…", exact=True).wait_for(state="visible")
    page.evaluate("() => { window.completedCodes = window.going; window.going = []; }")
    message.wait_for(state="hidden")
    button.click()
    calls = page.evaluate("window.calls")
    assert [call["method"] for call in calls] == ["ordered", "openStore"]
    assert calls[1]["options"]["ready"] is True


def test_split_warning_uses_current_native_selection_and_review_does_not_reorder(page):
    page.evaluate("window.mountCheckout('split-warning')")
    page.get_by_role("button", name="Распределить по магазинам").click()
    page.get_by_text("В корзине магазина есть товары сверх списка.", exact=False).wait_for(state="visible")
    assert [call["method"] for call in page.evaluate("window.calls")] == ["ordered"]
    selection = page.evaluate("window.warningSelections.at(-1)")
    assert selection["basket"] == 1 and selection["stamp"] == "basket-stamp"
    assert set(selection["stores"]) == {"pyaterochka", "magnit"}
    assert selection["stores"]["pyaterochka"][0]["product_id"] == 1
    assert selection["stores"]["magnit"][0]["product_id"] == 2
    saved = page.evaluate("JSON.parse(window.calls[0].selection)")
    context = saved.pop("context")
    assert saved == selection
    assert context["basket"] == saved["basket"] and context["stamp"] == saved["stamp"]
    assert context["has_fallbacks"] is False
    assert {c["code"] for c in context["chains"] if c["login"] == "in"} == {"pyaterochka", "magnit"}
    page.get_by_role("button", name="Проверить в магазине").click()
    calls = page.evaluate("window.calls")
    assert [call["method"] for call in calls] == ["ordered", "openStore"]
    assert calls[-1]["options"]["ready"] is True
    assert calls[-1]["options"]["link"] is None


def test_split_without_native_warning_keeps_previous_behavior(page):
    page.evaluate("window.mountCheckout('split-legacy')")
    page.get_by_role("button", name="Распределить по магазинам").click()
    page.get_by_role("button", name="Открыть магазин").first.wait_for(state="visible")
    assert not page.get_by_role("button", name="Проверить в магазине").count()
    assert not page.get_by_text("товары сверх списка", exact=False).count()


@pytest.mark.parametrize("finished", ["success", "error"])
def test_waiting_message_clears_after_shop_run_finishes(page, finished):
    page.evaluate("window.mountCheckout('stale')")
    page.get_by_role("button", name="Открыть магазин").wait_for(state="visible")
    # Начало сборки обогнало последний опрос состояния кнопки.
    page.evaluate("""() => {
      window.going = ['pyaterochka'];
      [...document.querySelectorAll('button')].find(b => b.textContent === 'Открыть магазин').click();
    }""")
    notice = page.get_by_text("Собираем корзину. Когда магазин ответит, её можно будет открыть.", exact=True)
    notice.wait_for(state="visible")
    page.evaluate("finished => { window.completedCodes = finished === 'success' ? ['pyaterochka'] : []; window.going = []; }", finished)
    notice.wait_for(state="hidden")
    label = "Открыть корзину" if finished == "success" else "Открыть магазин"
    assert page.get_by_role("button", name=label).is_enabled()
    assert [call["method"] for call in page.evaluate("window.calls")] == ["ordered"]


def test_finishing_a_run_keeps_a_newer_message(page):
    page.evaluate("window.mountCheckout('stale')")
    page.get_by_role("button", name="Открыть магазин").wait_for(state="visible")
    page.evaluate("""() => {
      Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {writeText: async () => {}}});
      window.going = ['pyaterochka'];
      [...document.querySelectorAll('button')].find(b => b.textContent === 'Открыть магазин').click();
    }""")
    page.get_by_text("Собираем корзину. Когда магазин ответит, её можно будет открыть.").wait_for(state="visible")
    page.get_by_role("button", name="Скопировать список").click()
    copied = page.get_by_text("Список скопирован. Добавьте в магазине только недостающие товары.")
    copied.wait_for(state="visible")
    page.evaluate("window.going = []")
    page.wait_for_function("""() => [...document.querySelectorAll('button')]
      .some(b => b.textContent === 'Открыть магазин' && !b.disabled)""")
    assert copied.is_visible()
