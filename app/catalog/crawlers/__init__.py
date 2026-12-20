"""Сборщики каталогов по сетям и общие для них мелочи: темп, sitemap, HTTP.

Что известно о каждой сети (разведка 16.09.2026 с сервера в России, подробности —
в docs/design/catalog-2026-09-16.md):

  Магнит     — JSON-шлюз витрины magnit.ru/webgate: дерево категорий, товары
               категории страницами по 50; каталог зависит от магазина (storeCode).
  Лента      — полный перечень из sitemap (~80 тыс. id), подробности — карточкой
               через MCP по одной; сайт за Qrator, но sitemap отдаётся свободно.
  ВкусВилл   — перечень из sitemap (~13,6 тыс.), подробности — карточкой через MCP.
  Дикси      — поисковый движок Diginetica, которым живёт сайт: страницы по 400,
               перечисление по единицам измерения и брендам; цен и наличия там нет.
  Fix Price  — только через НАШ браузер: простому запросу витрина отдаёт заглушку
               в 1,8 КБ, окну — страницу с ценами. Товары лежат в состоянии Nuxt,
               по 24 на страницу раздела (замер 20.09.2026).
  Пятёрочка  — сайт и API закрыты антиботом ServicePipe даже с российского адреса:
               витрина берётся только браузером через домашний выход владельца
               (app/homeexit.py), добор — из чеков и прайса.
  Самокат    — то же: ServicePipe на сайте и на API; витрина — через домашний
               выход владельца, добор — из чеков и прайса.
"""
from __future__ import annotations

from contextlib import contextmanager
import logging
import re
import time
import xml.etree.ElementTree as ET
from typing import Iterator

import requests

from app import config, homeexit
from app.catalog.model import CrawlBlocked, Crawler

log = logging.getLogger(__name__)

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")


@contextmanager
def closing_browser(browser):
    """Закрыть браузер и сохранить исходную ошибку обхода."""
    try:
        yield browser
    except BaseException:
        try:
            browser.close()
        except Exception:
            log.warning("Не удалось закрыть браузер после ошибки обхода", exc_info=True)
        raise
    else:
        browser.close()


class Pace:
    """Не чаще N запросов в секунду. Одна на сборщик, ждёт перед каждым запросом.

    С `chain` темп общий с коннекторами той же сети и с другими процессами
    (app/connectors/cache.reserve): ночной обход и живой поиск на экране иначе
    ходили бы в одну сеть каждый в своём темпе, вдвое чаще разрешённого.

    Сеть, которая ходит через домашний выход владельца, идёт ещё реже: потолок
    берётся как min(общий, домашний) правилом app/homeexit.pace_rps. Через дом идёт
    адрес владельца, и сеть, заподозрив его, покажет проверку ему самому, в его
    браузере. До 18.10.2026 правило знали только коннекторы (cache.throttle), а
    сборщики шли общим темпом — то есть витрина Дикси листалась через дом вдвое чаще
    разрешённого. Теперь правило одно и живёт здесь.

    ПРАВИЛО rps. Положительный rps — свой темп, он не перебивается ни общим, ни
    домашним потолком. Ноль и отрицательное считаются «темп не задан»: ноль запросов
    в секунду — не темп, а остановка, и такого вызова в коде нет. Так `rps=0.0` не
    может тихо снять домашний потолок (adversarial-проверка 18.10.2026, F4): «не
    задан» значит «общий потолок и, для сети домашнего выхода, ещё и домашний».
    """

    def __init__(self, rps: float | None = None, chain: str | None = None) -> None:
        wanted = float(rps or 0)
        explicit = wanted > 0
        rate = wanted if explicit else float(config.get("catalog.rate_limit_rps") or 1.0)
        if chain and not explicit:
            rate = homeexit.pace_rps(chain, rate)
        self.gap = 1.0 / max(rate, 0.05)
        self.last = 0.0
        self.chain = chain or None

    def wait(self) -> None:
        if self.chain:
            from app.connectors.cache import reserve

            delay = reserve(self.chain, self.gap)
            if delay > 0:
                time.sleep(delay)
            self.last = time.time()
            return
        delta = time.time() - self.last
        if delta < self.gap:
            time.sleep(self.gap - delta)
        self.last = time.time()


# Сколько раз пробовать и с какой паузой, когда сеть отвечает отказом.
#
# ПОЧЕМУ ЭТО ВООБЩЕ ЕСТЬ — измерено 19.09.2026 на Дикси, и это стоило целого
# неверного вывода. Его карта товаров сперва отдалась (200, 1,35 МБ), а через
# полтора десятка быстрых запросов подряд начала отвечать 403 НА ВСЁ, включая ту
# самую карту. Мы записали это как «сеть закрылась». Повторный замер с паузой в
# четыре секунды: пять запросов из пяти — 200, по 1,35 МБ, за десятую долю секунды.
#
# То есть 403 бывает не запретом, а просьбой сбавить темп, и отличить одно от
# другого можно единственным способом — подождать и попробовать ещё раз. Один
# отказ больше не считается приговором: приговор выносится после RETRIES попыток.
RETRIES = 4
BACKOFF_SEC = (2.0, 5.0, 12.0)      # паузы между попытками, дальше — последняя
THROTTLED = (403, 429, 500, 502, 503, 504)


def _retry_after(response: requests.Response, default: float) -> float:
    """Сеть может сама сказать, сколько ждать. Сказала — слушаемся её, а не себя."""
    raw = (response.headers.get("Retry-After") or "").strip()
    try:
        asked = float(raw)
    except ValueError:
        return default
    # Потолок в минуту: заголовок бывает и на час, а обход столько не ждёт.
    return max(default, min(asked, 60.0))


def http_get(url: str, pace: Pace | None = None, timeout: float = 60.0,
             retries: int = RETRIES, **kwargs) -> requests.Response:
    """GET с браузерным UA и повтором при отказе.

    401 — это «нужен ключ», ждать бессмысленно, отказ сразу. Остальные отказы из
    THROTTLED пробуются заново с растущей паузой: чаще всего это темп, а не запрет.
    Кончились попытки — наружу CrawlBlocked, и сеть в этот обход пропускается.
    """
    return http_request("GET", url, pace, timeout, retries, **kwargs)


def http_post(url: str, pace: Pace | None = None, timeout: float = 60.0,
              retries: int = RETRIES, **kwargs) -> requests.Response:
    """POST с теми же повторами, что и GET.

    Шлюз Магнита принимает список товаров только POST-ом, и до 26.09.2026 этот
    запрос шёл мимо повторов: первый же 429 объявлял сеть закрытой, хотя на Дикси
    тот же ответ оказался просьбой сбавить темп, а 5xx записывал обход упавшим.
    """
    return http_request("POST", url, pace, timeout, retries, **kwargs)


def http_request(method: str, url: str, pace: Pace | None = None, timeout: float = 60.0,
                 retries: int = RETRIES, **kwargs) -> requests.Response:
    """Запрос с браузерным UA и повтором при отказе — общий для GET и POST."""
    send = requests.post if method.upper() == "POST" else requests.get
    headers = {"User-Agent": USER_AGENT, "Accept": kwargs.pop("accept", "*/*")}
    headers.update(kwargs.pop("headers", None) or {})
    last = ""
    for attempt in range(max(1, retries)):
        if pace:
            pace.wait()
        try:
            response = send(url, headers=headers, timeout=timeout, **kwargs)
        except requests.RequestException as exc:
            last = f"{type(exc).__name__}: {exc}"
        else:
            if response.status_code == 401:
                raise CrawlBlocked(f"{url}: ответ 401 — нужен ключ, ждать нечего")
            if response.status_code not in THROTTLED:
                response.raise_for_status()
                return response
            last = f"ответ {response.status_code}"
            if attempt + 1 < retries:
                pause = _retry_after(response, BACKOFF_SEC[min(attempt, len(BACKOFF_SEC) - 1)])
                log.info("%s: %s — жду %.0f с и пробую снова (%d из %d)",
                         url, last, pause, attempt + 2, retries)
                time.sleep(pause)
                continue
        if attempt + 1 < retries:
            pause = BACKOFF_SEC[min(attempt, len(BACKOFF_SEC) - 1)]
            log.info("%s: %s — жду %.0f с и пробую снова (%d из %d)",
                     url, last, pause, attempt + 2, retries)
            time.sleep(pause)
    raise CrawlBlocked(f"{url}: {last} после {retries} попыток с паузами")


def sitemap_locs(index_url: str, pace: Pace | None = None, pick: re.Pattern | None = None
                 ) -> Iterator[str]:
    """Адреса из sitemap: индекс → вложенные карты → loc. pick отбирает вложенные карты."""
    root = ET.fromstring(http_get(index_url, pace).content)
    children = [el.text.strip() for el in root.iter() if el.tag.endswith("}loc") and el.text]
    if root.tag.endswith("}urlset"):
        yield from children
        return
    for child in children:
        if pick and not pick.search(child):
            continue
        sub = ET.fromstring(http_get(child, pace).content)
        for el in sub.iter():
            if el.tag.endswith("}loc") and el.text:
                yield el.text.strip()


# Слова, которыми сеть говорит «это не витрина, а страница защиты». Замер 18.10.2026
# через домашний выход владельца: 5ka.ru отдаёт «Проблемы со связью. Проверьте настройки
# интернета и VPN … IP: <IP домашнего выхода>» (200, 1,8 КБ), samokat.ru — «Forbidden» (403, 1,3 КБ).
# Обе страницы называют IP, с которого пришёл запрос, и обе — не каталог.
BLOCK_WORDS = (
    "servicepipe",
    "проверьте настройки интернета и vpn",
    "если вы считаете блокировку ложной",
    "if you are not a bot",
    "forbidden",
    "доступ ограничен",
    "пройдите проверку",
    "разверните картинку",
)

# Сколько ждать, пока страница защиты нарисует свой текст. Замер 18.10.2026: сразу
# после domcontentloaded у 5ka в body НОЛЬ символов, а через три секунды — 321, и в них
# та самая фраза. Поэтому одной проверки сразу после перехода мало: обход всех разделов
# подряд уходил в «витрина пуста» вместо «витрина закрыта», молча и без паузы источнику.
BLOCK_SETTLE_MS = 3000


def blocked_page(page, settle_ms: int = BLOCK_SETTLE_MS) -> str | None:
    """Страница защиты вместо витрины? Возвращает найденное слово-признак или None.

    Читает видимый текст, а если он ещё пуст (страница защиты рисуется скриптом) —
    ждёт до `settle_ms` короткими шагами. Кроме текста смотрит и разметку: у Самоката
    «Forbidden» лежит в <h1>, у Пятёрочки фраза про VPN появляется в body.
    """
    text = ""
    waited = 0
    step = 500
    while True:
        try:
            text = page.inner_text("body") or ""
        except Exception:  # noqa: BLE001 — страница ещё не готова: подождём
            text = ""
        if len(text.strip()) >= 40 or waited >= settle_ms:
            break
        page.wait_for_timeout(step)
        waited += step
    haystack = text.lower()
    for word in BLOCK_WORDS:
        if word in haystack:
            return word
    try:
        html = (page.content() or "").lower()
    except Exception:  # noqa: BLE001 — разметку не отдали: текста достаточно
        return None
    for word in ("servicepipe", "если вы считаете блокировку ложной", "if you are not a bot"):
        if word in html:
            return word
    return None


# Признак весового товара в ЛАТИНСКОМ названии из адреса карты сайта: сети группы X5
# пишут в слаге «vesovoj»/«vesovaya» (весовой). Кириллический sold_by_weight этого не
# знает, и без этой проверки весовой товар считался бы штучным.
_LATIN_WEIGHED = "vesov"

# Дробь в адресе теряет запятую: «…-roal-1-5l» → «roal 1 5l», и parse_weight читал «5l»
# (замер 08.11.2026: около 3 900 строк Перекрёстка и Впрока весили 5 л вместо 1,5 л).
# Дробь — «0 7l» после пробела («viski 40 0 7l» = 40 %, 0,7 л) и «1 5l» после слова.
# Хвост «1l»/«1kg» не трогаем: «kefir 1 1kg» — это 1 %, 1 кг, «12 0 1l» — и 0,1 л, и 12,0 %, 1 л.
_SLUG_DECIMAL = re.compile(r"(?:(?<=\s)(0)|(?<=[a-z]\s)([1-9])) (?!1(?:l|kg)\b)(\d{1,3})(l|kg)\b")


def slug_size(name: str) -> tuple[float | None, str | None]:
    """Фасовка и единица для названия, собранного из адреса карты сайта.

    ЗАЧЕМ (живой замер 18.10.2026). У Перекрёстка, Впрока и Монетки имя собирается из
    адреса («maslo-slivochnoe-…-500g» → «maslo slivochnoe … 500g»), и сборщики не
    разбирали из него ни фасовку, ни единицу: 214 021 строка без веса и без единицы.
    Фасовка нужна НАРЯДУ: по ней считается, сколько упаковок класть в корзину сети,
    и она едет в привязку человека. Замер: у владельца 140 привязок METRO и ни одной
    с весом.

    Разбор уже умеет латиницу: parse_weight читает «500g», «750ml», «1kg», «1 l».
    Весовой товар узнаём по «vesov» в слаге — иначе «sahar 1kg» (пачка килограмм)
    стал бы весовым.

    ЕДИНИЦА — ТОЛЬКО КОГДА ОНА ИЗВЕСТНА: «pcs» при названной фасовке (это штучный
    товар), «kg» при слове «весов…». Название без того и другого ничего не говорит о
    единице, и выдуманное «pcs» заставило бы сопоставление считать весовой товар
    штучным (compatible сверяет единицы) — лучше оставить пусто.
    """
    from app.matcher.normalize import parse_weight, sold_by_weight

    text = (name or "").lower()
    if sold_by_weight(text) or _LATIN_WEIGHED in text:
        return None, "kg"
    text = _SLUG_DECIMAL.sub(lambda m: f"{m[1] or m[2]}.{m[3]}{m[4]}", text)
    weight, _ = parse_weight(text)
    return (weight or None), ("pcs" if weight else None)


# Строки товаров сети из базы: артикул, имя, штрихкод (он лежит в store_products.ean),
# адрес карточки и ПОСЛЕДНЯЯ цена. Колонки is_current в store_prices нет и не было, а
# штрихкод берётся из ean — прежний запрос звал is_current и падал, из-за чего добор из
# чеков не работал вовсе (тест подменял базу целиком и этого не видел).
STORE_PRODUCTS_SQL = (
    "SELECT sp.sku, sp.raw_name, sp.ean AS barcode, sp.url, p.price "
    "FROM store_products sp "
    "LEFT JOIN (SELECT store_product_id, price, MAX(fetched_at) AS at "
    "FROM store_prices GROUP BY store_product_id) p "
    "ON p.store_product_id = sp.id "
    "WHERE sp.store_id=?"
)


def store_product_rows(chain: str) -> Iterator[dict]:
    """Товары сети из store_products: из базы КАЖДОГО человека и из общей базы.

    ЗАЧЕМ ЭТОТ ПОМОЩНИК (разрыв найден 18.10.2026). Обходчик каталога работает с
    ОБЩЕЙ базой (data/basket.db), а закладка «Забрать цены» (docs/grab-prices.src.js)
    и чеки человека кладут товары сети в базу ЕГО рабочего места
    (data/users/<номер>/basket.db). Маршрут «добор известных товаров из базы» читал
    только текущую базу — то есть общую, — и видел там 0 товаров: единый каталог
    Самоката и Пятёрочки оставался пустым, а реальный заказ владельца повторять было
    нечем. Замер: в общей базе 0 товаров сети, в базе владельца 6.

    Общая база нужна не меньше рабочих мест: часть товаров приходит в неё из чеков и
    прайс-пакетов.

    ПОЧЕМУ ОДНА ФУНКЦИЯ НА ОБЕ СЕТИ. Своё чтение в каждом сборщике уже разъезжалось бы
    так же, как расходились Python и SQL у правила заглушек
    (app/catalog/model.placeholder_sql): правил два, а сеть одна.

    Порядок — общая база, потом рабочие места; повтор артикула не отдаём: один и тот
    же товар лежит и в личной базе, и в общей, а каталогу он нужен один раз. База,
    которая не открылась, обход не роняет: пишем в журнал и идём дальше. База, бывшая
    активной ДО вызова, возвращается на место в finally — исключение в одной базе не
    оставляет приложение в чужой.
    """
    from app import repo, users

    previous = users.current()
    seen: set[str] = set()
    try:
        for phone in [None, *users.list_workspaces()]:
            try:
                if phone is None:
                    users.deactivate()          # общая база
                else:
                    users.activate(phone)
                store = repo.get_store(chain)
                if not store:
                    continue
                with repo.get_conn() as conn:
                    rows = conn.execute(STORE_PRODUCTS_SQL, (store.id,)).fetchall()
            except Exception as exc:  # noqa: BLE001 — одна база не повод бросить обход
                log.warning("каталог %s: база %s не прочиталась: %s — пропускаю",
                            chain, phone or "общая", exc)
                continue
            finally:
                users.deactivate()
            for row in rows:
                # dict, а не sqlite3.Row: соединение к этому моменту закрыто, а строку
                # читает сборщик уже в своём коде.
                data = dict(row)
                sku = str(data.get("sku") or "")
                if not sku or sku in seen:
                    continue
                seen.add(sku)
                yield data
    finally:
        if previous is None:
            users.deactivate()
        else:
            users.activate(previous)


def registry() -> dict[str, type[Crawler]]:
    """Код сети → класс сборщика. Импорт ленивый, чтобы один сломанный модуль не ронял все."""
    from app import chains
    from app.catalog.crawlers.dixy import DixyCrawler
    from app.catalog.crawlers.fixprice import FixPriceCrawler
    from app.catalog.crawlers.lenta import LentaCrawler
    from app.catalog.crawlers.magnit import MagnitCrawler
    from app.catalog.crawlers.metro import MetroCrawler
    from app.catalog.crawlers.monetka import MonetkaCrawler
    from app.catalog.crawlers.perekrestok import PerekrestokCrawler
    from app.catalog.crawlers.pyaterochka import PyaterochkaCrawler
    from app.catalog.crawlers.samokat import SamokatCrawler
    from app.catalog.crawlers.vkusvill import VkusvillCrawler
    from app.catalog.crawlers.vprok import VprokCrawler

    return {c.code: c for c in (MagnitCrawler, DixyCrawler, VkusvillCrawler, LentaCrawler,
                                MetroCrawler, PerekrestokCrawler, VprokCrawler, MonetkaCrawler,
                                FixPriceCrawler, PyaterochkaCrawler, SamokatCrawler)
            if chains.is_active(c.code)}


def make(code: str, points: list | None = None) -> Crawler:
    """Сборщик сети, настроенный на точки людей.

    Точки приходят из app/places.py — их подбирают к адресам рабочих мест. Сеть,
    у которой точек не бывает (ВкусВилл, Дикси — один ответ на всю страну),
    получает сборщик как раньше, без аргументов.

    Магниту точек можно много: ассортимент у него в каждом магазине свой, и обойти
    надо каждую. Ленте — одну: перечень товаров она отдаёт общий на страну в
    sitemap, а от хаба зависят только карточки, и второй хаб удвоил бы запросы, не
    добавив каталогу ни строки.

    Принимаем и точки с атрибутом code, и просто строки кодов (так зовёт
    дочерний процесс обхода app/catalog/chain_process.py).
    """
    cls = registry().get(code)
    if not cls:
        raise KeyError(f"для сети «{code}» сборщика нет")
    codes = [str(p) if isinstance(p, str) else str(getattr(p, "code", "")).strip()
             for p in (points or [])]
    codes = [c for c in codes if c]
    if not codes:
        return cls()
    if code in ("magnit", "metro", "pyaterochka", "samokat"):
        # У них ассортимент и остаток свои в каждой точке, значит обойти надо каждую.
        return cls(codes)
    if code == "lenta":
        return cls(codes[0])
    return cls()
