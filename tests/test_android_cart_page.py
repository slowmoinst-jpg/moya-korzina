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


@pytest.mark.parametrize("html, expected", [
    ("<header><button>Войти</button></header>", "out"),
    ("<main><button>Войти</button></main>", "out"),
    ("<main>Мои заказы<button>Войти</button></main>", "out"),
    ("<main>Каталог<button aria-label='Войти'></button></main>", "out"),
    ("<div>Авторизация X5ID</div><input type=tel>", "form"),
    ("<div>Подтвердите вход</div><input autocomplete=one-time-code>", "form"),
    ("<div>Подтвердите, что вы не робот</div>", "check"),
    ("<header>Мой профиль</header><button>Выйти</button>", "in"),
    ("<header>Мой профиль</header><label>Телефон получателя<input type=tel></label>", "in"),
    ("<header>Мой профиль</header><input placeholder='Промокод'>", "in"),
    ("<main>Корзина<input placeholder='Промокод'></main>", "in"),
    ("<main>Доставка<label>Телефон получателя<input type=tel></label></main>", "in"),
    ("<main>Оформление заказа<input type=tel placeholder='Номер телефона'></main>", "in"),
    ("<main>Введите номер телефона<input type=tel></main>", "form"),
    ("<main>Мой профиль<input type=password autocomplete=current-password></main>", "form"),
    ("<header>Мой профиль</header><button hidden>Войти</button>", "in"),
    ("<header>Мой профиль</header><div>Авторизация X5 ID</div><input type=tel>", "form"),
])
def test_pyat_login_uses_the_visible_shop_page_before_old_account_data(cart_page, html, expected):
    # Воспроизводим тот же скрипт, который приложение передаёт WebView.
    source = MAIN.read_text(encoding="utf-8").split("private static String loginStateJs(", 1)[1]
    expression = source.split("return ", 1)[1].split("JSONObject.quote(chain)", 1)[0]
    js = "".join(json.loads(m) for m in re.findall(r'"(?:[^"\\]|\\.)*"', expression))
    js += '"pyaterochka")'
    cart_page.set_content(html)
    for saved in [
        {"server_token": "old"},
        {"LoyaltyStore.loyaltyData": '{"cardNo":"old"}'},
        {"cart-store": '{"order":{"user":{"card":"old"}}}'},
    ]:
        result = cart_page.evaluate(
            "saved => {const localStorage = {getItem: k => saved[k] || null}; return " + js + "}", saved,
        )
        assert result == expected


def test_cart_write_after_many_cart_reads_reaches_android_once(cart_page):
    events = ["GET /webgate/v1/carts/lite 200"] * 11 + ["PUT /webgate/v1/carts/lite 204"]
    cart_page.evaluate("events => { window.__kzCalls = events; }", events)
    assert json.loads(cart_page.evaluate(script("CALLS_JS")))["calls"] == events
    assert json.loads(cart_page.evaluate(script("CALLS_JS")))["calls"] == []


def test_cart_watch_keeps_write_when_reads_fill_the_buffer(cart_page):
    page = cart_page.context.browser.new_page()
    try:
        page.evaluate("() => { window.fetch = async () => ({status: 200, clone: () => ({text: async () => '{}'})}); }")
        page.evaluate(script("WATCH_JS").replace("%s", '["shop.test"],[]'))
        page.evaluate("""async () => {
            const url = 'https://shop.test/webgate/v1/carts/lite';
            for (let i = 0; i < 60; i++) await fetch(url);
            await fetch(url, {method: 'PUT'});
            for (let i = 0; i < 60; i++) await fetch(url);
        }""")
        assert page.evaluate("window.__kzCalls.length") == 40
        events = json.loads(page.evaluate(script("CALLS_JS")))["calls"]
        assert len(events) == 40
        assert events.count("PUT /webgate/v1/carts/lite 200") == 1
    finally:
        page.close()


def test_magnit_login_form_is_detected_without_dialog_or_touching_the_input(cart_page):
    cart_page.set_content('''
        <div>Скидка 35% на первый заказ От 1000₽ по промокоду БЕРИ35</div>
        <section style="position:fixed;top:80px;left:10px;background:white">
          <h2>Вход и регистрация</h2><p>Нужен только номер телефона</p>
          <input type="text" inputmode="tel" value="already entered">
          <button onclick="window.tapped=true">Далее</button>
        </section>
    ''')
    assert cart_page.evaluate(script("STORE_LOGIN_FORM_JS").replace("%s", "false")) is True
    assert cart_page.locator("input").input_value() == "already entered"
    assert cart_page.evaluate("window.tapped || false") is False


def test_magnit_login_hint_can_share_a_short_visible_block(cart_page):
    cart_page.set_content('''<h2>Вход и регистрация</h2>
        <div>Нужен только номер телефона <span>Для входа в аккаунт</span></div>
        <input type="text" inputmode="tel">''')
    assert cart_page.evaluate(script("STORE_LOGIN_FORM_JS").replace("%s", "false")) is True


def test_magnit_login_uses_default_text_type_on_the_live_mobile_form(cart_page):
    cart_page.set_content('''<div>Вход и регистрация</div><span>Нужен только номер телефона</span>
        <input inputmode="tel" autocomplete="tel">''')
    assert cart_page.locator("input").get_attribute("type") is None
    assert cart_page.evaluate(script("STORE_LOGIN_FORM_JS").replace("%s", "false")) is True


@pytest.mark.parametrize("html", [
    '<h2>Вход и регистрация</h2><p>Нужен только номер телефона</p><input type="password" inputmode="tel">',
    '<h2>Вход и регистрация</h2><p>Нужен только номер телефона</p>',
    '<h2>Вход и регистрация</h2><input type="text" inputmode="tel">',
    '<p>Нужен только номер телефона</p><input type="text" inputmode="tel">',
    '<h2>Вход и регистрация</h2><p>Нужен только номер телефона</p><input type="text" inputmode="email">',
    '<h2>Вход и регистрация</h2><p>Нужен только номер телефона</p><input type="text" inputmode="tel" style="display:none">',
    '<h2 style="display:none">Вход и регистрация</h2><p>Нужен только номер телефона</p><input type="text" inputmode="tel">',
    '<div aria-hidden="true"><h2>Вход и регистрация</h2><p>Нужен только номер телефона</p><input type="text" inputmode="tel"></div>',
    '<div style="position:absolute;top:2000px"><h2>Вход и регистрация</h2><p>Нужен только номер телефона</p><input type="text" inputmode="tel"></div>',
    '<p>Скидка 35% на первый заказ от 1000₽ по промокоду БЕРИ35</p><input type="text" inputmode="tel">',
])
def test_magnit_login_form_requires_all_visible_signals(cart_page, html):
    cart_page.set_content(html)
    assert cart_page.evaluate(script("STORE_LOGIN_FORM_JS").replace("%s", "false")) is False


def test_metro_redirect_to_cart_login_requires_a_visible_form_and_the_right_store(cart_page):
    page = cart_page.context.browser.new_page(viewport={"width": 360, "height": 734})
    try:
        page.route("**/*", lambda r: r.fulfill(content_type="text/html; charset=utf-8", body="""
            <p>Добро пожаловать</p>
            <input type="text" inputmode="tel" oninput="window.typed=true">
            <button onclick="window.sent=true"><span>Подтвердить номер</span></button>
        """))
        login = script("STORE_LOGIN_FORM_JS").replace("%s", "true")
        for url, expected in (
            ("https://other.example/cart/marketplace", False),
            ("https://online.metro-cc.ru/products/moloko", False),
            ("https://online.metro-cc.ru/cart", True),
            ("https://online.metro-cc.ru/cart/marketplace", True),
        ):
            page.goto(url)
            assert page.evaluate(login) is expected
            assert not page.evaluate("!!(window.typed || window.sent)")
        assert not page.evaluate(script("STORE_LOGIN_FORM_JS").replace("%s", "false"))
        # Когда клавиатура открыта, кнопка может оказаться ниже экрана.
        page.locator("button").evaluate("e=>e.style.cssText='position:absolute;top:860px'")
        assert page.evaluate(login)
        page.locator("button").evaluate("e=>e.hidden=true")
        assert not page.evaluate(login)
        page.set_content("""<div role="dialog"><p>Добро пожаловать</p>
             <input type="text" inputmode="tel"></div>
             <button>Подтвердить номер</button>""")
        assert not page.evaluate(login)
        page.goto("https://online.metro-cc.ru/products/moloko")
        page.set_content('<div>Магазин: Москва</div><button data-korzina-add="1">В корзину</button>')
        coords = script("COORDS_JS")
        assert json.loads(page.evaluate(coords)) == {"found": False, "methodPending": True}
        for mode in ("Самовывоз", "Доставка"):
            page.locator("div").evaluate("(e,mode)=>e.textContent=mode+': Москва'", mode)
            assert json.loads(page.evaluate(coords))["found"]
    finally:
        page.close()


@pytest.mark.parametrize("caption", [
    "Хорошо", "Согласен", "Разрешить", "Принять все", "Соглашаюсь", "Allow all",
])
def test_cookie_notice_does_not_authorize_a_choice(cart_page, caption):
    cart_page.set_content(f"""
        <script>window.taps = 0</script>
        <div onclick="taps++"><p>Сайт использует файлы cookie</p>
            <button>{caption}</button><button>Настроить</button>
        </div>
    """)
    assert cart_page.evaluate(script("CONSENT_JS"))
    assert cart_page.evaluate("taps") == 0
    cart_page.set_content("""
        <button onclick="window.sent=true">Хорошо</button>
        <a title="Принять" onclick="window.sent=true">Подтвердить заказ</a>
    """)
    assert not cart_page.evaluate(script("CONSENT_JS"))
    assert not cart_page.evaluate("!!window.sent")


def test_taps_do_not_hit_a_consent_box_or_an_unrelated_discount(cart_page):
    cart_page.set_content("""
       <button data-korzina-add="1" style="width:180px;height:60px">
         <span>В корзину</span>
       </button>
       <div id="notice" style="position:fixed; inset:0;z-index:5;background:white">
          <a href="/policy">Условия использования</a><button>Согласен</button>
       </div>
    """)
    def coords():
        return json.loads(cart_page.evaluate(script("COORDS_JS")))
    assert coords() == {"found": False, "covered": True}
    cart_page.locator("#notice").evaluate("e=>e.className='cookie-block__info'")
    assert coords() == {"found": False, "covered": True, "cookie": True}
    cart_page.locator("#notice").evaluate("e=>e.remove()")
    assert coords()["found"]
    cart_page.locator("button").evaluate("e=>e.disabled=true")
    assert not coords()["found"]
    cart_page.locator("button").evaluate("e=>e.remove()")
    assert not coords()["found"]


def magnit_login_stop_harness() -> str:
    # Выполняем именно методы приложения с небольшими заменами Android и JSON.
    from test_android_profile_isolation import method

    source = MAIN.read_text(encoding="utf-8")
    stop = method(source, "private void pauseForMagnitLogin(")
    pause = method(source, "private void pauseForStoreAction(")
    run_size = method(source, "private static int runSize(")
    run_at = method(source, "private static int runAt(")
    metro_state = method(source, "private static String withMetroCartLogin(")
    metro_pause = method(source, "private boolean pauseIfMetroLogin(")
    check = method(source, "private void checkMagnitLoginForm(")
    written = method(source, "private static boolean magnitCartWritten(")
    partial = method(source, "private static JSONArray confirmedBeforePause(")
    finish = method(source, "private void lineDone(final CartRun r, boolean ok, String why, JSONArray calls, boolean taken)")
    return f'''import java.util.*;
import java.util.function.Consumer;
public class MainActivity {{
  static final String STORE_LOGIN_FORM_JS = "form detector %s";
  enum Sign {{ ACT }}
  static class JSONObject {{ boolean ok; JSONObject(boolean ok) {{ this.ok=ok; }}
    String optString(String key,String fallback) {{ return ok ? "Молоко" : "Сыр"; }}
    boolean optBoolean(String key) {{ return ok; }} }}
  static class JSONArray {{ List<Object> values=new ArrayList<>();
    int length() {{ return values.size(); }}
    String optString(int n,String fallback) {{ return (String)values.get(n); }}
    void put(String s) {{ values.add(s); }}
    JSONObject optJSONObject(int n) {{ return (JSONObject)values.get(n); }} }}
  static class View {{ String result="true", url="https://magnit.ru/"; int checks;
    String getUrl() {{ return url; }}
    void evaluateJavascript(String js, Consumer<String> done) {{ checks++; done.accept(result); }} }}
  static class Button {{ String text="Стоп"; void setText(String text) {{ this.text=text; }} }}
  static class CartRun {{ Object slot; String code="magnit", cartFrom; int chain; boolean stopped;
    String how="tap"; int put=1, manualSize, at;
    View view=new View(); JSONArray items=new JSONArray(), lines=new JSONArray(); }}
  CartRun cartRun; int currentChain=0, sent, fallback, storeActionPage=-1, checkoutPage=3; boolean buttons;
  String share="", message="", accessible="", event=""; Sign sign;
  final Map<String, CartRun> endingManual=new HashMap<>();
  int recorded;
  void recordLine(CartRun r,boolean ok,String why,JSONArray calls,boolean taken) {{ recorded++; }}
  Button cartBtn=new Button();
  boolean alive(CartRun r) {{ return r != null && !r.stopped && cartRun==r; }}
  boolean isHostOf(int chain, String url) {{ return url.startsWith("https://magnit.ru/"); }}
  void setChainButtons(boolean enabled) {{ buttons=enabled; }}
  void say(Sign s, String n, String m, String a) {{ sign=s; share=n; message=m; accessible=a; }}
  void sendEnd(CartRun r, String state, String note) {{ sent++; event=r.code+":"+state; }}
  {stop}
  {pause}
  {run_size}
  {run_at}
  {check}
  {metro_state}
  {metro_pause}
  {written}
  {partial}
  {finish}
  static void ok(boolean condition) {{ if (!condition) throw new AssertionError(); }}
  public static void main(String[] args) {{
    MainActivity a=new MainActivity(); CartRun r=new CartRun(); a.cartRun=r;
    for(int i=0;i<5;i++) r.lines.values.add(new JSONObject(false));
    r.items.values.add(new JSONObject(true)); r.items.values.add(new JSONObject(false));
    r.items.values.add(new JSONObject(true));
    a.checkMagnitLoginForm(r, () -> a.fallback++);
    ok(r.stopped && a.cartRun==null && a.buttons && "Собрать".equals(a.cartBtn.text));
    ok("2/5".equals(a.share) && a.accessible.contains("Подтверждено 2 из 5"));
    ok(a.message.contains("Войдите") && a.message.contains("Собрать"));
    ok(r.items.length()==3 && a.sent==1 && "magnit:login".equals(a.event));
    ok(a.endingManual.get("magnit")==r && confirmedBeforePause(r).length()==2);
    ok(confirmedBeforePause(r).optString(0,"").equals("Молоко"));
    ok(r.view.checks==1 && a.fallback==0);
    // Магазин принял 2 позиции, одна осталась для поиска, ещё две пропущены.
    MainActivity b=new MainActivity(); CartRun tail=new CartRun(); tail.manualSize=5; b.cartRun=tail;
    tail.lines.values.add(new JSONObject(false));
    tail.items.values.add(new JSONObject(true)); tail.items.values.add(new JSONObject(true));
    ok(runSize(tail)==5 && runAt(tail)==2);
    b.pauseForStoreAction(tail,"login","Войдите","Проверьте корзину");
    ok("2/5".equals(b.share) && b.accessible.contains("Подтверждено 2 из 5"));
    // Чужая сеть и фоновое окно не затрагиваются, обработка идёт прежним путём.
    CartRun other=new CartRun(); other.code="lenta"; a.cartRun=other;
    a.checkMagnitLoginForm(other, () -> a.fallback++);
    ok(!other.stopped && other.view.checks==0 && a.fallback==1 && a.sent==1);
    CartRun background=new CartRun(); background.slot=new Object(); a.cartRun=background;
    a.checkMagnitLoginForm(background, () -> a.fallback++);
    ok(!background.stopped && background.view.checks==0 && a.fallback==2 && a.sent==1);
    CartRun wrongHost=new CartRun(); wrongHost.view.url="https://other.example/"; a.cartRun=wrongHost;
    a.checkMagnitLoginForm(wrongHost, () -> a.fallback++);
    ok(!wrongHost.stopped && wrongHost.view.checks==0 && a.fallback==3 && a.sent==1);
    CartRun noForm=new CartRun(); noForm.view.result="false"; a.cartRun=noForm;
    a.checkMagnitLoginForm(noForm, () -> a.fallback++);
    ok(!noForm.stopped && noForm.view.checks==1 && a.fallback==4 && a.sent==1);
    CartRun covered=new CartRun(); covered.code="dixy"; a.cartRun=covered;
    covered.lines.values.add(new JSONObject(false));
    a.pauseForStoreAction(covered,"failed","Закройте окно","Кнопка закрыта");
    ok(covered.stopped && a.cartRun==null && "0/1".equals(a.share));
    ok(covered.items.length()==0 && "dixy:failed".equals(a.event));
    CartRun metro=new CartRun(); metro.code="metro"; a.cartRun=metro;
    ok("state".equals(withMetroCartLogin(metro, "state")));
    metro.cartFrom="/products/milk";
    ok(withMetroCartLogin(metro, "state").contains("requiresLogin"));
    ok(!a.pauseIfMetroLogin(metro, new JSONObject(false)));
    ok(a.pauseIfMetroLogin(metro, new JSONObject(true)));
    ok(metro.stopped && a.cartRun==null && "metro:login".equals(a.event));
    metro.items.values.add(new JSONObject(true));
    ok(confirmedBeforePause(metro).length()==0);
    ok(a.share.isEmpty() && a.message.contains("METRO") && !a.accessible.contains("Подтверждено"));
    ok(a.storeActionPage==a.checkoutPage);
    JSONArray calls=new JSONArray();
    for (String ev : new String[] {{"GET /webgate/v1/carts/lite 200","PUT /webgate/v1/carts/lite 401",
         "POST /webgate/v1/checkout/preview 200","PUT /webgate/v1/carts/lite 302"}}) calls.put(ev);
    ok(!magnitCartWritten(calls));
    calls.put("PUT /webgate/v1/carts/lite 200");
    ok(magnitCartWritten(calls));
    CartRun late=new CartRun(); a.cartRun=late;
    a.lineDone(late,true,"",calls,true);
    ok(late.stopped && a.recorded==0 && "magnit:login".equals(a.event));
    a.cartRun=noForm;
    a.lineDone(noForm,true,"",calls,true);
    ok(!noForm.stopped && a.recorded==1);
  }}
}}'''


def test_magnit_login_stop_keeps_confirmed_lines_and_other_runs(tmp_path):
    from test_android_profile_isolation import run_java

    run_java(tmp_path, magnit_login_stop_harness())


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


def test_first_order_ads_are_not_cart_totals(cart_page):
    html = '''
      <div><span>Скидка 35%</span><span> на первый заказ От 1000₽</span><span> по промокоду БЕРИ35</span></div>
      <div><span>на 1-ый заказ от 1500 ₽</span><span> только в доставке</span></div>
      <div><span>Скидка на первый заказ</span><span> −200 ₽</span></div>
      <p>Минимальный заказ 1 500 ₽</p>
      <p>Доставка 99 ₽</p>
      <p>Итого 1 399 ₽</p>
    '''
    rows = read(cart_page, html)
    # Без фильтра оба порога раньше попадали в результат как скидка и доставка.
    cart_page.set_content(html)
    unfiltered = json.loads(cart_page.evaluate(script("READ_JS").replace(
        "||((k==='discount'||k==='delivery')&&firstOrderAd(text))", "")))
    assert ("discount", 1000) in [(v["kind"], v["amount"]) for v in unfiltered["totals"]]
    assert ("delivery", 1500) in [(v["kind"], v["amount"]) for v in unfiltered["totals"]]
    assert ("discount", 200) in rows
    assert ("min", 1500) in rows
    assert ("delivery", 99) in rows
    assert ("total", 1399) in rows
    assert ("discount", 1000) not in rows
    assert ("delivery", 1500) not in rows


def test_promo_threshold_is_not_a_discount_when_heading_is_separate(cart_page):
    rows = read(cart_page, '''
      <div>Скидка 35% на первый заказ</div>
      <div>От 1000₽ по промокоду БЕРИ35</div>
      <div>По промокоду −100 ₽</div>
      <div>Итого 900 ₽</div>
    ''')
    assert ("discount", 1000) not in rows
    assert ("discount", 100) in rows
    assert ("total", 900) in rows


@pytest.mark.parametrize("minus", ["-", "−", "–"])
def test_first_order_applied_discount_keeps_its_negative_amount(cart_page, minus):
    rows = read(cart_page, f'<div><span>Скидка на первый заказ</span><span> {minus}200 ₽</span></div>')
    assert ("discount", 200) in rows


def test_first_order_minimum_and_delivery_are_kept(cart_page):
    rows = read(cart_page, '''
      <p>Минимальный для первого заказа 1 500 ₽</p>
      <p>Доставка на первый заказ от 199 ₽</p><p>Итого 999 ₽</p>
    ''')
    assert ("min", 1500) in rows
    assert ("delivery", 199) in rows
    assert ("total", 999) in rows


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
