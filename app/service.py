"""Интеграционный слой: собирает корзину, цены, акции и зовёт оптимизатор.

Единственная точка входа для UI: calculate(basket_id).
"""
from __future__ import annotations

import logging
import math

from app import config, freshness, location, purchase, repo
from app.matcher.normalize import pack_size_label, sold_by_weight
from app.models import BasketLine, Offer, Store, Variant

log = logging.getLogger(__name__)


# Приведение фасовок: разница меньше этой доли — это одна и та же фасовка
# («930 мл» и «0,93 л»), и цену полки не трогаем.
PACK_SAME = 0.03


def _grams(value) -> float | None:
    try:
        grams = float(value)
    except (TypeError, ValueError):
        return None
    return grams if grams > 0 else None


def volume_weight_conflict(per: str | None, shop_unit: str | None,
                           ref_weight_g, shop_weight_g,
                           ref_name: str | None, shop_name: str | None) -> bool:
    """Явный объём нельзя использовать как массу при пересчёте количества."""
    from app.matcher.normalize import volume_only

    ref_size, shop_size = _grams(ref_weight_g), _grams(shop_weight_g)
    if per == "pcs" and shop_unit == "kg":
        return volume_only(ref_name, size=ref_size)
    if per == "kg" and shop_unit != "kg":
        return volume_only(shop_name, size=shop_size)
    return False


def is_weighed(product_id: int, unit: str | None, name: str | None = None) -> bool:
    """Весовой ли эталон: по его единице в базе — и ни по чему больше.

    Не по количеству в корзине: весовое хранится в килограммах, и «2,0 кг бананов»
    — такие же килограммы, как «1,9»; решение от дробной части давало на 1,9 кг
    четыре упаковки, а на 2,0 кг — две. И не по чужим доводам поверх отметки:
    единицу эталона человек видит на экране и может поправить сам, и расчёт обязан
    считать в ней, а не в своей догадке.

    Честность отметки держат источники: чек заводит весовой эталон только по
    доводу (importers/ofd_pdf._ensure_product), каталог — по строкам сетей
    (catalog/refresh.adopt), а ложные «kg» прежних версий сняла миграция базы
    (app/db._migrate, доводы — weighed_by_evidence ниже).
    """
    return (unit or "pcs") == "kg"


def weighed_by_evidence(name: str, bought: list[tuple], sold: list[tuple]) -> bool:
    """Весовой ли эталон по доводам — для миграции базы (app/db._migrate).

    bought — строки его чеков (количество, название в чеке), sold — товары сетей,
    с которыми он сопоставлен (единица, фасовка, название). Порядок доводов:
      * слово «весовой» / «на развес» / «кг» в названии эталона или в чеках — весовой;
      * дробное количество в чеках — весовой;
      * чеки есть, и все целыми штуками — штучный;
      * чеков нет — как его продают сети: хоть одна на вес — весовой; везде штукой
        или фасовкой известного веса — штучный;
      * иначе — весовой (отметку не трогаем).
    """
    if sold_by_weight(name) or any(sold_by_weight(raw or "") for _qty, raw in bought):
        return True
    amounts = []
    for qty, _raw in bought:
        try:
            amounts.append(float(qty))
        except (TypeError, ValueError):
            continue
    if any(abs(a - round(a)) > 1e-9 for a in amounts):
        return True
    if amounts:
        return False
    if any((unit or "").lower() == "kg" or sold_by_weight(raw or "") for unit, _w, raw in sold):
        return True
    # Ни одна сеть не продаёт его на вес: везде фасовка известного веса или штука.
    if sold and all(_grams(weight) or (unit or "").lower() == "pcs" for unit, weight, _raw in sold):
        return False
    return True


def _shop_by_weight(snap: dict) -> bool:
    """Цена сети — за килограмм? Только если сеть это сказала.

    Доводы: цена за килограмм в самом снимке, единица «kg» у товара сети или
    слово «весовой» / «на развес» / «кг» в его названии. Ложные «kg» от сборщиков,
    разбиравших название через parse_weight, сняты миграцией базы (app/db.py,
    _migrate), а сами сборщики больше их не ставят.
    """
    if snap.get("price_per_kg"):
        return True
    return ((snap.get("sp_unit") or "").lower() == "kg"
            or sold_by_weight(snap.get("sp_name") or ""))


def line_price(product_id: int, store: Store, qty: float, unit: str,
               ref_weight_g: float | None = None, weighed: bool | None = None,
               point_key: str | None = None) -> dict | None:
    """Во что обойдётся позиция корзины в магазине. None — сравнимой цены нет.

    Возвращает {"value", "adjust", "in_stock", "note", "sku"}:
      value   — ДЕНЬГИ: столько заплатит человек за то, что ляжет в корзину;
      adjust  — поправка ТОЛЬКО ДЛЯ ВЫБОРА (разная фасовка), в оплату не входит.

    Цена — только действующая (app/freshness.py): устаревшая, справочная и снятая
    по прежнему адресу в расчёт не идут, магазин по этой позиции просто выпадает,
    а не предлагается по цене, которой уже нет. Личные акции человека в ней уже учтены.

    point_key — точка, которую человек поставил на карте (location.point_key).
    Передаётся в freshness.price_for, чтобы цена магазина у адреса читалась из
    снимка ЭТОЙ точки, а не из общего: у Ленты, Магнита и METRO цена своя в каждом
    магазине. Не передали — берём сохранённую точку сами (её нет — None).

    Количество — по тому же правилу, по которому его положат в корзину
    (app/purchase.pieces): расчёт и корзина не спорят.

    ВЕСОВОЙ ЭТАЛОН (weighed — см. is_weighed; None — выяснить здесь):
      * сеть продаёт упаковками известного веса — СТОЛЬКО УПАКОВОК, СКОЛЬКО ЛЯЖЕТ
        В КОРЗИНУ, × цена упаковки. Раньше цена упаковки считалась ценой килограмма
        (сыр 400 г за 300 ₽ на 0,7 кг — 210 ₽ вместо двух упаковок за 600 ₽), а
        большая упаковка выигрывала на малом весе: 0,3 кг из пачки в 1 кг — это
        вся пачка. Фасовка проверяется ПЕРВОЙ: цена за кг рядом с ней (так бывает
        в справочнике) не отменяет того, что купить можно только пачку;
      * сеть продаёт на вес — цена её килограмма × килограммы;
      * упаковка неизвестного веса — сравнить нечем, None.

    ШТУЧНЫЙ ЭТАЛОН:
      * сеть продаёт на вес — нужен вес штуки эталона; его нет — None (три лимона
        по цене трёх килограммов — не цена);
      * другая фасовка (800 г вместо 1 кг) — в value цена полки: её и заплатят, от
        неё считаются пороги доставки и минимального заказа; разница с ценой,
        приведённой к весу эталона, идёт в adjust — по ней выбирается вариант.
    """
    if point_key is None:
        point_key = location.point_key()
    snap = freshness.price_for(product_id, store.id, point_key=point_key)
    if not snap:
        return None
    price = snap.get("price")
    if price is None:
        return None
    price = float(price)
    qty = float(qty)
    per_kg = snap.get("price_per_kg")
    rate = float(per_kg) if per_kg else price           # цена килограмма, если сеть на вес
    shop_unit = (snap.get("sp_unit") or "").lower()
    pack_g = _grams(snap.get("sp_weight_g"))
    ref_g = _grams(ref_weight_g)
    if weighed is None:
        weighed = is_weighed(product_id, unit)
    note = None
    adjust = 0.0
    packed = bool(pack_g) and shop_unit != "kg"
    by_weight = not packed and _shop_by_weight(snap)
    # Порции развеса, которые сеть кладёт сама (Лента: число фасовок по weightGrams).
    portion = pack_g if (by_weight and store.code in purchase.PORTION_CHAINS) else None

    # weight_g хранит и мл: проверяем размерность только когда она нужна для пересчёта.
    if weighed and packed and volume_weight_conflict("kg", shop_unit, None, pack_g, None, snap.get("sp_name")):
        return None
    if portion and volume_weight_conflict("kg", "pcs", None, portion, None, snap.get("sp_name")):
        return None
    if not weighed and by_weight and (portion or ref_g):
        product = repo.get_product(product_id) if product_id else None
        if volume_weight_conflict("pcs", "kg", ref_g or portion, None,
                                  product.name if product else None, None):
            return None

    if weighed:
        if packed:
            count, note = purchase.pieces(qty, shop_unit, pack_g, "kg", limit=None)
            value = count * price
            note = f"{note} по {price:.2f} ₽"
        elif portion:
            count = max(1, math.ceil(qty * 1000.0 / portion - 1e-9))
            value = count * rate * portion / 1000.0
            if abs(count * portion - qty * 1000.0) > 1e-6:
                note = (f"сеть кладёт порциями по {portion:g} г: {purchase.qty_text(qty)} кг — "
                        f"{count} порц., {purchase.qty_text(round(count * portion / 1000.0, 3))} кг")
        elif by_weight:
            value = rate * qty
        elif shop_unit == "pcs":
            return None                               # упаковка неизвестного веса
        else:
            # Про товар сети не известно ничего — ни единицы, ни фасовки (старые
            # сопоставления, прайс, чек). Чек и прайс весовой товар называют в
            # рублях за кг, поэтому так и читаем.
            value = price * qty
    else:
        count, _ = purchase.pieces(qty, shop_unit, None, "pcs", limit=None)
        if by_weight:
            grams = portion or ref_g                  # порцию сети кладут целиком
            if not grams:
                return None                           # штука неизвестного веса
            value = rate * grams / 1000.0 * count
            note = f"на вес: {rate:.2f} ₽/кг, взято по {grams:g} г"
        else:
            value = price * count
            if ref_g and pack_g and abs(pack_g - ref_g) / ref_g > PACK_SAME:
                adjust = price * (ref_g / pack_g - 1.0) * count
                product = repo.get_product(product_id) if product_id else None
                offered = pack_size_label(pack_g, "pcs", snap.get("sp_name"))
                requested = pack_size_label(ref_g, "pcs", product.name if product else None)
                if "шт" in (offered, requested):
                    note = "Проверьте фасовку в магазине"
                else:
                    note = (f"Фасовка {offered} вместо {requested}. Для сравнения "
                            f"цена за {requested} составит {price * ref_g / pack_g:.2f} ₽")

    # Ноль в снимке не подтверждает бесплатный товар; при цене за кг расчёт
    # выше всё ещё может дать положительную сумму для развеса.
    if not math.isfinite(value) or round(value, 2) <= 0:
        return None
    return {
        "value": round(value, 2),
        "adjust": round(adjust, 2),
        "in_stock": bool(snap.get("in_stock", 1)),
        "note": note,
        "sku": snap.get("sp_sku"),
    }


def _price_for_line(product_id: int, store: Store, qty: float, unit: str,
                    ref_weight_g: float | None = None,
                    weighed: bool | None = None,
                    point_key: str | None = None) -> tuple[float | None, bool]:
    """Стоимость позиции целиком в магазине: (деньги, в наличии)."""
    found = line_price(product_id, store, qty, unit, ref_weight_g, weighed,
                       point_key=point_key)
    if not found:
        return None, False
    return found["value"], found["in_stock"]


# Во сколько раз цена может отличаться от соседей, чтобы по ней считать деньги.
# ЗАМЕР 19.10.2026: у Дикси в базе 469 строк с ценой 1.99 ₽ (старый разбор карточки) —
# и такая цена попадала и в «самую низкую», и в подытог сети, а подытог решает, какой
# магазин выбрать для всей корзины.
SANE_LOW = 0.2
SANE_HIGH = 5.0

# Другой счёт для ОДНОЙ цены, когда сверить не с чем, кроме её собственной истории:
# та же упаковка, тот же магазин, но тридцать дней назад. Тут границы уже, чем у соседей
# по сети: «втрое ниже» и «вдвое выше» — это либо разбор не той упаковки, либо не тот
# товар; акция в 50 % встречается, а вот в 66 % — нет.
PLAN_LOW = 0.33
PLAN_HIGH = 2.0


def price_suspect(chain: str, sku: str, price: float | None) -> str | None:
    """Похожа ли цена на настоящую — по истории этого же товара в этом магазине.

    ЗАЧЕМ. В расчёте корзины цену можно сверить с соседями по сети
    (`_drop_implausible`), а в НАРЯДЕ ДЛЯ ТЕЛЕФОНА соседей нет: там цена одной сети и
    одной позиции. Судить её можно только историей (app/catalog/store.price_history):
    если нынешняя цена втрое ниже обычной или вдвое выше — это, скорее всего, разбор не
    той упаковки, а не выгода.

     Возвращает причину словами или None. Хватает ли истории — решает
    `store.usual_trusted`: трёх изменений цены или недели наблюдений (история пишется
    только при СМЕНЕ цены, поэтому у стабильного товара в ней одна строка — и «не меньше
    трёх» не сработало бы никогда, замер 20.10.2026).
    """
    if not price or price <= 0:
        return None
    from app.catalog import store as catalog_store

    try:
        if not catalog_store.usual_trusted(chain, sku, days=30):
            return None
        usual = catalog_store.usual_price(chain, sku, days=30)
    except Exception:  # noqa: BLE001 — история не должна ломать наряд
        return None
    if not usual or usual <= 0:
        return None
    if price < usual * PLAN_LOW:
        return f"цена {price:.2f} ₽ втрое ниже обычной ({usual:.2f} ₽) — не похоже на правду"
    if price > usual * PLAN_HIGH:
        return f"цена {price:.2f} ₽ вдвое выше обычной ({usual:.2f} ₽) — не похоже на правду"
    return None


def _drop_implausible(line: BasketLine) -> None:
    """Убрать из строки цену, не похожую на настоящую: мусор в данных магазина.

    ЗАМЕР 19.10.2026. У Дикси 469 строк с ценой 1.99 ₽ (старый разбор карточки). Пока
    такая цена стояла в prices[store], она входила в подытог сети, а подытог решает,
    какой магазин выбрать для ВСЕЙ корзины, — мусор мог перевернуть выбор.

    Правило то же, что в сравнении: цена вне 20–500 % от медианы по сети не участвует;
    меньше трёх цен — судить не о чем, оставляем как есть. Убранная цена не исчезает
    молча: в note строки сказано, почему её нет.
    """
    values = sorted(float(v) for v in line.prices.values())
    if len(values) < 3:
        return
    median = values[len(values) // 2]
    if median <= 0:
        return
    low, high = median * SANE_LOW, median * SANE_HIGH
    for code, price in list(line.prices.items()):
        if not (low <= float(price) <= high):
            line.prices.pop(code)
            line.in_stock.pop(code, None)
            line.adjust.pop(code, None)
            line.fallback.pop(code, None)
            line.skus.pop(code, None)
            line.notes[code] = "цена не похожа на настоящую — в расчёт не берём"


def build_basket_lines(basket_id: int) -> list[BasketLine]:
    """Строки корзины с ценами по всем магазинам, где есть подтверждённое сопоставление."""
    from app import cartstatus

    stores = repo.list_stores()
    # Точка с карты читается один раз на корзину, а не на каждую пару «товар ×
    # магазин»: у Ленты, Магнита и METRO цена своя в каждой точке.
    point_key = location.point_key()
    lines: list[BasketLine] = []
    for item in repo.basket_items(basket_id):
        line = BasketLine(
            product_id=item["product_id"],
            name=item["name"],
            unit=item["unit"] or "pcs",
            qty=float(item["qty"]),
            title=item["title"],
        )
        weighed = is_weighed(line.product_id, line.unit, item.get("name"))
        for store in stores:
            fb_id = cartstatus.fallback_in(item, store, point_key=point_key)
            if fb_id is not None:
                fb_prod = repo.get_product(fb_id)
                if fb_prod:
                    fb_weighed = is_weighed(fb_prod.id, fb_prod.unit, fb_prod.name)
                    found = line_price(fb_prod.id, store, line.qty, fb_prod.unit,
                                       fb_prod.weight_g, fb_weighed, point_key=point_key)
                    if found is not None:
                        line.prices[store.code] = found["value"]
                        line.in_stock[store.code] = found["in_stock"]
                        if found.get("sku"):
                            line.skus[store.code] = str(found["sku"])
                        if found["adjust"]:
                            line.adjust[store.code] = found["adjust"]
                        line.notes[store.code] = f"замена: {fb_prod.name}"
                        line.fallback[store.code] = fb_id
                    continue
            found = line_price(line.product_id, store, line.qty, line.unit, item.get("weight_g"),
                               weighed, point_key=point_key)
            if found is None:
                continue
            line.prices[store.code] = found["value"]
            line.in_stock[store.code] = found["in_stock"]
            if found.get("sku"):
                line.skus[store.code] = str(found["sku"])
            if found["adjust"]:
                line.adjust[store.code] = found["adjust"]
            if found["note"]:
                line.notes[store.code] = found["note"]
        _drop_implausible(line)
        lines.append(line)
    return lines


def _history_price(product_id: int) -> float | None:
    """Последняя цена за единицу из истории покупок."""
    with repo.get_conn() as c:
        r = c.execute(
            "SELECT unit_price FROM purchase_history WHERE product_id=? ORDER BY date DESC, id DESC LIMIT 1",
            (product_id,),
        ).fetchone()
    return float(r["unit_price"]) if r else None


def baseline_by_product(basket_id: int) -> dict[int, float]:
    """Сколько человек заплатил бы за каждую позицию по-старому — база для «Экономии».

    Экономия на экране — «по сравнению с тем, сколько вы платили за эти товары
    раньше», поэтому первым источником идёт ЕГО ЖЕ цена из чеков: последняя цена
    за единицу в истории покупок. Цена чужой сети в этом месте была бы подменой —
    сравнением с магазином, где человек, может быть, никогда не покупает.

    Товар, которого в чеках нет (добавлен вручную), оценивается ценой базового
    магазина (`baseline_store`), а если и её нет — самой низкой действующей ценой:
    так такой товар не рисует экономии из воздуха. Цены магазинов — только свежие.

    По позициям, а не одной суммой: вариант, где части корзины нет, сравнивается
    с базой БЕЗ этой части. Иначе недостающий товар за 900 ₽ записывался
    варианту в «экономию» — дешевле ведь, раз его не купили.
    """
    base_store = repo.get_store(config.get("baseline_store", "pyaterochka"))
    point_key = location.point_key()
    out: dict[int, float] = {}
    for item in repo.basket_items(basket_id):
        qty, unit, pid = float(item["qty"]), item["unit"] or "pcs", item["product_id"]
        grams = item.get("weight_g")
        weighed = is_weighed(pid, unit, item.get("name"))
        hp = _history_price(pid)
        price = round(hp * qty, 2) if hp is not None else None
        if price is None and base_store:
            found = line_price(pid, base_store, qty, unit, grams, weighed,
                               point_key=point_key)
            # Товара нет в базовом магазине — его «цена» там не база: Магнит на
            # отсутствующий товар пишет ноль с пометкой «нет».
            # База — в рублях, как и «Заплатим»: экономия на экране обязана быть
            # разностью двух показанных чисел. Поправка на фасовку живёт только в
            # выборе варианта (Variant.pack_extra).
            if found and found["in_stock"] and found["value"] > 0:
                price = found["value"]
        if price is None:
            others = []
            for store in repo.list_stores():
                p, _ = _price_for_line(pid, store, qty, unit, grams, weighed,
                                       point_key=point_key)
                if p:
                    others.append(p)
            cheapest_sane = _sane_min(others)
            price = cheapest_sane if cheapest_sane is not None else 0.0
        out[int(pid)] = round(float(price), 2)
    return out


def _sane_min(values: list[float]) -> float | None:
    """Самая низкая цена среди тех, кому можно верить: одинокие выбросы не в счёт.

    Ориентир — медиана остальных: одна ошибка разбора не должна двигать его. Меньше
    трёх цен — судить не о чем, берём как есть. Если правило выбросило бы всё (цены
    разошлись слишком сильно) — честнее вернуть самую низкую, чем ничего.
    """
    if not values:
        return None
    if len(values) < 3:
        return min(values)
    ordered = sorted(float(v) for v in values)
    median = ordered[len(ordered) // 2]
    if median <= 0:
        return ordered[0]
    kept = [v for v in ordered if median * SANE_LOW <= v <= median * SANE_HIGH]
    return (kept or ordered)[0]


def baseline_total(basket_id: int) -> float:
    """Сколько человек заплатил бы за всю корзину по-старому (см. baseline_by_product)."""
    return round(sum(baseline_by_product(basket_id).values()), 2)


def receipt_priced(basket_id: int) -> set[int]:
    """Товары корзины, база которых взята из чеков человека, а не у магазина.

    Нужно подписи базы на «Результате». До 17.10.2026 там стояло «Было бы в одном
    магазине», а baseline_by_product считает иначе: сначала цена из истории покупок,
    и только товар без чека — по цене магазина. «Раньше вы платили» верно ровно для
    этих товаров, поэтому признак берётся той же _history_price, что и сама база.
    """
    return {int(item["product_id"]) for item in repo.basket_items(basket_id)
            if _history_price(item["product_id"]) is not None}


def offers_map(day: str | None = None) -> dict[int, list[Offer]]:
    """store_id -> действующие акции (срок, активация, остаток лимита учтены)."""
    return {s.id: repo.offers_for_store(s.id, day) for s in repo.list_stores()}


def price_coverage(basket_id: int) -> dict[str, tuple[int, int]]:
    """store_code -> (позиций с ценой, всего позиций). Для подсказки в UI."""
    lines = build_basket_lines(basket_id)
    out: dict[str, tuple[int, int]] = {}
    for store in repo.list_stores():
        have = sum(1 for ln in lines if store.code in ln.prices)
        out[store.code] = (have, len(lines))
    return out


def calculate(basket_id: int, refresh: bool = True,
              progress=None, refresh_budget: float | None = None,
              force: bool = False) -> tuple[list[Variant], float]:
    """Главный расчёт: (топ-N вариантов, baseline).

    refresh=True сначала обновляет цены коннекторами по подтверждённым сопоставлениям.
    Падение коннектора не блокирует расчёт — идём на последних известных ценах (раздел 9).

    refresh_budget (секунды) — «цена в моменте»: обновление идёт по всем сетям разом
    (matcher.refresh_prices_parallel) и обязано уложиться в срок, потому что за ним
    ждёт экран. Без бюджета — прежний последовательный обход: дозор цен спрашивает сети
    по одной и показывает ход.

    force — спросить и те сети, что спрашивали меньше пятнадцати минут назад (кулдаун
    параллельного обхода). Нужен, когда человек сам просит свежие цены: добавил товар в
    корзину, а сеть, спрошенная пять минут назад, про него ничего не знает.
    """
    items = repo.basket_items(basket_id)
    if not items:
        return [], 0.0

    if refresh:
        try:
            from app.matcher import refresh_prices, refresh_prices_parallel

            store_codes = [s.code for s in repo.list_stores()]
            product_ids = list(repo.priced_pids(items))     # и запасные: замена не должна выпасть из расчёта
            if refresh_budget:
                # Сети ждут не по очереди, а разом: у каждой свой поток. Общий срок — и есть
                # срок для самой медленной, поэтому он же — её личный.
                done = refresh_prices_parallel(product_ids, store_codes, progress=progress,
                                               per_store_deadline=float(refresh_budget),
                                               total_deadline=float(refresh_budget), force=force) or {}
                log.info("цены сетей обновлены за %s с: записано %s, не ответили %s, "
                         "пропущены %s, сбои %s", done.get("seconds"), done.get("updated"),
                         done.get("timed_out"), done.get("skipped"), done.get("errors"))
            else:
                refresh_prices(product_ids, store_codes, progress=progress)
        except Exception as exc:  # коннектор/матчер недоступен — работаем на снимках цен
            log.warning("Обновление цен не удалось, считаем по последним снимкам: %s", exc)

    lines = build_basket_lines(basket_id)
    by_product = baseline_by_product(basket_id)
    baseline = round(sum(by_product.values()), 2)

    from app import handover
    from app.optimizer import optimize

    variants: list[Variant] = optimize(
        lines=lines,
        stores=repo.list_stores(),
        offers=offers_map(),
        baseline=baseline,
        baseline_lines=by_product,
        penalty=float(config.get("extra_order_penalty_rub", 150.0)),
        top_n=int(config.get("optimizer.top_n", 3)),
        max_stores=int(config.get("optimizer.max_stores", 2)),
        # Сколько стоит завести корзину в каждый магазин руками. Без этого расчёт
        # видит только деньги и охотно дробит корзину на магазины, куда её потом
        # придётся перебивать позиция за позицией.
        handover=handover.penalty_by_store(),
    )
    _resolve_card_names(variants)
    return variants, baseline


def effortless_variants(basket_id: int) -> tuple[list[Variant], float]:
    """Варианты, которые НЕ ПРИДЁТСЯ ПЕРЕБИВАТЬ РУКАМИ.

    Зачем отдельный расчёт. Самый дешёвый вариант вообще и самый дешёвый из
    удобных — разные вещи, и разница между ними есть цена перебивания. Одной
    ссылкой корзину принимают только те сети, которые сами дали такой инструмент:
    сегодня Лента и ВкусВилл. В остальных человек кладёт товары по одному, и на
    шестнадцати позициях это уже не «чуть дольше», а отдельное занятие.

    Поэтому мы считаем оба ответа и показываем оба: «вот дешевле всего» и «вот
    дешевле всего без единого перебивания, разница такая-то». Выбор остаётся за
    человеком, а не за нашим представлением о том, что ему дороже — деньги или
    полчаса вечера.

    Пустой список — не ошибка: он означает, что ни одна из принимающих сетей не
    покрывает корзину, и честнее сказать это, чем подсунуть половину заказа.
    """
    from app import handover
    from app.optimizer import optimize

    принимающие = [s for s in repo.list_stores()
                   if handover.KIND_BY_STORE.get(s.code) == handover.LINK]
    if not принимающие:
        return [], 0.0

    lines = build_basket_lines(basket_id)
    by_product = baseline_by_product(basket_id)
    baseline = round(sum(by_product.values()), 2)
    variants = optimize(
        lines=lines,
        stores=принимающие,
        offers=offers_map(),
        baseline=baseline,
        baseline_lines=by_product,
        penalty=float(config.get("extra_order_penalty_rub", 150.0)),
        top_n=1,
        max_stores=len(принимающие),
        handover=handover.penalty_by_store(),
    )
    _resolve_card_names(variants)
    return variants, baseline


def _resolve_card_names(variants: list[Variant]) -> None:
    """Оптимизатор знает только card_id — имя карты подставляем здесь."""
    names = {c.id: f"{c.bank} {c.name}" for c in repo.list_cards()}
    for v in variants:
        for sb in v.stores:
            if sb.card_id and not sb.card_name:
                sb.card_name = names.get(sb.card_id)
            for ln in sb.lines:
                if ln.card_id and not ln.card_name:
                    ln.card_name = names.get(ln.card_id)


# ---------- передача корзины в магазин ----------
CART_LINK_STORES = ("vkusvill", "lenta")   # где сеть сама умеет принять готовый список


def _cart_builder(store_code: str):
    """Функция магазина, собирающая ссылку. Импорт внутри — коннектор тянет за собой сеть.

    Перечислено руками, а не собрано по имени модуля: сюда попадает только то, что
    проверено живьём, и список должен ломаться заметно, а не молча пытаться найти
    несуществующее.
    """
    if store_code == "vkusvill":
        from app.connectors.vkusvill import cart_link as build
        return build
    if store_code == "lenta":
        from app.connectors.lenta import cart_link as build
        return build
    return None


def cart_link(store_code: str, lines, *, strict: bool = False,
              mappings: dict[int, dict] | None = None) -> str | None:
    """Ссылка, по которой человек откроет этот чек уже собранным в магазине.

    Работает там, где сеть сама такое предлагает: ВкусВилл (vkusvill_cart_link_create)
    и Лента (storefront_cart_link_create, появился 15.09.2026). Ничего чужого мы при
    этом не трогаем — ссылка открывается в его браузере, дальше его аккаунт, его
    карта, его адрес.

    В строгом режиме mappings может содержать снимок подтверждённых сопоставлений,
    прочитанный сервером до вызова. Он исключает повторное чтение между проверкой
    состава и передачей товаров сети.

    None означает «этот магазин так не умеет» и это нормальный ответ, а не ошибка:
    интерфейс тогда показывает список позиций, а не кнопку.
    """
    if store_code not in CART_LINK_STORES:
        return None
    if strict:
        from app.connectors import lenta, vkusvill

        lines = list(lines or [])
        limit = lenta.CART_LIMIT if store_code == "lenta" else vkusvill.CART_LIMIT
        if not lines or len(lines) > limit:
            return None
    build = _cart_builder(store_code)
    if build is None:
        return None
    store = repo.get_store(store_code)
    if not store:
        return None
    # ЕДИНИЦА ЕДЕТ ВМЕСТЕ С КОЛИЧЕСТВОМ, И ЭТО НЕ УКРАШЕНИЕ. У Ленты развесной
    # товар считается в ГРАММАХ (её собственное описание storefront_cart_link_create),
    # и без единицы 0,7 кг сыра уезжали как «1» — то есть один грамм. Корзина
    # выглядела собранной, а сумма не сходилась с расчётом.
    #
    # И КОЛИЧЕСТВО — ТО ЖЕ, ЧТО В РАСЧЁТЕ (app/purchase.pieces). Сеть получает
    # килограммы только за весовой товар, который она сама продаёт на вес: тогда
    # фасовки считает она (Лента — своими порциями). Всё остальное уезжает целыми
    # штуками и упаковками: 0,7 кг сыра упаковками по 400 г — две, а не «0,7»
    # (ВкусВилл) и не одна (Лента), как было, пока ссылка брала количество корзины.
    # Сначала считаем каждую исходную строку, затем складываем только один и тот же товар.
    # Иначе 0,5 + 0,5 кг в упаковках по 400 г превратились бы из четырёх упаковок в три.
    parts: dict[int, list[tuple[float, str | None]]] = {}
    owners: dict[int, int] = {}
    lenta_portions: dict[int, float] = {}
    for line in lines or []:
        product_id = getattr(line, "product_id", 0)
        mapping = (mappings.get(product_id) if strict and mappings is not None
                   else repo.confirmed_mapping(product_id, store.id))
        sku = (mapping or {}).get("sku")
        sku_text = str(sku or "")
        if not sku or not sku_text.isdigit():
            return None  # Неполная ссылка молча теряла бы одну из выбранных позиций.
        if strict and (not sku_text.isascii() or len(sku_text) > 32 or int(sku_text) <= 0):
            return None
        sku_id = int(sku_text)
        if sku_id in owners and owners[sku_id] != product_id:
            return None
        owners[sku_id] = product_id
        qty = float(getattr(line, "qty", 1) if strict else (getattr(line, "qty", 1) or 1))
        if strict and (not math.isfinite(qty) or qty <= 0):
            return None
        shop_unit = ((mapping or {}).get("unit") or "").lower() or None
        line_unit = getattr(line, "unit", None)
        if strict and line_unit not in ("kg", "pcs"):
            return None
        per = line_unit if strict else ("kg" if _weighed_line(product_id) else "pcs")
        pack = _grams((mapping or {}).get("weight_g")) if shop_unit != "kg" else None
        if per == "pcs" and shop_unit == "kg":
            product = repo.get_product(product_id) if product_id else None
            mass = _grams(product.weight_g) if product else None
            if volume_weight_conflict(per, shop_unit, mass, None,
                                      product.name if product else getattr(line, "name", None), None):
                return None
            portion = _grams((mapping or {}).get("weight_g"))
            if strict and store_code == "lenta" and portion:
                if (not math.isfinite(portion) or
                        volume_weight_conflict("kg", "pcs", None, portion, None, mapping.get("raw_name"))):
                    return None
                previous = lenta_portions.setdefault(sku_id, portion)
                if previous != portion:
                    return None
                count, _ = purchase.pieces(qty, shop_unit, None, "pcs", limit=None)
                parts.setdefault(sku_id, []).append((float(count), "lenta_portion"))
                continue
            # SPA уже передаёт пересчитанные строки с unit="kg". Ручная передача
            # присылает штуки. Если масса неизвестна, в ней сохраняем число штук.
            if mass and math.isfinite(mass):
                qty, per = round(qty * mass / 1000, 3), "kg"
                if not math.isfinite(qty) or qty <= 0:
                    return None
            elif strict:
                return None
        if volume_weight_conflict(per, shop_unit, None, pack, None, (mapping or {}).get("raw_name")):
            return None
        if per == "kg" and shop_unit == "kg":
            if strict and store_code == "vkusvill" and (
                qty < vkusvill.MIN_QTY or qty > vkusvill.MAX_QTY or abs(qty - round(qty, 2)) > 1e-9
            ):
                return None
            parts.setdefault(sku_id, []).append((qty, "kg"))
            continue
        if per == "kg" and (not pack or not math.isfinite(pack)):
            return None
        # Без нашего потолка в 30 нажатий: ссылку собирает сеть, и свои пределы
        # (saleLimit Ленты, MAX_QTY ВкусВилла) она держит сама.
        count, _ = purchase.pieces(qty, shop_unit, pack, per, limit=None)
        if strict and store_code == "vkusvill" and count > vkusvill.MAX_QTY:
            return None
        parts.setdefault(sku_id, []).append((float(count), None))
    if not parts:
        return None
    from app.connectors import lenta, vkusvill

    if len(parts) > (lenta.CART_LIMIT if store_code == "lenta" else vkusvill.CART_LIMIT):
        return None
    try:
        # Адрес нужен Ленте, чтобы спросить у себя размер фасовки развесного товара
        # (её карточка отвечает только по точке). Без него количество считается
        # по-старому, одной фасовкой на килограмм, — работает, но грубее.
        place = location.for_store(store_code)
        items: list[tuple[int, float, str | None]] = []
        for sku, rows in parts.items():
            units = {unit for _, unit in rows}
            if len(units) != 1:
                return None
            unit = rows[0][1]
            if store_code == "lenta" and unit == "lenta_portion":
                # Проверяем фактическую порцию и ограничения до создания ссылки.
                # Иначе цена за три порции может превратиться в одну или две.
                rules = lenta._weight_rules(sku, place)
                if not rules or not all(rules.get(key) for key in
                                        ("weight_verified", "pack_verified", "limits_verified")):
                    return None
                if rules.get("pack_g") != lenta_portions[sku]:
                    return None
                total = sum(qty for qty, _ in rows)
                if total < rules["min"] or total > rules["max"] or total % rules["step"]:
                    return None
                items.append((sku, total, None))
                continue
            if store_code == "lenta" and unit == "kg" and len(rows) > 1:
                # Лента продаёт развес порциями: для каждой строки округляем отдельно.
                rules = lenta._weight_rules(sku, place)
                if not rules or not all(rules.get(key) for key in
                                        ("weight_verified", "pack_verified", "limits_verified")):
                    return None
                pack = rules["pack_g"]
                total = sum(max(1, math.ceil(qty * 1000 / pack - 1e-9)) for qty, _ in rows)
                if total < rules["min"] or total > rules["max"] or total % rules["step"]:
                    return None
                items.append((sku, float(total), None))
                continue
            total = sum(qty for qty, _ in rows)
            if store_code == "vkusvill":
                if (total < vkusvill.MIN_QTY or total > vkusvill.MAX_QTY
                        or (unit == "kg" and abs(total - round(total, 2)) > 1e-9)):
                    return None
                if unit == "kg":
                    total = round(total, 2)
            items.append((sku, total, unit))
        if strict and store_code == "lenta":
            return build(items, place, strict=True)
        return build(items, place)
    except Exception as exc:  # noqa: BLE001  — магазин недоступен, это не повод ронять экран
        log.warning("Ссылку на корзину %s получить не удалось: %s", store_code, exc)
        return None


def _weighed_line(product_id) -> bool:
    """Весовой ли эталон строки. Не узнать (нет базы, нет товара) — считаем штучным:
    штука уедет одной штукой, а «весовая» догадка превратила бы её в килограммы."""
    try:
        product = repo.get_product(int(product_id)) if product_id else None
    except Exception:  # noqa: BLE001
        return False
    return bool(product) and is_weighed(product.id, product.unit, product.name)


# ---------- насколько можно верить цифре ----------
CONFIDENT_SCORE = 0.75


def basket_doubts(basket_id: int) -> list[dict]:
    """Сопоставления корзины, в которых есть сомнения.

    Экономию мы считаем по ценам тех товаров, которые сопоставили сами. Если
    «Страчателла» уехала в мороженое, а пюре — в сок, то итоговая цифра красивая,
    но неправдивая. Пока приложение об этом молчало, проверить это было негде.

    Возвращает по строке на каждое сомнительное сопоставление: что с чем связано,
    в каком магазине и что именно не сходится.
    """
    from app.matcher.normalize import similarity
    from app.matcher.quality import doubts

    stores = {s.id: s for s in repo.list_stores()}
    out: list[dict] = []
    for item in repo.basket_items(basket_id):
        product = repo.get_product(item["product_id"])
        if product is None:
            continue
        for store_id, store in stores.items():
            mapping = repo.confirmed_mapping(product.id, store_id)
            if not mapping:
                continue
            # Подтверждённое единой базой уже прошло её правила (штрихкод, мост,
            # равные слова или полное сокращение чека при той же фасовке), а
            # похожесть букв с усечённым именем эталона из чека («Паст простоквашино
            # 2 5») засыпала бы «Результат» ложными сомнениями (критика 17.10.2026). То же у «самой
            # дешёвой строки вида» (app/catalog/produce.py): «Морковь 1 кг» против весовой «Морковь» — 0,74.
            # И у строгой сверки названий (x5.fill_chains): она строже, а «Чипсы lay» против
            # «Чипсы Lays» здесь дало бы сомнение «бренд». И у поиска самой витрины Впрока
            # (app/catalog/vprokfind.py): карточка прошла того же судью, а «Ясно солн хлопья
            # овсян №3» против «Хлопья Ясно солнышко Овсяные №3» похожестью букв не пройдёт.
            if repo.mapping_method(product.id, mapping["id"]) in ("master", "cheapest", "strict", "vprok"):
                continue
            raw = mapping.get("raw_name") or ""
            flags = doubts(product, raw, mapping.get("weight_g"))
            score = round(similarity(product.name, raw), 3)
            if score < CONFIDENT_SCORE:
                flags.append("похожесть названий низкая")
            if not flags:
                continue
            out.append({
                "product_id": product.id,
                "product": product.name,
                "store_code": store.code,
                "store": store.name,
                "matched": raw,
                "score": score,
                "flags": flags,
            })
    return out


def doubts_summary(basket_id: int) -> dict:
    """Сколько позиций корзины опираются на сомнительные сопоставления."""
    rows = basket_doubts(basket_id)
    return {
        "rows": rows,
        "products": len({r["product_id"] for r in rows}),
        "total": len(repo.basket_items(basket_id)),
    }
