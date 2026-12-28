"""Витрина закрыта, а товары есть — обход обязан сказать, что он НЕПОЛНЫЙ.

Замер 18.10.2026: ночной обход Самоката записался `ok` с двумя товарами, взятыми из
личной базы и чеков, хотя витрина всё это время отвечала страницей защиты ServicePipe.
Полный статус врёт дважды: на экране «Магазины» сеть выглядит обойденной, а плановый
обход считает её свежей и пропускает 12 часов (`store.fresh_chains` принимает только ok).
"""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.catalog import refresh, store  # noqa: E402
from app.catalog.crawlers.pyaterochka import PyaterochkaCrawler  # noqa: E402
from app.catalog.crawlers.samokat import SamokatCrawler  # noqa: E402
from app.catalog.model import ChainProduct, CrawlBlocked  # noqa: E402


@pytest.fixture()
def base(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "path", lambda: str(tmp_path / "catalog.db"))
    store.init()
    return store


@pytest.mark.parametrize("cls,code", [(PyaterochkaCrawler, "pyaterochka"),
                                      (SamokatCrawler, "samokat")])
def test_blocked_showcase_with_rows_from_the_base_is_partial(monkeypatch, base, cls, code):
    crawler = cls([])
    crawler.route_note = ""

    def browser(say):
        raise CrawlBlocked(f"{code}: витрина закрыта защитой ServicePipe")
        yield                                     # генератор, как у настоящего маршрута

    monkeypatch.setattr(crawler, "_crawl_browser", browser)
    monkeypatch.setattr(crawler, "_from_store_products",
                        lambda: iter([ChainProduct(sku="111", name="Товар из чека")]))

    result = refresh.run_chain(crawler)

    assert result["status"] == "partial", "закрытая витрина — не полный обход"
    assert "витрина закрыта" in result["note"]
    assert "баз" in result["note"] or "чеков" in result["note"]
    assert store.fresh_chains(1).get(code) is None, "неполный обход не считается свежим"


@pytest.mark.parametrize("cls", [PyaterochkaCrawler, SamokatCrawler])
def test_a_working_showcase_still_reports_ok(monkeypatch, base, cls):
    crawler = cls([])
    crawler.route_note = ""
    monkeypatch.setattr(crawler, "_crawl_browser",
                        lambda say: iter([ChainProduct(sku="222", name="Товар витрины")]))
    monkeypatch.setattr(crawler, "_from_store_products", lambda: iter([]))

    result = refresh.run_chain(crawler)

    assert result["status"] == "ok"
    assert result["note"] is None


def _pyat_catalog_with_old_observations(base):
    stamp = "2026-01-01T00:00:00.000000"
    base.upsert_products("pyaterochka", [
        ChainProduct(sku="111", name="Молоко 1 л", price=79.9, in_stock=False),
        ChainProduct(sku="222", name="Хлеб 300 г", price=45.0, in_stock=True),
    ], seen_at=stamp)
    return stamp


@pytest.mark.parametrize("reason", ["домашний выход не отвечает", "пауза после проверки"])
@pytest.mark.parametrize("fallback", [True, False])
def test_pyat_missing_route_does_not_retire_unseen_or_invent_stock(monkeypatch, base, reason, fallback):
    from app import homeexit
    from app.catalog.crawlers import pyaterochka

    stamp = _pyat_catalog_with_old_observations(base)
    monkeypatch.setattr(homeexit, "route", lambda chain: (None, reason))
    rows = ([{"sku": "111", "raw_name": "Молоко 1 л", "barcode": None,
              "price": 79.9, "url": "https://5ka.ru/product/moloko--111/"}]
            if fallback else [])
    monkeypatch.setattr(pyaterochka, "store_product_rows", lambda chain: iter(rows))

    result = refresh.run_chain(PyaterochkaCrawler())

    assert result["status"] == ("partial" if fallback else "blocked")
    assert result["seen"] == len(rows) and result["gone"] == 0
    assert base.fresh_chains(1).get("pyaterochka") is None
    products = {p["sku"]: p for p in base.products_of_chain("pyaterochka")}
    assert set(products) == {"111", "222"}
    assert products["111"]["price_seen"] == stamp
    assert products["111"]["in_stock"] == 0


def test_pyat_empty_showcase_with_fallback_is_not_a_complete_crawl(monkeypatch, base):
    _pyat_catalog_with_old_observations(base)
    crawler = PyaterochkaCrawler()
    monkeypatch.setattr(crawler, "_crawl_browser", lambda say: iter([]))
    monkeypatch.setattr(crawler, "_from_store_products", lambda: iter([
        ChainProduct(sku="111", name="Молоко 1 л", price=79.9, price_from_base=True),
    ]))

    result = refresh.run_chain(crawler)

    assert result["status"] == "partial"
    assert result["seen"] == 1 and result["gone"] == 0
    assert len(base.products_of_chain("pyaterochka")) == 2


def test_pyat_base_fallback_does_not_claim_stock_or_refresh_price(monkeypatch, base):
    from app import homeexit
    from app.catalog.crawlers import pyaterochka

    stamp = _pyat_catalog_with_old_observations(base)
    rows = [
        {"sku": "111", "raw_name": "Молоко 1 л", "barcode": None, "price": 39.9, "url": None},
        {"sku": "333", "raw_name": "Сыр 200 г", "barcode": None, "price": 99.0, "url": None},
    ]
    monkeypatch.setattr(pyaterochka, "store_product_rows", lambda chain: iter(rows))
    monkeypatch.setattr(homeexit, "route", lambda chain: (None, "домашний выход не отвечает"))

    result = refresh.run_chain(PyaterochkaCrawler())

    assert result["status"] == "partial" and result["seen"] == 2
    saved = {p["sku"]: p for p in base.products_of_chain("pyaterochka")}
    assert saved["111"]["in_stock"] == 0
    assert saved["111"]["price"] == 79.9
    assert saved["111"]["price_seen"] == stamp
    assert saved["333"]["in_stock"] is None
    assert saved["333"]["price"] is None
    assert saved["333"]["price_seen"] is None


@pytest.mark.parametrize("failure", ["timeout", "http", "no_response", "empty"])
def test_pyat_one_missing_section_does_not_retire_unseen(monkeypatch, base, failure):
    from app import homeexit
    from app.catalog.crawlers import pyaterochka
    from app.shopbrowser import store as shopstore
    from test_chain_routes import FakePage, PYATEROCHKA_CARD, fake_playwright

    _pyat_catalog_with_old_observations(base)

    class Page(FakePage):
        def goto(self, url, **kwargs):
            self.missing = "/missing/" in url
            if self.missing and failure == "timeout":
                raise TimeoutError("страница не ответила")
            if self.missing and failure == "no_response":
                return None
            status = 503 if self.missing and failure == "http" else 200
            return SimpleNamespace(status=status)

        def evaluate(self, script):
            return [] if self.missing and failure == "empty" else [PYATEROCHKA_CARD]

    page = Page("Каталог", [])
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_playwright(page, {}))
    monkeypatch.setattr(homeexit, "route", lambda chain: (None, ""))
    monkeypatch.setattr(shopstore, "load", lambda chain: None)
    monkeypatch.setattr(pyaterochka, "blocked_page", lambda page: None)
    crawler = PyaterochkaCrawler(sections=["working", "missing"])
    monkeypatch.setattr(crawler.pace, "wait", lambda: None)
    monkeypatch.setattr(crawler, "_from_store_products", lambda: iter([]))

    result = refresh.run_chain(crawler)

    assert result["status"] == "partial"
    assert result["seen"] == 1 and result["gone"] == 0
    assert "missing" in result["note"]
    assert {p["sku"] for p in base.products_of_chain("pyaterochka")} == {"111", "222", "78001656"}
