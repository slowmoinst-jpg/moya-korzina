"""Общие типы данных. Контракт между коннекторами, матчером, оптимизатором и UI."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Product:
    id: int | None
    name: str
    brand: str | None = None
    barcode: str | None = None      # EAN-13 — самый надёжный ключ сопоставления
    weight_g: float | None = None
    unit: str = "pcs"          # 'pcs' | 'kg'
    category: str | None = None
    active: bool = True


@dataclass
class Store:
    id: int
    code: str
    name: str
    delivery_fee: float = 0.0
    free_delivery_from: float = 0.0
    min_order: float = 0.0
    connector_type: str = "stub"


@dataclass
class Card:
    id: int | None
    bank: str
    name: str


@dataclass
class Offer:
    id: int | None
    card_id: int
    store_id: int
    percent: float
    cap_rub: float
    min_check_rub: float = 0.0
    valid_from: str | None = None
    valid_to: str | None = None
    requires_activation: bool = False
    activated: bool = True
    cap_used: float = 0.0

    @property
    def cap_left(self) -> float:
        return max(0.0, self.cap_rub - self.cap_used)

    def is_valid_on(self, day: str | None = None) -> bool:
        day = day or datetime.now().strftime("%Y-%m-%d")
        if self.requires_activation and not self.activated:
            return False
        if self.valid_from and day < self.valid_from:
            return False
        if self.valid_to and day > self.valid_to:
            return False
        return True


@dataclass
class Candidate:
    """Кандидат из каталога магазина — результат connector.search()."""
    store_code: str
    sku: str
    name: str
    price: float | None = None
    weight_g: float | None = None
    unit: str | None = None
    url: str | None = None
    score: float = 0.0          # похожесть на эталон, 0..1
    ean: str | None = None


@dataclass
class PriceSnapshot:
    """Снимок цены — результат connector.get_prices()."""
    store_code: str
    sku: str
    price: float
    price_per_kg: float | None = None
    in_stock: bool = True
    fetched_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    name: str | None = None
    # Откуда цена: None — с витрины сети сейчас; "fallback" — справочная из
    # data/fallback_prices.csv. Без отметки справочная цена со временем «сейчас»
    # неотличима от живой, и сбой сети молча подменял бы живую цену выдуманной.
    source: str | None = None


@dataclass
class BasketLine:
    """Строка корзины, обогащённая ценами по магазинам: prices[store_code] -> цена за qty единиц."""
    product_id: int
    name: str
    unit: str
    qty: float
    prices: dict[str, float] = field(default_factory=dict)     # store_code -> цена позиции целиком
    in_stock: dict[str, bool] = field(default_factory=dict)
    notes: dict[str, str] = field(default_factory=dict)        # store_code -> как получена цена
    # store_code -> поправка ТОЛЬКО ДЛЯ ВЫБОРА (другая фасовка), в оплату не входит
    adjust: dict[str, float] = field(default_factory=dict)
    title: str = ""    # название для глаз человека; name — эталон, по нему ищут и сопоставляют
    fallback: dict[str, int] = field(default_factory=dict)    # store_code -> id запасного товара
    skus: dict[str, str] = field(default_factory=dict)        # артикулы, по которым посчитана цена


@dataclass
class VariantLine:
    store_code: str
    store_name: str
    card_id: int | None
    card_name: str | None
    product_id: int
    product_name: str
    qty: float
    price: float               # стоимость позиции целиком (цена * qty)
    discount: float = 0.0      # доля кэшбэка, отнесённая на позицию
    note: str | None = None    # как получена цена, если она не равна цене полки
    expected_product_id: int | None = None  # какой товар этой сети использован в расчёте
    expected_sku: str | None = None          # артикул из снимка цены этого товара


@dataclass
class StoreBreakdown:
    store_code: str
    store_name: str
    subtotal: float
    delivery: float
    discount: float
    total: float
    card_id: int | None = None
    card_name: str | None = None
    offer_id: int | None = None
    lines: list[VariantLine] = field(default_factory=list)
    below_min_order: bool = False


@dataclass
class Variant:
    """Один вариант разбиения корзины."""
    stores: list[StoreBreakdown]
    total: float               # «К оплате»: сумма итогов магазинов — деньги, которые им заплатят
    baseline: float
    penalty: float = 0.0       # штраф за лишние заказы: как и handover, только в выбор варианта
    handover: float = 0.0      # во что обходится завести эту корзину в магазины руками
    missing_products: list[str] = field(default_factory=list)
    # Поправка на фасовку: штучные позиции с другой граммовкой, приведённые к весу
    # эталона. Как и handover, в оплату не входит — только в сравнение вариантов.
    pack_extra: float = 0.0

    @property
    def savings_rub(self) -> float:
        """Экономия в рублях: база минус итог — разность двух чисел на экране.

        Ни поправка на фасовку (pack_extra), ни штраф за лишний заказ (penalty) сюда
        не входят: они про выбор варианта, а экономия, которая не сходится с базой и
        «Заплатим», читается враньём. Штраф до 17.10.2026 сидел в total и съедал
        экономию на 150 ₽ за каждый заказ сверх первого.
        """
        return round(self.baseline - self.total, 2)

    @property
    def savings_pct(self) -> float:
        return round(self.savings_rub / self.baseline * 100, 2) if self.baseline else 0.0

    @property
    def title(self) -> str:
        return " + ".join(s.store_name for s in self.stores)

    @property
    def effort_total(self) -> float:
        """Итог с учётом ручной работы — по нему варианты и сравниваются между собой.

        Наружу как «сколько заплатить» НЕ показывается: рубли за перебивание корзины
        человек никому не отдаёт. Но и не учитывать их нельзя — иначе расчёт бодро
        отправит в третий магазин ради сорока рублей, где уйдёт четверть часа.
        Туда же поправка на фасовку (pack_extra): 800 г вместо килограмма дешевле на
        полке, но не за килограмм. И штраф за лишний заказ (penalty): второй заказ —
        это вторая доставка и второе ожидание курьера, а не деньги магазину.
        """
        return round(self.total + self.penalty + self.handover + self.pack_extra, 2)


@dataclass(frozen=True)
class Location:
    """Где находится клиент. Параметр запроса, а не настройка приложения.

    Цена и наличие у сетей свои в каждой точке, и различие не косметическое:
    у Ленты одно и то же молоко стоит 90,99 ₽ на Ходынском бульваре и 91,99 ₽
    в Екатеринбурге, причём различается даже глубина акции (−27 % против −16 %).
    У Магнита из одного и того же адреса коктейль стоит 175,99 ₽ в Краснодаре
    и 169 ₽ в Зеленограде, а молока «Кубанский молочник» в московском магазине
    нет вовсе. Значит спрашивать цены «вообще» нельзя — только за конкретного
    человека по его адресу.

    Пустое место (без адреса и без кода точки) ложно: коннектор по нему видит,
    что спрашивать нечего, и берёт запасное значение из config.yaml.
    """
    address: str | None = None       # «Москва, Ходынский бульвар 4»
    store_id: str | None = None      # код точки; надёжнее адреса — его сервер разбирает сам
    shop_type: str | None = None     # формат точки у Магнита: ME, MM, DG, GM, MC…
    delivery: bool = True            # цены доставки или самовывоза — они разные
    latitude: float | None = None     # координаты выбранного адреса, если известны
    longitude: float | None = None

    def __bool__(self) -> bool:
        # Даже неполная пара — явно заданное место, её нельзя заменить точкой из config.
        return bool(self.address or self.store_id or self.latitude is not None or self.longitude is not None)

    @property
    def key(self) -> str:
        """Часть ключа кэша.

        Без неё цены одной точки достались бы клиенту другой — молча и
        правдоподобно, потому что цена чужого города выглядит как настоящая.
        """
        parts = [
            str(self.store_id or ""),
            str(self.address or ""),
            str(self.shop_type or ""),
            "d" if self.delivery else "p",
        ]
        if self.latitude is not None or self.longitude is not None:
            parts.extend((str(self.latitude), str(self.longitude)))
        return "|".join(parts)
