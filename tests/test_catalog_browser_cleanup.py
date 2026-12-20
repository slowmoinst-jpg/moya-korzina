"""Браузер сборщика закрывается один раз и при ошибках не теряет их причину."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import homeexit
from app.catalog.crawlers.fixprice import FixPriceCrawler
from app.catalog.crawlers.pyaterochka import PyaterochkaCrawler
from app.catalog.crawlers.samokat import SamokatCrawler
from app.catalog.model import ChainProduct
from app.shopbrowser import store as shopstore
from test_chain_routes import FakePage, PYATEROCHKA_CARD, SAMOKAT_CARD, fake_playwright


CHAINS = ("fixprice", "pyaterochka", "samokat")


@pytest.fixture
def case(request, monkeypatch):
    code = request.param
    card = PYATEROCHKA_CARD if code == "pyaterochka" else SAMOKAT_CARD
    page = FakePage("Продукты", [card])
    manager = fake_playwright(page, {}).sync_playwright()
    browser = manager.chromium.launch()
    context = browser.new_context()
    context.new_page = Mock(return_value=page)
    browser.new_context = Mock(return_value=context)
    browser.close = Mock()
    manager.chromium.launch = Mock(return_value=browser)
    monkeypatch.setitem(sys.modules, "playwright.sync_api",
                        SimpleNamespace(sync_playwright=lambda: manager))
    monkeypatch.setattr(homeexit, "route", lambda chain: (None, ""))
    load = Mock(return_value=None)
    monkeypatch.setattr(shopstore, "load", load)

    if code == "fixprice":
        crawler = FixPriceCrawler()
        product = ChainProduct(sku="test-fixprice", name="Сахар", price=79)
        monkeypatch.setattr(crawler, "_walk", lambda page, progress: iter([product]))
        run = crawler.crawl
        expected_sku = product.sku
    elif code == "pyaterochka":
        crawler = PyaterochkaCrawler(sections=["molochnye-produkty-yaytsa"])
        run = lambda: crawler._crawl_browser(lambda message: None)
        expected_sku = "78001656"
    else:
        crawler = SamokatCrawler(categories=["molochnye-produkty-i-yayca"])
        run = lambda: crawler._crawl_browser(lambda message: None)
        expected_sku = "moloko-samokat-3-2-900-ml"

    monkeypatch.setattr(crawler.pace, "wait", lambda: None)
    return SimpleNamespace(code=code, crawler=crawler, run=run, browser=browser,
                           context=context, page=page, load=load, expected_sku=expected_sku)


@pytest.mark.parametrize("case", CHAINS, indirect=True)
def test_browser_is_closed_once_after_success(case):
    assert [product.sku for product in case.run()] == [case.expected_sku]
    case.browser.close.assert_called_once_with()


@pytest.mark.parametrize("case", CHAINS, indirect=True)
@pytest.mark.parametrize("stage", ["context", "page", "walk"])
@pytest.mark.parametrize("close_fails", [False, True])
def test_browser_is_closed_once_and_original_error_survives(case, monkeypatch, stage, close_fails):
    failure = RuntimeError("crawl failure")
    if stage == "context":
        case.browser.new_context.side_effect = failure
    elif stage == "page":
        case.context.new_page.side_effect = failure
    elif case.code == "fixprice":
        monkeypatch.setattr(case.crawler, "_walk", Mock(side_effect=failure))
    else:
        case.page.evaluate = Mock(side_effect=failure)
    if close_fails:
        case.browser.close.side_effect = RuntimeError("close failure")

    with pytest.raises(RuntimeError) as caught:
        list(case.run())

    assert caught.value is failure
    case.browser.close.assert_called_once_with()


@pytest.mark.parametrize("case", ("pyaterochka", "samokat"), indirect=True)
@pytest.mark.parametrize("close_fails", [False, True])
def test_browser_is_closed_when_loading_the_session_fails(case, close_fails):
    failure = RuntimeError("session load failure")
    case.load.side_effect = failure
    if close_fails:
        case.browser.close.side_effect = RuntimeError("close failure")

    with pytest.raises(RuntimeError) as caught:
        list(case.run())

    assert caught.value is failure
    case.browser.close.assert_called_once_with()
    case.browser.new_context.assert_not_called()


@pytest.mark.parametrize("case", CHAINS, indirect=True)
@pytest.mark.parametrize("close_fails", [False, True])
def test_interrupted_iteration_closes_browser_once(case, close_fails):
    iterator = case.run()
    assert next(iterator).sku == case.expected_sku
    case.browser.close.assert_not_called()
    if close_fails:
        case.browser.close.side_effect = RuntimeError("close failure")

    iterator.close()

    case.browser.close.assert_called_once_with()


@pytest.mark.parametrize("case", CHAINS, indirect=True)
@pytest.mark.parametrize("close_fails", [False, True])
def test_generator_exit_is_preserved(case, close_fails):
    iterator = case.run()
    next(iterator)
    if close_fails:
        case.browser.close.side_effect = RuntimeError("close failure")
    failure = GeneratorExit("stop")

    with pytest.raises(GeneratorExit) as caught:
        iterator.throw(failure)

    assert caught.value is failure
    case.browser.close.assert_called_once_with()


@pytest.mark.parametrize("case", CHAINS, indirect=True)
def test_close_failure_after_success_is_reported(case):
    failure = RuntimeError("close failure")
    case.browser.close.side_effect = failure

    with pytest.raises(RuntimeError) as caught:
        list(case.run())

    assert caught.value is failure
    case.browser.close.assert_called_once_with()


@pytest.mark.parametrize("case", CHAINS, indirect=True)
def test_close_failure_is_not_hidden_by_an_unrelated_outer_exception(case):
    failure = RuntimeError("close failure")
    case.browser.close.side_effect = failure

    try:
        raise ValueError("unrelated outer exception")
    except ValueError:
        with pytest.raises(RuntimeError) as caught:
            list(case.run())

    assert caught.value is failure
    case.browser.close.assert_called_once_with()


@pytest.mark.parametrize("case", CHAINS, indirect=True)
@pytest.mark.parametrize("original_type", [KeyboardInterrupt, SystemExit])
def test_original_system_exception_survives_close_failure(case, original_type):
    failure = original_type("crawl failure")
    case.browser.new_context.side_effect = failure
    case.browser.close.side_effect = RuntimeError("close failure")

    with pytest.raises(original_type) as caught:
        list(case.run())

    assert caught.value is failure
    case.browser.close.assert_called_once_with()


@pytest.mark.parametrize("case", CHAINS, indirect=True)
@pytest.mark.parametrize("close_type", [KeyboardInterrupt, SystemExit])
@pytest.mark.parametrize("during_error", [False, True])
def test_system_exception_from_close_is_not_swallowed(case, close_type, during_error):
    failure = RuntimeError("crawl failure")
    if during_error:
        case.browser.new_context.side_effect = failure
    close_failure = close_type("close failure")
    case.browser.close.side_effect = close_failure

    with pytest.raises(close_type) as caught:
        list(case.run())

    assert caught.value is close_failure
    if during_error:
        assert caught.value.__context__ is failure
    case.browser.close.assert_called_once_with()
