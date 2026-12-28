"""Подключение магазина: человек входит в свой аккаунт — и цифры становятся его.

Требование владельца 16.09.2026: «нужно авторизацию сделать, чтобы пользователь в
каждом магазине авторизовался и подгрузились его условия, скидки, акции, кэшбэки, а
потом корзина наша смогла заказаться под его учёткой».

ГЛАВНОЕ РЕШЕНИЕ: ВХОД ПРОИСХОДИТ В БРАУЗЕРЕ ЧЕЛОВЕКА, А НЕ У НАС.

Это не осторожность, это единственное, что работает. Вход в Магнит требует
captchaToken — это видно в его собственном коде, где запрос кода уходит телом
{phoneNumber, captchaToken, aud}. У Пятёрочки и Самоката вход закрыт тем же
ServicePipe, который встречает капчей любой автоматический браузер. То есть
серверного входа не существует НИ У ОДНОЙ сети: капчу за человека не пройти.

Зато у входа в браузере есть три свойства, которых у серверного не было бы:

    ничего чужого мы не храним — ни пароля, ни кода из СМС, ни токена: вход живёт
        в его браузере, как у любого покупателя;
    отобрать доступ он может сам — выйдя из аккаунта в магазине, без нашей помощи;
    цены приходят УЖЕ персональные — сайт показывает вошедшему свою цену по карте,
        свои купоны и свой кэшбэк, и разбирать тут нечего.

ЧТО ХРАНИМ МЫ. Только факт подключения и то, что сборщик прислал: когда был на
связи, какая сеть, что именно оттуда пришло (персональные цены, купоны, карта).
Ни одного секрета. Поэтому «отключить» здесь — это забыть факт, а не отозвать
доступ: доступ человек отзывает в самом магазине, и об этом сказано словами.

ЧТО ПОДКЛЮЧЕНИЕ ДАЁТ В КАЖДОЙ СЕТИ — см. ABILITIES ниже. Список честный: там, где
сеть не отдаёт купоны или не принимает корзину, так и написано, а не обещано.

ПЕРЕНОС КОРЗИНЫ. Подключённая сеть получает наряд (app/cartplan.py): что и сколько
положить. Исполняет его сборщик в браузере — в ТУ САМУЮ корзину, которую человек
видит, войдя в магазин. Кнопку «заказать» нажимает он сам: это его деньги, и
последнее слово должно оставаться за ним.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime

from app import repo

log = logging.getLogger(__name__)

# Что даёт вход в каждую сеть. Пусто — сеть этого не отдаёт, и обещать нечего.
PRICES = "prices"          # персональные цены: цена по карте вместо полочной
COUPONS = "coupons"        # личные купоны и предложения
CASHBACK = "cashback"      # баллы и кэшбэк
CART = "cart"              # корзину можно наполнить прямо в аккаунте
HISTORY = "history"        # история покупок из личного кабинета
# ШЕСТОЕ УМЕНИЕ, И ОНО ЕДИНСТВЕННОЕ НЕ ПРО ЛИЧНОЕ.
#
# Пять умений выше — про кабинет человека: его цена, его купоны, его баллы, его
# корзина, его история. Перекрёсток же не пускает наш сервер к карточке вовсе,
# и оттого у нас 158 361 его название без единой цены (замер 20.09.2026). Человек,
# прошедший в окне проверку «разверните картинку», открывает приложению не свой
# кабинет, а ОБЩУЮ витрину — цены лягут в каталог, одинаковый для всех.
#
# Своим умением, а не приписанным к PRICES, это сделано нарочно: PRICES обещает
# цену ПО КАРТЕ вместо полочной, и написать его здесь значило бы пообещать то,
# чего никто не замерял.
CATALOG = "catalog"        # пропуск на витрину: цены сети попадают в общий каталог

ABILITY_NAMES = {
    PRICES: "персональные цены",
    COUPONS: "личные купоны",
    CASHBACK: "баллы и кэшбэк",
    CART: "наполнение корзины",
    HISTORY: "история покупок",
    CATALOG: "цены сети в каталоге",
}


@dataclass(frozen=True)
class Ability:
    """Что сеть умеет для вошедшего и чем это подтверждено."""

    store_code: str
    gives: tuple[str, ...]
    entry: str                 # с какой страницы человек входит
    note: str = ""


# Проверено разбором самих сетей 16.09.2026. Где не проверено — так и написано.
ABILITIES: dict[str, Ability] = {
    "magnit": Ability(
        "magnit", (PRICES, COUPONS, CASHBACK, CART, HISTORY), "https://magnit.ru/",
        "Вход по телефону с кодом из СМС и капчей — всё на стороне Магнита. "
        "Вошедшему он отдаёт цену по карте, купоны, баллы и свою корзину."),
    # ЧЕТЫРЕ СЕТИ НИЖЕ ПОТЕРЯЛИ CART 19.09.2026, И ПРИЧИНА У ВСЕХ ОДНА — НАША.
    #
    # «Наполнение корзины» значит одно: наш браузер открывает витрину и кладёт в
    # неё товары (app/shopbrowser/cart.py). Замер настоящим Chromium с боевого
    # сервера показал, что до витрины он не доходит вовсе:
    #
    #     Лента      403 «Доступ к сайту lenta.com запрещен», и наш IP назван
    #     Дикси      «Не удалось загрузить сайт. Возможно, у вас включён ВПН»
    #     Пятёрочка  та же блокировка по адресу (замер 19.09.2026)
    #     Самокат    то же
    #
    # Это НЕ свойство сетей, а свойство адреса, с которого мы к ним стучимся:
    # с телефона человека все четыре открываются как обычно. Поэтому и написано
    # про адрес, а не «сеть не принимает корзину» — переедет сервер, вернётся и
    # умение. А обещать его сегодня нельзя: экран рисовал бы кнопку «Передать»,
    # которая может только не сработать.
    "pyaterochka": Ability(
        "pyaterochka", (PRICES, COUPONS, CASHBACK), "https://5ka.ru/",
        "Вошедшему показывает цену по карте X5 и личные предложения. Корзину "
        "наполнить не выйдет: до витрины Пятёрочки наш сервер не допускают по "
        "его адресу — собирайте её со своего телефона."),
    "samokat": Ability(
        "samokat", (PRICES,), "https://samokat.ru/",
        "Каталог и цены Самокат отдаёт своей витрине зоны доставки. Корзину "
        "наполнить не выйдет: до витрины наш сервер не допускают по его адресу."),
    "lenta": Ability(
        "lenta", (PRICES, COUPONS), "https://lenta.com/",
        "Цены и наличие приложение получает и без входа, а корзину Лента "
        "принимает ОДНОЙ ССЫЛКОЙ — это работает и сейчас, и без входа. Вход "
        "добавляет цену по карте и купоны."),
    "vkusvill": Ability(
        "vkusvill", (PRICES, CART), "https://vkusvill.ru/",
        "Корзину ВкусВилл принимает ссылкой и без входа; вход добавляет "
        "персональные цены."),
    "dixy": Ability(
        "dixy", (PRICES,), "https://dixy.ru/",
        "Каталог читается на стороне, цены у Дикси свои в каждом магазине — "
        "вошедшему сайт показывает их по его точке. Корзину наполнить не выйдет: "
        "до витрины Дикси наш сервер не допускают по его адресу."),
    # METRO единственная описала наполнение корзины сама (api.metro-cc.ru/docs).
    # CART В СПИСКЕ НЕТ, и это не забывчивость: замер 19.09.2026 показал, что
    # запись сеть принимает только по именному токену, а без него отвечает
    # «Basket not found». Умение, которого сегодня нет, в списке быть не должно —
    # человек прочитал бы «положит в корзину» и стал бы ждать. Появится токен в
    # connectors.metro_api_token — CART вернётся сюда одной строкой, вся дорога до
    # него готова и проверена (app/connectors/metro_cart.py).
    #
    # Купонов и кэшбэка нет по другой причине: отдельного канала купонов в
    # спецификации сети не описано, и обещать его было бы выдумкой.
    "metro": Ability(
        "metro", (PRICES,), "https://online.metro-cc.ru/",
        "Цены и наличие приложение получает и без входа, по выбранному торговому "
        "центру; вход добавляет цены по карте клиента. Корзину METRO принимает "
        "только по именному токену сети — пока его нет, собирайте её по ссылкам "
        "на товары."),
    # ЕДИНСТВЕННОЕ УМЕНИЕ ЗДЕСЬ — CATALOG, И БОЛЬШЕ ОБЕЩАТЬ НЕЧЕГО. Перекрёсток
    # пускает наш сервер к карте сайта и не пускает к карточке, поэтому у нас
    # 158 361 его название без единой цены. Окно ему нужно не ради кабинета, а
    # ради ПРОВЕРКИ «разверните картинку»: пройденная человеком, она открывает
    # приложению общую витрину с ценами. Даст ли вход сверх этого цену по карте,
    # купоны или историю — НЕ ЗАМЕРЕНО, и до замера их здесь не будет.
    "perekrestok": Ability(
        "perekrestok", (CATALOG,), "https://www.perekrestok.ru/",
        "Сеть встречает наш сервер проверкой «разверните картинку горизонтально»: "
        "её проходите вы, в окне магазина, протяжкой ползунка. Пройденная проверка "
        "нужна приложению, чтобы видеть цены Перекрёстка — сейчас у нас 158 тысяч "
        "его товаров без единой цены. Личных цен и купонов эта сеть нам пока не "
        "обещает: не проверено. Корзину Перекрёстка приложение не наполняет — до "
        "его витрины наш браузер доходит только через эту проверку, и держится "
        "она неизвестно сколько; товары кладите по ссылкам с экрана результата."),
    # FixPrice заведён 21.10.2026 (task-19). Сеть уже была в приложении и в единой
    # базе (6 624 строки с ценой), но её не было в справочнике магазинов и здесь —
    # и на телефоне она не показывалась вовсе. УМЕНИЙ НЕТ НИ ОДНОГО, и это честно:
    # цены Fix Price наш сервер берёт обходом витрины (app/catalog/crawlers/
    # fixprice.py), то есть вход за ценой не нужен; запроса корзины у этой сети
    # никто не замерял, поэтому «наполнение корзины» с сервера не обещано, а
    # корзину в ней кладёт телефон — в своём окне, под своим входом. Даёт ли вход
    # сверх витрины цену по карте, купоны или историю — НЕ ЗАМЕРЕНО, и придумывать
    # это значило бы нарисовать на экране то, чего мы не видели.
    "fixprice": Ability(
        "fixprice", (), "https://fix-price.com/",
        "Цены Fix Price наш сервер берёт с витрины по её адресу — обходом каталога, "
        "без входа, поэтому вход нужен не за ценой. Корзину в этой сети кладёт "
        "телефон в своём окне сети: запроса корзины у Fix Price мы не замеряли, а "
        "витрина отдаётся только окну, исполняющему её скрипты. Что вход добавляет "
        "сверх витрины — цена по карте, купоны, история покупок, — не проверено, "
        "и обещать это мы не будем."),
    "monetka": Ability(
        "monetka", (), "https://monetka.ru/",
        "Каталог Монетки читается с витрины сети по её адресу. Корзину в этой сети кладёт телефон "
        "в своём окне под входом владельца."),
}

# Ключ в настройках рабочего места: подключения хранятся в базе человека, не в общей.
KEY = "store_accounts"
DEVICE_LOGIN_REQUIRED = "store_accounts.device_login_required."


@dataclass
class Connection:
    """Состояние подключения одной сети. Секретов здесь нет и быть не должно."""

    store_code: str
    connected: bool = False
    connected_at: str | None = None
    last_seen_at: str | None = None        # когда сборщик последний раз отчитался
    account: str | None = None             # как магазин называет человека: имя, номер карты
    gives: tuple[str, ...] = ()            # что реально пришло, а не что обещано
    points: float | None = None            # баллы программы лояльности
    note: str = ""
    device: bool = False                   # вход живёт в приложении на телефоне, не у сервера
    device_login_required: bool = False    # телефон сообщил, что этот вход больше не действует

    def as_dict(self) -> dict:
        return {"store_code": self.store_code, "connected": self.connected,
                "connected_at": self.connected_at, "last_seen_at": self.last_seen_at,
                "account": self.account, "gives": list(self.gives),
                "points": self.points, "note": self.note, "device": self.device}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _load() -> dict[str, dict]:
    raw = repo.get_setting(KEY)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        log.warning("подключения магазинов не прочитались — начинаю с пустого")
        return {}
    return data if isinstance(data, dict) else {}


def _save(data: dict[str, dict]) -> None:
    repo.set_setting(KEY, json.dumps(data, ensure_ascii=False))


def connection(store_code: str) -> Connection:
    """Состояние подключения сети. Не подключена — тоже ответ, а не пустота."""
    raw = (_load().get(store_code) or {}) if store_code in ABILITIES else {}
    gives = tuple(str(g) for g in (raw.get("gives") or ()))
    return Connection(
        store_code=store_code,
        connected=bool(raw.get("connected")),
        connected_at=raw.get("connected_at"),
        last_seen_at=raw.get("last_seen_at"),
        account=raw.get("account"),
        gives=gives,
        points=raw.get("points"),
        note=str(raw.get("note") or ""),
        device=bool(raw.get("device")),
        device_login_required=bool(raw.get("connected") and raw.get("device")
                                   and repo.get_setting(DEVICE_LOGIN_REQUIRED + store_code) == "1"),
    )


def connections() -> list[Connection]:
    """Сети, которые показывает экран подключений, — в порядке справочника магазинов.

    Сюда входит и сеть, чей вход сегодня не даёт ничего измеренного (Fix Price,
    21.10.2026): телефон открывает её в своём окне, и человек должен видеть её в
    списке — иначе на телефоне этой сети просто нет. Пустой `gives` у неё значит
    ровно «обещать нечего», а не «сети нет».
    """
    order = [s.code for s in repo.list_stores()]
    codes = [c for c in order if c in ABILITIES] + [c for c in ABILITIES if c not in order]
    return [connection(code) for code in codes]


def mark_connected(store_code: str, *, account: str | None = None,
                   gives: tuple[str, ...] | list[str] | None = None,
                   points: float | None = None,
                   note: str = "", device: bool = False,
                   confirmed_on_device: bool = True) -> Connection:
    """Записать, что сборщик увидел человека вошедшим в этой сети.

    Вызывается не кнопкой «подключить», а отчётом сборщика: подключение — это не
    наше намерение, а наблюдаемый факт. Человек вышел из аккаунта в магазине —
    следующий отчёт придёт без признака входа, и подключение погаснет само.
    """
    if store_code not in ABILITIES:
        raise ValueError(f"для сети «{store_code}» вход ничего не даёт")
    from app import cartrun

    # Общий замок со строками корзин определяет порядок подтверждения входа и
    # следующего отказа даже при одинаковых отметках времени.
    with cartrun._WRITE:
        data = _load()
        was = data.get(store_code) or {}
        now = _now()
        confirmed = device and confirmed_on_device
        data[store_code] = {
            "connected": True,
            "connected_at": was.get("connected_at") or now,
            "last_seen_at": now,
            "account": account or was.get("account"),
            "gives": list(gives if gives is not None else ABILITIES[store_code].gives),
            "points": points if points is not None else was.get("points"),
            "note": note or was.get("note") or "",
            "device": device or bool(was.get("device")),
        }
        _save(data)
        if confirmed:
            repo.set_setting(DEVICE_LOGIN_REQUIRED + store_code, None)
            cartrun._clear_device_login_locked(store_code)
    log.info("%s: подключение подтверждено сборщиком", store_code)
    return connection(store_code)


def _require_device_login_locked(store_code: str) -> bool:
    """Зафиксировать отказ для подключённого телефона; cartrun._WRITE уже занят."""
    from app import chains

    if store_code not in ABILITIES or not chains.is_active(store_code) or repo.get_store(store_code) is None:
        return False
    raw = _load().get(store_code) or {}
    if not raw.get("connected") or not raw.get("device"):
        return False
    repo.set_setting(DEVICE_LOGIN_REQUIRED + store_code, "1")
    return True


def require_device_login(store_code: str) -> None:
    """Телефон подтвердил отказ авторизации, не изменяя строку корзины."""
    from app import cartrun

    with cartrun._WRITE:
        if not _require_device_login_locked(store_code):
            raise ValueError("У сети нет действующего подключения на телефоне")


def forget(store_code: str) -> None:
    """Забыть подключение у нас. Доступ это НЕ отзывает — он и не у нас.

    Разница важна и проговаривается на экране: чтобы отобрать у приложения доступ
    к своему аккаунту, человек выходит из него в самом магазине. Здесь мы лишь
    перестаём считать, что он вошёл.
    """
    from app import cartrun

    with cartrun._WRITE:
        data = _load()
        if data.pop(store_code, None) is not None:
            _save(data)
            log.info("%s: подключение забыто", store_code)


def gives(store_code: str) -> tuple[str, ...]:
    """Что подключение этой сети даёт сейчас: то, что реально пришло от сборщика."""
    state = connection(store_code)
    return state.gives if state.connected else ()


def can(store_code: str, ability: str) -> bool:
    return ability in gives(store_code)


def entry_url(store_code: str) -> str | None:
    """Куда человеку идти, чтобы войти. Вход всегда на стороне магазина."""
    ability = ABILITIES.get(store_code)
    return ability.entry if ability else None


def describe(store_code: str) -> str:
    """Одной строкой: что даст вход в эту сеть. Для экрана."""
    ability = ABILITIES.get(store_code)
    if not ability:
        return "Вход в эту сеть приложению ничего не даёт."
    names = ", ".join(ABILITY_NAMES[g] for g in ability.gives if g in ABILITY_NAMES)
    # Сеть, у которой измеренных умений нет (Fix Price, 21.10.2026), не должна
    # читаться как оборванная фраза «Вход даёт: .» — это не ответ на вопрос.
    head = (f"Вход даёт: {names}." if names
            else "Проверенных умений у входа пока нет.")
    return head + (f" {ability.note}" if ability.note else "")


__all__ = ["ABILITIES", "Ability", "Connection", "connection", "connections",
           "mark_connected", "forget", "gives", "can", "entry_url", "describe",
           "PRICES", "COUPONS", "CASHBACK", "CART", "HISTORY", "ABILITY_NAMES"]
