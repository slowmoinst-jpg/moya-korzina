"""Коннектор ВкусВилла поверх его собственного MCP-сервера.

ВкусВилл опубликовал MCP и открыл его без ключей: https://mcp001.vkusvill.ru/mcp.
Это не разобранная вёрстка и не подсмотренный внутренний вызов, а контракт, который
сеть сама предлагает использовать, — поэтому здесь нет ни регулярных выражений по
HTML, ни угадывания схемы.

Что берём:
  vkusvill_products_search  — поиск: id, название, цена, единица измерения;
  vkusvill_product_details  — карточка по id: цена, единица, ссылка;
  vkusvill_cart_link_create — ссылка на готовую корзину (см. cart_link ниже).

Чего у ВкусВилла НЕТ: остатков. Наличие сервер не отдаёт ни в поиске, ни в карточке,
поэтому in_stock мы честно оставляем True и не делаем вид, что знаем больше.

Правила использования, объявленные самим ВкусВиллом: не более 20 позиций в одной
ссылке на корзину и обязательная оговорка, что цены, наличие и состав нужно
уточнять на карточках товаров. Оговорку показывает интерфейс, ограничение в 20
позиций соблюдает cart_link.
"""
from __future__ import annotations

import html
import logging

from app.connectors import mcp_client
from app.connectors.base import Connector, register, similarity
from app.models import Candidate, PriceSnapshot

log = logging.getLogger(__name__)

MCP_URL = "https://mcp.vkusvill.ru/mcp"
SITE_URL = "https://vkusvill.ru"
CART_LIMIT = 20                      # потолок объявлен самим ВкусВиллом
MIN_QTY, MAX_QTY = 0.01, 40.0        # границы количества в одной позиции


def _clean(text: str | None) -> str:
    """«Огурцы "Корнишоны", 300&nbsp;г» -> «Огурцы "Корнишоны", 300 г»."""
    return html.unescape(text or "").replace("\xa0", " ").strip()


def _unit(raw: str | None) -> str:
    """Единица ВкусВилла («кг», «шт») в нашу («kg», «pcs»)."""
    return "kg" if (raw or "").strip().lower().startswith("кг") else "pcs"


def _price(node: dict | None) -> float | None:
    value = (node or {}).get("current")
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


def cart_link(items, location=None) -> str | None:
    """Ссылка на корзину ВкусВилла по списку (id товара, количество).

    Человек открывает её у себя, подтверждает позиции и оформляет заказ сам — своим
    аккаунтом, своей картой, на свой адрес. Ни к его учётной записи, ни к его данным
    мы при этом не прикасаемся.

    Точка (location) второму аргументу нужна не здесь, а Ленте: у неё развесное
    считается фасовками, и размер фасовки она отдаёт только по точке. Подпись общая
    на оба построителя, потому что зовёт их одно место — app/service.cart_link.

    Кэшировать нельзя: каждый вызов создаёт новую ссылку.
    """
    products = []
    for item in items[:CART_LIMIT]:
        # Третьим элементом приходит единица измерения — она нужна Ленте, у которой
        # развесное считается ФАСОВКАМИ своего размера. ВкусВиллу она не нужна: его
        # `q` дробное, и 0,7 кг уезжают как 0,7. Но принять её обязаны — иначе
        # распаковка падает на первой же позиции, и ссылка не собирается вовсе.
        sku, qty = item[0], item[1]
        try:
            sku_id = int(str(sku).strip())
            number = round(float(qty), 2)
        except (TypeError, ValueError):
            continue
        if sku_id <= 0:
            continue
        number = min(max(number, MIN_QTY), MAX_QTY)
        # ПОЛЕ — `id`, А НЕ `xml_id`: ВкусВилл сменил схему инструмента, и прежняя
        # форма ссылку больше не собирает. Замер 15.10.2026 с боевого сервера:
        # {"xml_id": 36296, "q": 1} — «invalid_input: Некорректный массив товаров»,
        # {"id": 36296, "q": 1} — ссылка vkusvill.ru/mobile?basket&share=…. Схема
        # сети теперь та же: item {id:int>0, q:number}. Ошибка была тихой: кнопка
        # падала на список позиций, и казалось, что сеть просто не ответила.
        products.append({"id": sku_id, "q": number})
    if not products:
        return None
    if len(items) > CART_LIMIT:
        log.info("vkusvill: в ссылку влезает %d позиций из %d — остальные придётся отдать второй ссылкой",
                 CART_LIMIT, len(items))
    answer = mcp_client.call_tool(MCP_URL, "vkusvill", "vkusvill_cart_link_create",
                                  {"products": products})
    data = mcp_client.ok_payload(answer) or {}
    link = data.get("link")
    return link if isinstance(link, str) and link.startswith("http") else None


@register("vkusvill")
class VkusvillConnector(Connector):
    code = "vkusvill"
    site_url = SITE_URL
    fallback_sku_prefix = "vkusvill-"

    # --- разбор ответов сервера ---
    def _to_candidate(self, item: dict) -> Candidate | None:
        sku = item.get("id") or item.get("xml_id")
        name = _clean(item.get("name"))
        if not sku or not name:
            return None
        unit = _unit(item.get("unit"))
        return Candidate(
            store_code=self.code,
            sku=str(sku),
            name=name,
            price=_price(item.get("price")),
            unit=unit,
            url=item.get("url") or f"{SITE_URL}/goods/{item.get('slug', '')}-{sku}/",
        )

    # --- контракт ---
    def _search(self, query: str, limit: int) -> list[Candidate]:
        answer = mcp_client.call_tool(MCP_URL, self.code, "vkusvill_products_search",
                                      {"q": query, "page": 1, "mode": "short"},
                                      cache_key=f"search:{query}")
        data = mcp_client.ok_payload(answer) or {}
        found = [c for c in (self._to_candidate(i) for i in data.get("items") or []) if c]
        if not found:
            log.warning("%s: по «%s» MCP ничего не дал — беру data/fallback_prices.csv", self.code, query)
            return self._fallback_search(query, limit)
        for candidate in found:
            candidate.score = similarity(query, candidate.name)
        found.sort(key=lambda c: c.score, reverse=True)
        return found[:limit]

    def _search_barcode(self, barcode: str) -> Candidate | None:
        """Единственная сеть из наших, у которой поиск по штрихкоду — штатный инструмент.

        Сервер отвечает «Товар по штрих-коду не найден», когда такого у него нет:
        это не ошибка, а честный ответ, и мы его так и трактуем.

        Инструмент берёт только EAN-13 (`^\\d{13}$`). GTIN-14 из чека — тот же код с ведущим
        нулём, а с другой длиной сервер отвечал ошибкой, и наряд телефону ждал пустой
        запрос (журнал 09.11.2026).
        """
        from app.matcher.normalize import gtin   # лениво: пакет matcher сам тянет коннекторы

        code = gtin(barcode)
        if not code or code[0] != "0":
            return None
        barcode = code[1:]
        answer = mcp_client.call_tool(MCP_URL, self.code, "vkusvill_product_barcode",
                                      {"barcode": barcode}, cache_key=f"barcode:{barcode}")
        item = mcp_client.ok_payload(answer)
        if not item:
            return None
        candidate = self._to_candidate(item)
        if candidate:
            candidate.ean = barcode
            candidate.score = 1.0        # штрихкод совпал — гадать больше не о чем
        return candidate

    def _get_prices(self, skus: list[str]) -> list[PriceSnapshot]:
        out: list[PriceSnapshot] = []
        missing: list[str] = []
        for sku in skus:
            if sku.startswith(self.fallback_sku_prefix) or not str(sku).isdigit():
                missing.append(sku)          # синтетический артикул из CSV — в MCP его нет
                continue
            answer = mcp_client.call_tool(MCP_URL, self.code, "vkusvill_product_details",
                                          {"id": int(sku)}, cache_key=f"product:{sku}")
            item = mcp_client.ok_payload(answer) or {}
            price = _price(item.get("price"))
            if price is None:
                missing.append(sku)
                continue
            per_kg = price if _unit(item.get("unit")) == "kg" else None
            out.append(PriceSnapshot(
                store_code=self.code,
                sku=str(sku),
                price=price,
                price_per_kg=per_kg,
                in_stock=True,               # остатков ВкусВилл не отдаёт — не выдумываем
                name=_clean(item.get("name")) or None,
            ))
        if missing:
            out.extend(self._fallback_prices(missing))
        return out
