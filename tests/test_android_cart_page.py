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
        part = re.fullmatch(r'\s*\+?\s*(".*")(;?)\s*\+?\s*', line)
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


def login_script(chain: str, manual: bool = False) -> str:
    source = MAIN.read_text(encoding="utf-8").split("private static String loginStateJs(", 1)[1]
    expression = source.split("return ", 1)[1].split("JSONObject.quote(chain)", 1)[0]
    js = "".join(json.loads(m) for m in re.findall(r'"(?:[^"\\]|\\.)*"', expression))
    state = js + json.dumps(chain) + ")"
    if chain == "magnit":
        asset = (MAIN.parents[4] / "assets/cartapi.js").read_text(encoding="utf-8")
        return "(function(manual){" + asset + "\nreturn " + state + ";})(" + json.dumps(manual) + ")"
    return state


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
    js = login_script("pyaterochka")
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


@pytest.mark.parametrize("authorized, expected", [
    (True, "in"), (False, "out"), ("false", "out"), (None, "out"),
])
def test_magnit_login_waits_for_the_store_not_the_public_loyalty_banner(cart_page, authorized, expected):
    # На гостевой главной сначала рисуется маркетинговая надпись и лишь потом «Войти».
    cart_page.set_content("<header>Карта Магнит Плюс</header><main>Мои заказы</main>")
    result = cart_page.evaluate("""async authorized => {
        const location={origin:"https://magnit.ru", hostname:"magnit.ru"};
        const window={}, localStorage={getItem: () => 'old'};
        const calls=[];
        let release;
        const fetch=(path,o) => {
            calls.push([path,o.method]);
            return new Promise(resolve => { release=()=>resolve({ok:true,json:async()=>({authorized})}); });
        };
        const run=()=>""" + login_script("magnit") + """;
        const a=run(), b=run();
        if (release) release();
        await new Promise(resolve=>setTimeout(resolve,0));
        return [a,b,run(),calls];
    }""", authorized)
    assert result[:2] == ["loading", "loading"]
    assert result[2:] == [expected, [["/_auth/refresh", "POST"]]]


@pytest.mark.parametrize("origin, html, expected", [
    ("https://magnit.ru", "<input type=tel><button>Войти</button>", "form"),
    ("https://id.magnit.ru", "<h1>Вход в личный кабинет</h1>", "unconfirmed"),
])
def test_magnit_login_will_not_reuse_the_last_success_on_a_form_or_another_host(
        cart_page, origin, html, expected):
    cart_page.set_content(html)
    result = cart_page.evaluate("""origin => {
        const location=new URL(origin), localStorage={getItem: ()=>'old'};
        const window={__kzMagnitLogin:{until:Date.now()+4000,state:'in'}};
        const fetch=()=>{throw Error('Unexpected refresh')};
        return """ + login_script("magnit") + "}", origin)
    assert result == expected


@pytest.mark.parametrize("status,expected", [
    (401, "out"), (403, "limited"), (429, "limited"), (503, "unconfirmed"), (0, "unconfirmed"),
])
def test_magnit_login_errors_do_not_start_a_request_at_every_tick(cart_page, status, expected):
    cart_page.set_content("<main>Мои заказы</main>")
    checks = cart_page.evaluate("""async status => {
        const location=new URL('https://magnit.ru/'),window={};
        const localStorage={getItem:()=>null};
        let calls=0;
        const fetch=async()=>{calls++;if(!status)throw Error('offline');return {ok:false,status};};
        const run=()=>""" + login_script("magnit") + """;
        const first=run();
        await new Promise(resolve=>setTimeout(resolve,0));
        return [first,run(),run(),calls];
    }""", status)
    assert checks == ["loading", expected, expected, 1]


@pytest.mark.parametrize("field", [
    '<input placeholder="Промокод">',
    '<label>Телефон получателя<input type="tel"></label>',
    '<input type="tel" style="visibility:hidden">',
    '<div style="opacity:0"><input type="tel"></div>',
])
def test_magnit_checks_the_session_despite_non_login_fields(cart_page, field):
    cart_page.set_content("<main>Мой профиль</main>" + field)
    state = cart_page.evaluate("""async () => {
        const location=new URL('https://magnit.ru/'),window={},localStorage={};
        const fetch=async()=>({ok:true,json:async()=>({authorized:true})});
        const run=()=>""" + login_script("magnit") + """;
        const first=run();
        await new Promise(resolve=>setTimeout(resolve,0));
        return [first,run()];
    }""")
    assert state == ["loading", "in"]


@pytest.mark.parametrize("header", ["600", "Tue, 01 Jan 2030 00:10:00 GMT"])
def test_magnit_login_honors_the_store_pause_even_on_a_new_page(cart_page, header):
    cart_page.set_content("<header>Войти</header>")
    checks = cart_page.evaluate("""async retryAfter => {
        const location=new URL('https://magnit.ru/'),localStorage={};
        let window={}, now=Date.parse('Tue, 01 Jan 2030 00:00:00 GMT'), calls=0;
        const fetch=async()=>{calls++;return {ok:false,status:429,headers:{get:()=>retryAfter}};};
        const run=()=>""" + login_script("magnit") + """;
        const clock=Date.now;
        Date.now=()=>now;
        try {
            run();
            await new Promise(resolve=>setTimeout(resolve,0));
            const first=run();
            window={}; now+=599000;
            const second=run();
            now+=2000;
            return [first,second,run(),calls];
        } finally {Date.now=clock;}
    }""", header)
    assert checks == ["limited", "limited", "loading", 2]


def test_magnit_login_discards_a_late_success_after_showing_the_phone_form(cart_page):
    cart_page.set_content("<main>Войти</main>")
    checks = cart_page.evaluate("""async () => {
        const location=new URL('https://magnit.ru/'),window={};
        const localStorage={getItem:()=>null};
        let finish;
        const fetch=()=>new Promise(resolve=>{finish=()=>resolve({ok:true,json:async()=>({authorized:true})});});
        const run=()=>""" + login_script("magnit") + """;
        const first=run();
        document.body.innerHTML='<input inputmode="tel"><button>Войти</button>';
        const second=run();
        finish();
        await new Promise(resolve=>setTimeout(resolve,0));
        document.body.innerHTML='<main>Карта Магнит Плюс</main>';
        return [first,second,run()];
    }""")
    assert checks == ["loading", "form", "loading"]


def test_magnit_manual_login_refreshes_the_guest_result_without_duplicate_posts(cart_page):
    cart_page.set_content("<main>Магнит</main>")
    checks = cart_page.evaluate("""async () => {
        const location=new URL('https://magnit.ru/'),window={},localStorage={};
        let calls=0;
        const fetch=async()=>{calls++;return {ok:true,json:async()=>({authorized:calls===2})};};
        const run=()=>""" + login_script("magnit") + """;
        const manual=()=>""" + login_script("magnit", manual=True) + """;
        run();
        await new Promise(resolve=>setTimeout(resolve,0));
        const a=run(), b=manual(), c=manual();
        await new Promise(resolve=>setTimeout(resolve,0));
        return [a,b,c,run(),calls];
    }""")
    assert checks == ["out", "loading", "loading", "in", 2]


@pytest.mark.parametrize("markup, seconds, expected", [
    ("<main>Профиль</main>", 3600, "in"),
    ("<main>Мой профиль</main>", -60, "out"),
    ("<button>Войти или создать X5ID</button>", 3600, "out"),
    ("<input type=tel><button>Войти</button>", 3600, "form"),
])
def test_perekrestok_login_rejects_expired_or_contradicted_session(cart_page, markup, seconds, expected):
    cart_page.set_content(markup)
    state = cart_page.evaluate("""delta => {
        const exp=Math.floor(Date.now()/1000)+delta;
        const claim=btoa(JSON.stringify({isAnonymous:false,exp}));
        const fake=encodeURIComponent(JSON.stringify({accessToken:'part.'+claim+'.part'}));
        const doc=new Proxy(document,{get(d,key) {
            if(key==='cookie')return 'session='+fake;
            const v=d[key];return typeof v==='function' ? v.bind(d) : v;
        }});
        return (function(document){return """ + login_script("perekrestok") + "})(doc)}", seconds)
    assert state == expected


def tap_login(page, markup: str, host: str = "www.perekrestok.ru"):
    page.set_content(markup)
    return page.evaluate("""host => {
        const location={hostname:host};
        const clicks=[];
        document.addEventListener('click',e=>{
            e.preventDefault();clicks.push(e.target.closest('[id]').id);
        });
        const state=""" + script("LOGIN_TAP_JS") + """;
        return [state,clicks];
    }""", host)


def test_perekrestok_login_opens_x5_instead_of_clicking_the_bottom_navigation(cart_page):
    markup = """
        <main>Вход в личный кабинет
          <button id="x5"><span>Войти или создать X5ID</span></button>
        </main>
        <nav><button id="tab">Войти</button></nav>
    """
    assert tap_login(cart_page, markup) == ["tap", ["x5"]]
    assert tap_login(cart_page, markup, "example.org") == ["tap", ["tab"]]


@pytest.mark.parametrize("markup, state", [
    ("<button id='consent' data-testid='login-consent'>Принимаю условия</button>", "none"),
    ("<button id='send' data-testid='auth-submit'>Получить код</button>", "none"),
    ("<button id='order' data-testid='account'>Оформить заказ</button>", "none"),
    ("<button id='checkout' data-testid='account'><span style='display:inline-block;width:20px;height:20px'></span>Оплатить заказ</button>", "none"),
    ("<form><button id='send'>Войти</button></form>", "none"),
    ("<form><input type=checkbox><button type=button id='send' onclick='void 0'>Войти</button></form>", "none"),
    ("<form id='accept'></form><button form='accept' type=button id='send'>Войти</button>", "none"),
    ("<form><div role=button id='send'>Войти</div></form>", "none"),
    ("<button id='tab'>Войти</button><div style='position:fixed;inset:0'>Принимаю условия</div>", "none"),
    ("<button id='consent'>Согласиться и <span>Войти</span></button>", "none"),
    ("<div id='consent' onclick='void 0'>Согласиться и <span>Войти</span></div>", "none"),
    ("<label id='consent'><input type=checkbox>Принять условия и <span>Войти</span></label>", "none"),
    ("<input type=tel><button id='send'>Войти</button>", "form"),
    ("<input autocomplete=one-time-code><button id='send'>Войти</button>", "form"),
    ("<button id='x5' disabled>Войти или создать X5ID</button>", "none"),
    ("<button id='x5' style='visibility:hidden'>Войти или создать X5ID</button>", "none"),
])
def test_login_tap_avoids_order_consent_and_code_submission(cart_page, markup, state):
    assert tap_login(cart_page, markup) == [state, []]


@pytest.mark.parametrize("markup, state", [
    ("<header>Мой профиль · Мои заказы · Мои бонусы</header>", ""),
    ("<header>Мои заказы</header><button hidden>Выйти</button>", ""),
    ("<header>Мои заказы</header><button>Выйти из каталога</button>", ""),
    ("<header>Мои заказы</header><a href='/login'>Войти</a>", "out"),
    ("<header>Мои заказы</header><button>Выйти из профиля</button>", "in"),
    ("<nav><a href='/logout'>Выйти</a></nav><label>Телефон получателя<input type=tel></label>", "in"),
    ("<button>Выйти</button><input type=tel placeholder='Телефон'>", "form"),
    ("<button>Выйти</button><input autocomplete=one-time-code>", "form"),
    ("<button>Выйти</button>403 Forbidden", "vpn"),
    ("<button>Выйти</button>Проверка браузера", "check"),
])
def test_metro_login_distinguishes_guest_navigation_from_the_account(cart_page, markup, state):
    cart_page.set_content(markup)
    assert cart_page.evaluate(login_script("metro")) == state


def test_login_pages_use_the_fixprice_storefront_and_require_a_positive_login_check():
    source = MAIN.read_text(encoding="utf-8")
    # «Вход» на витрине должен дождаться того же подтверждения, что и плитка в настройках.
    button = source.split("saveLoginBtn.setOnClickListener", 1)[1].split("row.addView(saveLoginBtn", 1)[0]
    assert "watchLoginHere(chainLinesOverride != null)" in button
    assert "saveLogin()" not in button
    assert source.count("saveLogin();") == 1
    assert "saveLogin();" in source.split("private void loginFound()", 1)[1].split("\n    }", 1)[0]
    assert '"https://fix-price.com/"' in source
    assert 'https://fix-price.com/personal/' not in source
    check = source.split("private void checkLoginOnce(", 1)[1].split("private void loginFound()", 1)[0]
    assert 'hasLoginCookie(' not in check
    assert '"in".equals(state)' in check
    assert check.index('"loading".equals(state)') < check.index('else if (manual)')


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
  static class Button {{ String text="Стоп"; void setText(String text) {{ this.text=text; }}
    void setContentDescription(String text) {{}} }}
  boolean reviewingStoreCart() {{ return false; }}
  {method(source, "private void labelCartAction(")}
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


def test_cart_review_depends_on_the_actual_page_and_the_original_link(tmp_path):
    from test_android_profile_isolation import method, run_java

    source = MAIN.read_text(encoding="utf-8")
    run_java(tmp_path, f'''import java.net.URL;
public class MainActivity {{
  static final String[][] CHAINS = {{{{"", "pyaterochka", "https://5ka.ru/"}},
                       {{"", "perekrestok", "https://www.perekrestok.ru/"}},
                       {{"", "magnit", "https://magnit.ru/"}}, {{"", "metro", "https://online.metro-cc.ru/"}},
                       {{"", "dixy", "https://dixy.ru/"}}, {{"", "lenta", "https://lenta.com/"}}}};
  int currentChain;
  boolean loginMode;
  String pageUrl, checkoutStartUrl;
  Object cartRun;
  static class Button {{
    String text, hint;
    void setText(String t) {{ text=t; }}
    void setContentDescription(String h) {{ hint=h; }}
  }}
  Button cartBtn = new Button();
  {method(source, "private static String pathOf(")}
  {method(source, "private static String trimSlash(")}
  {method(source, "private boolean reviewCartUrl(")}
  {method(source, "private boolean reviewingStoreCart(")}
  {method(source, "private static String checkoutUrl(")}
  {method(source, "private String externalCartUrl(")}
  {method(source, "private void labelCartAction(")}
  void check(boolean expected) {{
    labelCartAction();
    if (!(expected ? "Обновить" : "Собрать").equals(cartBtn.text)
        || expected != (cartBtn.hint != null)) throw new AssertionError(pageUrl);
  }}
  public static void main(String[] args) {{
    MainActivity a = new MainActivity();
    String[] carts = {{"https://5ka.ru/cart", "https://www.perekrestok.ru/cart",
                      "https://magnit.ru/ecom/cart", "https://online.metro-cc.ru/cart/marketplace"}};
    for (int i=0; i<carts.length; i++) {{
      a.currentChain=i;
      String home = carts[i].substring(0, carts[i].indexOf("/", 8)+1);
      a.checkoutStartUrl=null;
      a.pageUrl=home;
      a.check(false);
      a.pageUrl=carts[i]+"/?from=menu";
      a.check(true);
      if (a.externalCartUrl() != null) throw new AssertionError();
      a.checkoutStartUrl=home;
      a.check(true);
      if (!checkoutUrl(i).equals(a.externalCartUrl())) throw new AssertionError();
      a.loginMode=true; a.check(false); a.loginMode=false;
      a.cartRun=new Object(); a.check(false); a.cartRun=null;
      a.pageUrl=carts[i]+"/checkout"; a.check(false);
      a.pageUrl=carts[(i+1)%carts.length]; a.check(false);
      a.pageUrl=carts[i].replace(".ru/",".ru.example.com/"); a.check(false);
      if (!home.equals(a.externalCartUrl())) throw new AssertionError();
      a.pageUrl=carts[i].replace("https:", "http:"); a.check(false);
      a.checkoutStartUrl=carts[i]+"?from=app";
      a.pageUrl=home+"verify"; a.check(true);
      if (!a.checkoutStartUrl.equals(a.externalCartUrl())) throw new AssertionError();
    }}
    a.currentChain=4; a.checkoutStartUrl=a.pageUrl="https://dixy.ru/"; a.check(false);
    a.currentChain=5; a.checkoutStartUrl="https://lenta.com/cart?share=test";
    a.pageUrl="https://example.org/login"; a.check(false);
    if (!a.checkoutStartUrl.equals(a.externalCartUrl())) throw new AssertionError();
    a.currentChain=-1; a.check(false);
    if (a.externalCartUrl() != null) throw new AssertionError();
  }}
}}''')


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
