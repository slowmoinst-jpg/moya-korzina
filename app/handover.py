"""Как отдать собранную корзину в магазин, не трогая аккаунт человека.

Единого способа не существует: каждая сеть пускает к себе по-своему, а некоторые
не пускают вовсе. Поэтому здесь не одна функция, а три разных силы передачи —
от «вся корзина одной ссылкой» до «вот список, дальше руками».

    LINK   вся корзина уезжает одной ссылкой.
           ВкусВилл: vkusvill_cart_link_create, до 20 позиций.
           Лента: storefront_cart_link_create, до 100 позиций, количество целое.
           Лента переехала сюда из ITEMS 15.09.2026, когда инструмент появился
           у неё на сервере.

    ITEMS  ссылки на карточки товаров. На телефоне каждая открывается прямо в
           приложении магазина — сети объявляют это в apple-app-site-association:
           у Магнита разрешён путь /product/*. Шестнадцать позиций — шестнадцать
           нажатий, некрасиво, но работает и ничего чужого не требует.

    LIST   принять-то магазин готов, а вот адресовать ему нечего. Проверено
           15.09.2026 по apple-app-site-association: Самокат объявляет и
           /product/*, и даже /cart/sharing/* — то есть умеет и карточку, и
           расшаренную корзину. Но идентификаторов его товаров у нас нет:
           каталог Самоката и Пятёрочки закрыт антиботом, и позиции этих сетей
           живут у нас только из чеков (sku вида hist-*), а по такому sku ссылку
           не построить. Дикси отвечает 403 и капчей. Остаётся список, который
           человек открывает рядом с их приложением и отмечает по мере сборки.

           Эта ступень падёт не от нашей смекалки, а от смены места, откуда идёт
           запрос: с телефона человека, из России и из его же сессии, каталоги
           этих сетей открыты. См. docs/spec-moi-cheki.md про ту же оболочку.

Общее у всех трёх: заказ оформляет сам человек, своим аккаунтом и своей картой.
Кэшбэк, ради которого всё и затевалось, остаётся у него.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from urllib.parse import quote, urlencode, urlparse, urlunparse

from app import config, repo

log = logging.getLogger(__name__)

LINK = "link"
ITEMS = "items"
SEARCH = "search"
LIST = "list"

# Чем сильнее способ, тем меньше человеку делать руками. Магазин попадает сюда
# только после того, как способ проверен живьём.
KIND_BY_STORE = {
    "vkusvill": LINK,
    "magnit": ITEMS,
    "lenta": LINK,
    "pyaterochka": SEARCH,
    # Дикси поднялся со списка до карточек 15.09.2026. Его каталог отвечает через
    # сторонний поисковый движок и отдаёт идентификатор с адресом карточки — цену
    # прячет, а адрес нет. Раньше мы этот ответ выбрасывали вместе с отсутствующей
    # ценой; теперь артикул сохраняется и без неё, и на корзину из 16 позиций
    # находится 14 адресов.
    "dixy": ITEMS,
    "samokat": SEARCH,
    # METRO встала сюда 19.09.2026. До того она не стояла нигде и молча падала на
    # LIST — «магазин не принимает готовый список», — хотя магазином РАСЧЁТА была
    # с самого начала: оптимизатор мог послать туда человека, а передать ему было
    # нечего. Карточки (online.metro-cc.ru/products/{slug}) у нас есть на каждый
    # товар её каталога, и это честная ступень.
    #
    # Ступенью выше она встанет, когда появится именной токен сети: её собственный
    # метод наполнения корзины написан и проверен до самой записи, а запись без
    # токена сеть не принимает (app/connectors/metro_cart.py, «БЕЗ ИМЕННОГО ТОКЕНА»).
    "metro": ITEMS,
}

# Где общая подпись ступени врёт, там своя. Про Магнит проверено по его
# apple-app-site-association, что путь /product/* открывается в приложении;
# про Дикси такого подтверждения нет, и обещать этого нельзя.
#
# ПРО ЛЕНТУ ДОБАВЛЕНО 18.09.2026 ПОСЛЕ ЖИВОГО ОТКРЫТИЯ. Владелец открыл нашу
# ссылку и увидел корзину в ЧУЖОЙ точке: «Гипер, Москва и МО, ул. 7-я Кожуховская,
# 9, самовывоз −5 %». Расчёт шёл по его адресу, а цены он увидел по этой точке.
# Передать магазин в ссылке нечем — схема инструмента storefront_cart_link_create
# принимает ровно одно поле items (спрошено у самого сервера Ленты 18.09.2026).
# Значит единственное честное, что мы можем, — сказать об этом до нажатия.
# ВкусВилл ведёт себя иначе: он сам пишет «Убедимся, что все товары из списка
# доступны по вашему адресу», и пугать там нечем.
NOTE_BY_STORE = {
    "dixy": "Каждая ссылка открывает карточку товара на сайте Дикси — оттуда в корзину.",
    "lenta": "Откройте ссылку — товары лягут в корзину Ленты. Проверьте магазин в шапке: "
             "передать его в ссылке нечем, и Лента подставит свой, а от точки зависят цены.",
    "vkusvill": "Откройте ссылку — товары лягут в корзину ВкусВилла, и он сам предложит "
                "проверить наличие по вашему адресу.",
    # Ни слова про «наполняем сами»: пока у нас нет именного токена METRO, запись
    # в её корзину отвечает «Basket not found» (замер 19.09.2026, подробности в
    # шапке app/connectors/metro_cart.py). Обещание, которое сбудется «когда-нибудь
    # потом», человеку сегодня не помогает, а мешает: он ждёт корзину и не собирает
    # её сам.
    "metro": "Каждая ссылка открывает карточку товара на сайте METRO — оттуда в корзину. "
             "Цены и наличие у METRO свои в каждом торговом центре: проверьте его в шапке "
             "сайта, иначе увидите чужие.",
}

NOTE_BY_KIND = {
    LINK: "Откройте ссылку — товары лягут в вашу корзину, останется подтвердить заказ.",
    ITEMS: "На телефоне ссылки открываются прямо в приложении магазина, на нужном товаре.",
    SEARCH: "Каждая кнопка открывает поиск магазина по этому товару — и кладёт название "
            "в буфер обмена, чтобы вставить, если поиск откроется пустым.",
    LIST: "Магазин не принимает готовый список — держите его открытым рядом с приложением.",
}


def penalty_by_store() -> dict[str, float]:
    """Магазин -> во что обходится завести в него корзину руками, в рублях.

    Нужна оптимизатору: без неё разбиение считается по одним деньгам и охотно
    посылает человека в третий магазин ради сорока рублей, где он будет
    перебивать шестнадцать позиций.

    Магазин, способ передачи которого не проверен, получает ноль. Это намеренно:
    выдумывать цену работы, о которой мы ничего не знаем, хуже, чем не учитывать
    её вовсе — выдуманное число молча меняет рекомендацию.
    """
    prices = config.get("optimizer.handover_penalty_rub") or {}
    out: dict[str, float] = {}
    for code, kind in KIND_BY_STORE.items():
        try:
            out[code] = float(prices.get(kind, 0) or 0)
        except (TypeError, ValueError):
            out[code] = 0.0
    # Своя цена времени на сеть: дальний самовывоз, неудобное окно доставки.
    # Задаёт владелец (optimizer.store_extra_rub), по умолчанию пусто — выдумывать
    # чужую дорогу не наше дело.
    for code, extra in (config.get("optimizer.store_extra_rub") or {}).items():
        try:
            out[str(code)] = out.get(str(code), 0.0) + float(extra or 0)
        except (TypeError, ValueError):
            continue
    return out


@dataclass
class HandoverItem:
    name: str
    qty: float
    unit: str | None = None
    price: float | None = None
    url: str | None = None


@dataclass
class Handover:
    """Чем именно мы можем помочь с этим магазином прямо сейчас."""
    store_code: str
    kind: str = LIST
    link: str | None = None
    items: list[HandoverItem] = field(default_factory=list)
    note: str = ""
    reason: str = ""

    @property
    def ready(self) -> bool:
        """Есть ли что показывать: ссылка на корзину или хотя бы одна позиция."""
        return bool(self.link or self.items)


def _with_shop(url: str, store_code: str) -> str:
    """Дописывает к ссылке Магнита выбранный магазин: без него откроется чужой."""
    if store_code != "magnit":
        return url
    shop = config.get("connectors.magnit_shop_code")
    if not shop or "shopCode=" in url:
        return url
    parts = urlparse(url)
    query = urlencode({"shopCode": str(shop), "shopType": "dostavka"})
    return urlunparse(parts._replace(query="&".join(filter(None, (parts.query, query)))))


def search_url(store_code: str, name: str) -> str | None:
    """Адрес поиска магазина по названию товара — последняя и самая устойчивая ступень.

    Почему устойчивая: не требует ни идентификатора товара, ни разбора вёрстки, ни
    нашего доступа к каталогу. Ссылку открывает телефон человека, где он обычный
    покупатель, поэтому защита от автоматического доступа ей не мешает — а именно
    об неё разбиваются все остальные способы для Пятёрочки и Самоката.

    Шаблоны лежат в config.yaml (search_url), а не в коде: у двух сетей проверить
    адрес отсюда нельзя — они блокируют по географии, — и ошибка должна чиниться
    строкой настройки. Вреда от неверного адреса нет: интерфейс кладёт название
    в буфер обмена вместе с переходом, так что вставить его в поиск можно всегда.
    """
    template = (config.get("search_url") or {}).get(store_code)
    if not template or not (name or "").strip():
        return None
    return str(template).replace("{q}", quote(str(name).strip()))


def _items(store_code: str, lines, with_urls: bool) -> list[HandoverItem]:
    """Позиции магазина. У каждой всегда есть адрес: карточка, если знаем, иначе поиск.

    Запасной путь стоит НА КАЖДОЙ ПОЗИЦИИ, а не на магазине целиком. Так корзина
    остаётся собираемой, даже когда часть товаров сети незнакома: у Дикси нашлось
    14 карточек из 16, и без этого две позиции оказались бы мёртвыми строками.
    """
    store = repo.get_store(store_code)
    out: list[HandoverItem] = []
    for line in lines or []:
        product_id = getattr(line, "product_id", None)
        mapping = repo.confirmed_mapping(product_id, store.id) if (store and product_id) else None
        unit = getattr(line, "unit", None)
        if unit not in ("kg", "pcs"):
            product = repo.get_product(product_id) if product_id else None
            unit = product.unit if product else None
        # У BasketLine поле называется name (см. app/models.py). Обращение к
        # product_name возвращало None всегда, и имя подставлялось из сопоставления;
        # там, где сопоставления нет — у Пятёрочки и Самоката, — получалось «—»,
        # и поиск открывался по тире. Оба имени оставлены: строку сюда приносят
        # и из корзины, и из варианта расчёта, а поля у них разные.
        name = (getattr(line, "name", None) or getattr(line, "product_name", None)
                or (mapping or {}).get("raw_name") or "—")
        card = (mapping or {}).get("url") if with_urls else None
        url = _with_shop(card, store_code) if card else search_url(store_code, name)
        out.append(HandoverItem(
            name=name,
            qty=float(getattr(line, "qty", 1) or 1),
            unit=unit,
            price=getattr(line, "price", None),
            url=url,
        ))
    return out


def _volume_conflicts(store_code: str, lines) -> list[str]:
    """Те же несовместимые единицы, из-за которых cart_link не создаёт ссылку."""
    from app import service

    store = repo.get_store(store_code)
    if not store:
        return []
    names = []
    for line in lines or []:
        product_id = getattr(line, "product_id", None)
        mapping = repo.confirmed_mapping(product_id, store.id) if product_id else None
        sku = (mapping or {}).get("sku")
        if not sku or not str(sku).isdigit():
            continue
        product = repo.get_product(product_id) if product_id else None
        per = "kg" if product and service.is_weighed(product.id, product.unit, product.name) else "pcs"
        shop_unit = ((mapping or {}).get("unit") or "").lower() or None
        if service.volume_weight_conflict(per, shop_unit,
                                          product.weight_g if product else None,
                                          (mapping or {}).get("weight_g"),
                                          product.name if product else None,
                                          (mapping or {}).get("raw_name")):
            name = (getattr(line, "name", None) or getattr(line, "product_name", None)
                    or (product.name if product else None) or "товар")
            names.append(name)
    return names


def for_store(store_code: str, lines) -> Handover:
    """Способ передачи корзины в конкретный магазин + всё, что для него нужно.

    Наружу не бросает: если магазин не ответил, способ просто падает на ступень
    ниже — со ссылки на корзину до списка позиций. Пустой результат тоже ответ.
    """
    kind = KIND_BY_STORE.get(store_code, LIST)
    note = NOTE_BY_STORE.get(store_code) or NOTE_BY_KIND.get(kind, "")
    result = Handover(store_code=store_code, kind=kind, note=note)

    if kind == LINK:
        try:
            from app import service

            result.link = service.cart_link(store_code, lines)
        except Exception as exc:  # noqa: BLE001
            log.warning("Ссылку на корзину %s получить не удалось: %s", store_code, exc)
        if not result.link:
            # магазин не ответил или позиции ему незнакомы — не оставляем человека ни с чем,
            # но и не врём, будто магазин так не умеет: он умеет, просто сейчас не вышло
            kind = result.kind = LIST
            result.note = ("Ссылку на корзину получить не вышло — вот список позиций, "
                           "соберите их в приложении магазина.")
            conflicts = _volume_conflicts(store_code, lines)
            if conflicts:
                names = ", ".join(f"«{name}»" for name in conflicts)
                result.reason = (f"Для {names} указан объём. Чтобы рассчитать вес, "
                                 "проверьте массу упаковки в магазине.")
                result.note = f"{result.note} {result.reason}"

    result.items = _items(store_code, lines, with_urls=(kind in (ITEMS, SEARCH)))
    return result


def as_text(handover: Handover) -> str:
    """Список для буфера обмена — то, что можно переслать себе или прочитать в магазине."""
    store = repo.get_store(handover.store_code)
    head = (store.name if store else handover.store_code) + ":"
    rows = []
    for item in handover.items:
        qty = f"{item.qty:g}"
        unit = " кг" if item.unit == "kg" else " шт"
        rows.append(f"— {item.name} · {qty}{unit}")
    return "\n".join([head, *rows, *([handover.reason] if handover.reason else [])])
