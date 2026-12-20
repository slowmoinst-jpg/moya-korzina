"""Коннектор Ленты поверх её MCP-сервера: https://mcp.lenta.com/mcp.

MCP принимает пару координат или storeId; текстовый адрес больше не поддерживается.
Пока точка задана координатами, поиск сам выбирает продуктовый хаб, а фактический
storeId возвращает в ответе. Нельзя заранее выбирать более дальний гипермаркет и
выдавать его цены за ближайший магазин. Ответы кэшируются с привязкой к точке.

Поиск отдаёт цену и числовой остаток, карточка — дополнительные сведения о товаре.
Доступен также инструмент создания ссылки на корзину (см. cart_link).
"""
from __future__ import annotations

import logging
import math
import re

from app.connectors import mcp_client
from app.connectors.base import Connector, register, similarity
from app.models import Candidate, Location, PriceSnapshot

log = logging.getLogger(__name__)

MCP_URL = "https://mcp.lenta.com/mcp"
SITE_URL = "https://lenta.com"
DEFAULT_CHANNEL = "lo"                       # витрина «Лента онлайн»; ещё бывают utk, b2b, ozn
CART_LIMIT = 100                             # потолок объявлен самой Лентой
_WEIGHT_WORD = re.compile(r"\bвесов\w*", re.I)


def _unit(name: str | None) -> str:
    """У Ленты весовой товар помечен словом в названии: «Огурцы …, весовые»."""
    return "kg" if _WEIGHT_WORD.search(name or "") else "pcs"


def _number(value) -> float | None:
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


def _code(value) -> int | None:
    """Код точки как число: aliasId приходит числом, из config.yaml может прийти строкой."""
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _coordinates(latitude, longitude) -> tuple[float, float] | None:
    """Только целая, конечная и допустимая пара координат."""
    try:
        lat, lon = float(latitude), float(longitude)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)) or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return None if lat == 0 and lon == 0 else (lat, lon)


def _point_for(address: str, latitude=None, longitude=None) -> tuple[float, float] | None:
    # Частичную или некорректную пару не дополняем другой точкой.
    if latitude is not None or longitude is not None:
        return _coordinates(latitude, longitude)
    if not address:
        return None
    from app import geo
    point = geo.coords(address)
    return _coordinates(*point) if point and len(point) == 2 else None


def resolve_address(address: str, latitude=None, longitude=None) -> dict:
    """Хабы по координатам адреса; текст адреса сам MCP больше не принимает."""
    address = " ".join((address or "").split())
    point = _point_for(address, latitude, longitude)
    if not point:
        return {}
    lat, lon = point
    answer = mcp_client.call_tool(MCP_URL, "lenta", "storefront_resolve_store",
                                  {"latitude": lat, "longitude": lon},
                                  cache_key=f"stores:coords:{lat!r},{lon!r}")
    return mcp_client.ok_payload(answer) or {}


def delivery_hub(address: str) -> int | None:
    """Кандидат для фонового обхода: ближайший продуктовый хаб из списка MCP.

    Это не гарантия выбора витрины: сам поиск с координатами может перейти к
    следующему хабу, если в ближайшем нет ассортимента.
    """
    data = resolve_address(address)

    # --- старый формат: suggested.delivery ---
    suggested = data.get("suggested")
    if isinstance(suggested, dict):
        delivery = suggested.get("delivery")
        if isinstance(delivery, dict):
            code = _code(delivery.get("aliasId") or delivery.get("storeId"))
            if code is not None:
                return code

    # --- новый формат: hubs[] ---
    hubs = data.get("hubs")
    if isinstance(hubs, list) and hubs:
        return _best_hub(hubs)

    return None


# Форматы, каталог которых проверен поиском (search с storeId).
# DY (delivery) возвращает 0 позиций, поэтому не включён.
_HUB_PRIORITY = ("HM", "SM", "EC")


def _best_hub_info(hubs: list[dict]) -> dict | None:
    """Ближайший продуктовый хаб; при отсутствии расстояния сохраняем прежний приоритет."""
    valid = [h for h in hubs if isinstance(h, dict) and
             (h.get("shopType") in _HUB_PRIORITY or h.get("format") in ("hyper", "super", "econom")) and
             _code(h.get("storeId") or h.get("aliasId")) is not None]
    def rank(hub):
        try:
            distance = float(hub.get("distance"))
            if not math.isfinite(distance) or distance < 0:
                distance = math.inf
        except (TypeError, ValueError):
            distance = math.inf
        kind = hub.get("shopType")
        priority = _HUB_PRIORITY.index(kind) if kind in _HUB_PRIORITY else len(_HUB_PRIORITY)
        return distance, priority
    return min(valid, key=rank) if valid else None


def _best_hub(hubs: list[dict]) -> int | None:
    hub = _best_hub_info(hubs)
    return _code(hub.get("storeId") or hub.get("aliasId")) if hub else None


def hub_info(address: str) -> dict | None:
    """Запись кандидата хаба, чтобы подписать точку для фонового обхода."""
    data = resolve_address(address)
    suggested = data.get("suggested")
    if isinstance(suggested, dict) and isinstance(suggested.get("delivery"), dict):
        delivery = suggested["delivery"]
        if _code(delivery.get("aliasId") or delivery.get("storeId")) is not None:
            return delivery
    hubs = data.get("hubs")
    if not isinstance(hubs, list) or not hubs:
        return None
    return _best_hub_info(hubs)


def _where(location: Location | None = None) -> dict:
    """Передать точку в MCP: сеть сама выбирает хаб и возвращает реальный storeId.

    При наличии координат не выбираем гипермаркет самостоятельно: каталог MCP
    перебирает продуктовые хабы по расстоянию и при пустой полке пробует следующий.
    Если координат нет, геокодируем именно заданный адрес. Неполная/битая пара не
    заменяется другой точкой. Явный storeId без адреса поддерживается как прежде.
    """
    location = location or Location()
    address = str(location.address or "").strip()
    if address or location.latitude is not None or location.longitude is not None:
        point = _point_for(address, location.latitude, location.longitude)
        if point:
            return {"latitude": point[0], "longitude": point[1], "channel": DEFAULT_CHANNEL}
        log.info("lenta: координаты указанного адреса не получены")
        return {}
    if location.store_id:
        code = _code(location.store_id)
        if code is not None:
            return {"storeId": code, "channel": DEFAULT_CHANNEL}
        log.warning("lenta: код точки %r не число — спрашивать нечем", location.store_id)
    return {}


def _per_kg(item: dict, price: float, name: str | None) -> float | None:
    """Цена килограмма развесного товара. Не развесной или не посчитать — None.

    У Ленты `price` развесного товара — цена ФАСОВКИ, а не килограмма:
    price = pricePerKg × weightGrams / 1000 (замер 19.09.2026, см. _weight_rules).
    Раньше цена фасовки уходила ценой килограмма, и полшара сыра в 300 г считались
    втрое дешевле, чем стоят.
    """
    if not (item.get("isWeight") or _unit(name) == "kg"):
        return None
    direct = _number(item.get("pricePerKg"))
    if direct:
        return direct
    pack = _number(item.get("weightGrams")) or 0
    if pack > 0:
        return round(price * 1000.0 / pack, 2)
    # Фасовки карточка не назвала — остаётся прежнее прочтение: цена за килограмм.
    return price


def _weight_rules(sku: int, location: Location | None) -> dict | None:
    """Правила количества развесного товара; None — точка или сеть недоступна.

    В актуальной схеме MCP количество считается квантами фасовки weightGrams;
    saleLimit min/max/step задают число квантов. Старые имена полей с суффиксом
    Grams оставлены сетью как алиасы тех же значений.
    """
    where = _where(location)
    if not where:
        return None
    try:
        answer = mcp_client.call_tool(MCP_URL, "lenta", "storefront_product_details",
                                      {"id": int(sku), **where},
                                      cache_key=f"product:{sku}:{sorted(where.items())}")
    except Exception as exc:  # noqa: BLE001 — сеть не ответила: это не повод падать
        log.info("lenta: карточка %s для развеса не пришла (%s)", sku, exc)
        return None
    item = (mcp_client.ok_payload(answer) or {})
    item = item.get("item") if isinstance(item.get("item"), dict) else item
    if not isinstance(item, dict):
        return None
    limits = item.get("saleLimit") if isinstance(item.get("saleLimit"), dict) else {}
    pack = _number(item.get("weightGrams")) or 0
    # Новая схема называет кванты min/max/step, старые поля с суффиксом
    # Grams сохранены сервером для совместимости.
    def positive_integer(value):
        try:
            number = float(value)
            return int(number) if math.isfinite(number) and number > 0 and number.is_integer() else None
        except (TypeError, ValueError):
            return None

    minimum = positive_integer(limits.get("minGrams", limits.get("min")))
    maximum = positive_integer(limits.get("maxGrams", limits.get("max")))
    step = positive_integer(limits.get("stepGrams", limits.get("step")))
    return {
        "weight": bool(item.get("isWeight")),
        "weight_verified": item.get("isWeight") is True,
        "pack_g": int(pack) if math.isfinite(pack) and pack > 0 else 0,
        "pack_verified": positive_integer(pack) is not None,
        "min": minimum or 1,
        "max": maximum or 0,
        "step": step or 0,
        "limits_verified": minimum is not None and maximum is not None and step is not None and maximum >= minimum,
    }


def cart_link(items, location: Location | None = None, *, strict: bool = False) -> str | None:
    """Ссылка на корзину Ленты Онлайн по списку позиций.

    Позиция — `(id, количество)` или `(id, количество, единица)`. Единица нужна
    ради развесных товаров, и вот почему.

    РАЗВЕСНОЙ ТОВАР СЧИТАЕТСЯ ФАСОВКАМИ, И ЭТО СТОИЛО ПОЛКИЛО СЫРА.

    Здесь было написано: «целое количество означает, что развесной товар так не
    передать: 0,4 кг сыра превратятся в одну упаковку», — и дробное просто
    округлялось вверх до единицы. Единица — это ОДНА ФАСОВКА, и фасовка у каждого
    товара своя: у картофеля 1000 г, у полшара ЛАМБЕРа 500 г, у NATURA 300 г
    (`weightGrams`, замер 19.09.2026). То есть 0,7 кг сыра уезжали как 500 г, а
    2 кг картофеля — как 1 кг. Молча и в деньгах: корзина выглядит собранной, а
    сумма не сходится с расчётом.

    Теперь количество считается от фасовки: сколько раз по `weightGrams` нужно
    взять, чтобы покрыть заказанные килограммы. Округляем ВВЕРХ — недодать
    человеку хуже, чем положить чуть больше, и то же правило уже принято в наряде
    (app/shopbrowser/cart._pieces). Границы `min`/`max` сети соблюдаем: выше
    потолка сеть всё равно не примет, а упереться в него молча хуже, чем сказать.

    Актуальные названия полей лимитов и старые алиасы разобраны в `_weight_rules`.

    Прочие отличия от ВкусВилла, ради которых это отдельная функция: ключ items
    вместо products, поле quantity вместо q, потолок в сто позиций вместо двадцати.

    При strict=True не обрезаем список и количество и не угадываем фасовку
    или пределы сети. Для веса округление вверх до целой фасовки сохраняется.
    Если хотя бы одна строка не проходит проверку, ссылку не создаём.

    Кэшировать ссылку нельзя: каждый вызов создаёт новую.
    """
    if strict and len(items) > CART_LIMIT:
        return None
    products = []
    seen = set()
    for item in items[:CART_LIMIT]:
        if strict and (not isinstance(item, (list, tuple)) or len(item) < 2):
            return None
        sku, qty = item[0], item[1]
        unit = item[2] if len(item) > 2 else None
        try:
            amount = float(qty)
        except (TypeError, ValueError):
            if strict:
                return None
            continue
        if strict:
            try:
                sku_number = int(sku)
            except (TypeError, ValueError, OverflowError):
                return None
        else:
            sku_number = int(sku)
        if strict and (not math.isfinite(amount) or amount <= 0 or sku_number <= 0 or
                       isinstance(sku, bool) or str(sku_number) != str(sku).strip() or sku_number in seen):
            return None
        if strict:
            seen.add(sku_number)
            if str(unit or "").lower() not in ("", "kg", "кг", "pcs", "шт"):
                return None
            if str(unit or "").lower() not in ("kg", "кг") and not amount.is_integer():
                return None
        count = max(int(math.ceil(amount)), 1)
        if str(unit or "").lower() in ("kg", "кг"):
            rules = _weight_rules(sku_number, location)
            if strict:
                if not rules or not rules.get("weight_verified") or not rules.get("pack_verified") or not rules.get("limits_verified"):
                    return None
                packs = amount * 1000 / rules["pack_g"]
                if not math.isfinite(packs) or packs > rules["max"] + 1e-9:
                    return None
                count = int(math.ceil(packs - 1e-9))
                if count < rules["min"] or count > rules["max"] or count % rules["step"]:
                    return None
                products.append({"id": sku_number, "quantity": count})
                continue
            if rules and rules["weight"] and rules["pack_g"]:
                pack = rules["pack_g"]
                count = max(int(math.ceil(amount * 1000 / pack)), rules["min"] or 1)
                if rules["max"] and count > rules["max"]:
                    log.info("lenta: %s — %g кг это %d фасовок по %d г, а сеть даёт максимум %d",
                             sku, amount, count, pack, rules["max"])
                    count = rules["max"]
        products.append({"id": sku_number, "quantity": count})
    if not products:
        return None
    if len(items) > CART_LIMIT:
        log.info("lenta: в ссылку влезает %d позиций из %d — остальные придётся отдать второй ссылкой",
                 CART_LIMIT, len(items))
    answer = mcp_client.call_tool(MCP_URL, "lenta", "storefront_cart_link_create",
                                  {"items": products})
    data = mcp_client.ok_payload(answer) or {}
    link = data.get("link")
    return link if isinstance(link, str) and link.startswith("http") else None


def nearest_stores(address: str) -> list[dict]:
    """Магазины Ленты рядом с геокодированным адресом для проверки точки."""
    hubs = resolve_address(address).get("hubs") or []
    return [h for h in hubs if isinstance(h, dict)]


@register("lenta")
class LentaConnector(Connector):
    code = "lenta"
    site_url = SITE_URL
    fallback_sku_prefix = "lenta-"

    def __init__(self, code: str | None = None, location: Location | None = None) -> None:
        super().__init__(code, location)
        # Какой магазин реально выбрал MCP для последнего успешного поиска.
        self.resolved_store_id: int | None = None

    def _fallback_search(self, query: str, limit: int) -> list[Candidate]:
        # У Candidate нет метки источника: резервный CSV нельзя выдавать как
        # результат для выбранной точки. Без точки прежний резерв остаётся.
        if self.location:
            return []
        return super()._fallback_search(query, limit)

    def _to_candidate(self, item: dict) -> Candidate | None:
        sku, name = item.get("id"), (item.get("name") or "").strip()
        if not sku or not name:
            return None
        price = _number(item.get("price")) or None   # 0 у Ленты — «в этой точке не продаётся», а не цена
        unit = _unit(name)
        if unit == "kg" and price:
            # Развесное: в выдаче цена порции, а кандидат с единицей «kg» несёт цену
            # килограмма — из неё корзина считает price_per_kg (basket._remember).
            price = _per_kg(item, price, name) or price
        return Candidate(
            store_code=self.code,
            sku=str(sku),
            name=name,
            price=price,
            unit=unit,
            url=item.get("url") or f"{SITE_URL}/product/{item.get('slug', '')}-{sku}/",
        )

    def _search(self, query: str, limit: int) -> list[Candidate]:
        where = _where(self.location)
        self.resolved_store_id = None
        if not where:
            log.warning("%s: нет корректной точки для запроса цен", self.code)
            return self._fallback_search(query, limit)
        # Координаты включены в ключ, чтобы не подставить данные другой точки.
        answer = mcp_client.call_tool(MCP_URL, self.code, "storefront_products_search",
                                      {"query": query, "page": 1, **where},
                                      cache_key=f"search:{query}:{sorted(where.items())}")
        data = mcp_client.ok_payload(answer) or {}
        self.resolved_store_id = _code(data.get("storeId"))
        found = [c for c in (self._to_candidate(i) for i in data.get("items") or []) if c]
        if not found:
            log.warning("%s: по «%s» MCP ничего не дал", self.code, query)
            return self._fallback_search(query, limit)
        for candidate in found:
            candidate.score = similarity(query, candidate.name)
        found.sort(key=lambda c: c.score, reverse=True)
        return found[:limit]

    def _get_prices(self, skus: list[str]) -> list[PriceSnapshot]:
        where = _where(self.location)
        if not where:
            if self.location.address or self.location.latitude is not None or self.location.longitude is not None:
                return []
            return self._fallback_prices(list(skus))
        out: list[PriceSnapshot] = []
        missing: list[str] = []
        for sku in skus:
            if sku.startswith(self.fallback_sku_prefix) or not str(sku).isdigit():
                missing.append(sku)
                continue
            answer = mcp_client.call_tool(MCP_URL, self.code, "storefront_product_details",
                                          {"id": int(sku), **where},
                                          cache_key=f"product:{sku}:{sorted(where.items())}")
            data = mcp_client.ok_payload(answer) or {}
            item = data.get("item") if isinstance(data.get("item"), dict) else data
            price = _number(item.get("price"))
            stock = _number(item.get("stock")) or 0.0
            if price is None:
                missing.append(sku)
                continue
            name = (item.get("name") or "").strip() or None
            if price <= 0 and stock <= 0:
                # Лента говорит прямо: этой позиции в выбранной точке нет.
                # Цену показываем справочную, но помечаем отсутствие — оптимизатор не положит.
                known = {s.sku: s.price for s in self._fallback_prices([sku])}
                out.append(PriceSnapshot(store_code=self.code, sku=str(sku),
                                         price=known.get(sku, 0.0), in_stock=False, name=name))
                continue
            out.append(PriceSnapshot(
                store_code=self.code,
                sku=str(sku),
                price=price,
                price_per_kg=_per_kg(item, price, name),
                in_stock=stock > 0,
                name=name,
            ))
        if missing:
            out.extend(self._fallback_prices(missing))
        return out
