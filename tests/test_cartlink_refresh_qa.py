"""Порядок завершения фоновых ссылок без вызовов сети и настоящих баз."""
import json
import threading
from types import SimpleNamespace

import pytest

from app import cartplan, cartrun, handover, repo, users
from app.carttotal import Total


def test_sync_resolves_connectors_before_starting_any_background_link(monkeypatch):
    from app.web import spa_api

    calls = []

    def road(code):
        calls.append(("road", code))
        return cartrun.PHONE

    def attach(phone, code, basket, stamp):
        calls.append(("start", code))
        return True

    monkeypatch.setattr(cartrun, "networks", lambda: ["lenta", "metro"])
    monkeypatch.setattr(cartrun, "road", road)
    monkeypatch.setattr(cartrun, "attach_link_bg", attach)
    assert spa_api._auto_start_server_carts("test", 1, "current") == ["lenta"]
    assert calls == [("road", "lenta"), ("road", "metro"), ("start", "lenta")]


def test_sync_keeps_other_stores_if_a_connector_could_not_load(monkeypatch):
    from app.web import spa_api

    def road(code):
        if code == "metro":
            raise ImportError("partially initialized module")
        return cartrun.PHONE

    monkeypatch.setattr(cartrun, "networks", lambda: ["metro", "lenta"])
    monkeypatch.setattr(cartrun, "road", road)
    monkeypatch.setattr(cartrun, "attach_link_bg", lambda *args: True)
    assert spa_api._auto_start_server_carts("test", 1, "current") == ["lenta"]


@pytest.fixture
def harness(monkeypatch):
    state = {"rows": {}, "active": 1, "stamps": {1: "new", 2: "other"}, "workers": [],
             "build": lambda code, lines: SimpleNamespace(link="https://lenta.test/new", note="готово")}

    def get_setting(key, default=None):
        if key == cartrun.KEY:
            return json.dumps(state["rows"], ensure_ascii=False)
        if key == "basket:last":
            return str(state["active"])
        return default

    def set_setting(key, value):
        assert key == cartrun.KEY
        state["rows"] = json.loads(value)

    class Connection:
        def execute(self, sql, params=()):
            if sql.startswith("INSERT INTO settings"):
                set_setting(*params)
            else:
                assert sql == "BEGIN IMMEDIATE"
        def commit(self):
            pass
        def close(self):
            pass

    class Thread:
        def __init__(self, *, target, name, daemon):
            self.target = target
        def start(self):
            state["workers"].append(self.target)

    monkeypatch.setattr(cartrun.threading, "Thread", Thread)
    monkeypatch.setattr(users, "activate", lambda phone: None)
    monkeypatch.setattr(users, "deactivate", lambda: None)
    monkeypatch.setattr(repo, "get_setting", get_setting)
    monkeypatch.setattr(repo, "set_setting", set_setting)
    monkeypatch.setattr(repo, "get_conn", Connection)
    monkeypatch.setattr(repo, "list_baskets", lambda: [{"id": 1}, {"id": 2}])
    monkeypatch.setattr(repo, "get_store", lambda code: SimpleNamespace(name="Лента"))
    monkeypatch.setattr(cartrun, "stamp_of", lambda bid: state["stamps"][bid])
    monkeypatch.setattr(cartrun, "_lines", lambda code, bid: [SimpleNamespace(product_id=1)])
    monkeypatch.setattr(cartrun, "_basket", lambda bid: {"id": bid, "name": "Тест"})
    monkeypatch.setattr(cartrun, "road", lambda code: cartrun.PHONE)
    monkeypatch.setattr(cartrun, "_ours", lambda lines: (None, None))
    monkeypatch.setattr(cartplan, "build", lambda code, lines, force: SimpleNamespace(lines=lines, unknown=[]))
    monkeypatch.setattr(handover, "for_store", lambda code, lines: state["build"](code, lines))

    def put(row):
        state["rows"][row.code] = row.as_dict()
    state["put"] = put
    return state


def start(h, stamp="new"):
    assert cartrun.attach_link_bg("test", "lenta", 1, stamp)
    return h["workers"].pop(0)


def test_new_link_replaces_unchanged_old_done_for_same_basket(harness):
    harness["put"](cartrun.Row(code="lenta", state=cartrun.DONE, by=cartrun.SERVER,
                               basket_id=1, stamp="old", link="https://lenta.test/old"))
    start(harness)()
    result = cartrun.get("lenta")
    assert (result.basket_id, result.stamp, result.link) == (1, "new", "https://lenta.test/new")


def test_result_for_previous_composition_is_discarded_after_edit(harness):
    def slow(code, lines):
        harness["stamps"][1] = "newer"
        return SimpleNamespace(link="https://lenta.test/old", note="старый ответ")
    harness["build"] = slow
    start(harness)()
    assert cartrun.get("lenta") is None


def test_result_is_discarded_after_switching_active_basket(harness):
    def slow(code, lines):
        harness["active"] = 2
        return SimpleNamespace(link="https://lenta.test/old", note="другая корзина")
    harness["build"] = slow
    start(harness)()
    assert cartrun.get("lenta") is None


def test_new_phone_report_is_not_replaced(harness):
    harness["put"](cartrun.Row(code="lenta", state=cartrun.DONE, by=cartrun.SERVER,
                               basket_id=1, stamp="old", link="https://lenta.test/old"))
    phone = cartrun.Row(code="lenta", state=cartrun.DONE, by=cartrun.DEVICE,
                        basket_id=2, stamp="other", note="новый отчёт телефона", landed=["хлеб"])
    def slow(code, lines):
        harness["put"](phone)
        return SimpleNamespace(link="https://lenta.test/new", note="фоновый ответ")
    harness["build"] = slow
    start(harness)()
    assert cartrun.get("lenta").as_dict() == phone.as_dict()


def test_same_stamp_merges_link_without_losing_phone_report(harness):
    phone = cartrun.Row(code="lenta", state=cartrun.DONE, by=cartrun.DEVICE, basket_id=1,
                        stamp="new", note="телефон", planned=1, landed=["хлеб"],
                        total=Total(sum=150, source="network", at="2026-12-20T00:00:00"))
    def slow(code, lines):
        harness["put"](phone)
        return SimpleNamespace(link="https://lenta.test/new", note="ссылка")
    harness["build"] = slow
    start(harness)()
    expected = phone.as_dict()
    expected["link"] = "https://lenta.test/new"
    assert cartrun.get("lenta").as_dict() == expected


def test_phone_link_arriving_during_request_is_not_replaced(harness):
    phone = cartrun.Row(code="lenta", state=cartrun.DONE, by=cartrun.DEVICE, basket_id=1,
                        stamp="new", note="телефон", link="https://lenta.test/from-phone")
    def slow(code, lines):
        harness["put"](phone)
        return SimpleNamespace(link="https://lenta.test/from-server", note="поздно")
    harness["build"] = slow
    start(harness)()
    assert cartrun.get("lenta").as_dict() == phone.as_dict()


def test_outdated_request_does_not_call_store(harness):
    harness["stamps"][1] = "newer"
    calls = []
    harness["build"] = lambda code, lines: calls.append(True)
    start(harness)()
    assert calls == []


def test_link_cannot_omit_unmapped_products_without_contacting_network(monkeypatch):
    """Если один из товаров неизвестен, не отправляем неполную корзину."""
    from app import location, service

    sent = []
    monkeypatch.setattr(repo, "get_store", lambda code: SimpleNamespace(id=1))
    monkeypatch.setattr(repo, "confirmed_mapping", lambda pid, sid: {"sku": "101"} if pid == 1 else None)
    monkeypatch.setattr(service, "_weighed_line", lambda pid: False)
    monkeypatch.setattr(location, "for_store", lambda code: None)
    monkeypatch.setattr(service, "_cart_builder", lambda code: lambda items, loc: sent.extend(items) or "https://lenta.test/cart")
    lines = [SimpleNamespace(product_id=1, qty=1), SimpleNamespace(product_id=2, qty=1)]
    assert service.cart_link("lenta", lines) is None
    assert sent == []
    monkeypatch.setattr(repo, "confirmed_mapping", lambda pid, sid: {"sku": str(100 + pid)})
    assert service.cart_link("lenta", lines) == "https://lenta.test/cart"
    assert sent == [(101, 1.0, None), (102, 1.0, None)]


def test_real_threads_old_response_finishes_after_new_cart(tmp_path, monkeypatch):
    """Настоящая тестовая SQLite и потоки; сервис сети заменён локальной функцией."""
    from app import config
    from app.models import Product

    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(users, "USERS_DIR", str(tmp_path / "users"))
    phone = "79990000001"
    users.open_workspace(phone)
    workers = []
    original_thread = threading.Thread

    class ObservedThread(original_thread):
        def start(self):
            workers.append(self)
            super().start()

    monkeypatch.setattr(cartrun.threading, "Thread", ObservedThread)
    monkeypatch.setattr(cartrun, "_lines", lambda code, bid: repo.basket_items(bid))
    monkeypatch.setattr(cartrun, "_ours", lambda lines: (None, None))
    monkeypatch.setattr(cartplan, "build", lambda code, lines, force: SimpleNamespace(lines=lines, unknown=[]))
    entered, release = threading.Event(), threading.Event()

    def fake_link(code, lines):
        qty = lines[0]["qty"]
        if qty == 1:
            entered.set()
            assert release.wait(5)
        return SimpleNamespace(link=f"https://lenta.test/{int(qty)}", note="тест")

    monkeypatch.setattr(handover, "for_store", fake_link)
    try:
        product = repo.upsert_product(Product(id=None, name="Тест", unit="pcs"))
        basket = repo.create_basket("Тест")
        repo.set_basket_item(basket, product, 1)
        repo.set_setting("basket:last", str(basket))
        old = cartrun.stamp_of(basket)
        assert cartrun.attach_link_bg(phone, "lenta", basket, old)
        assert entered.wait(5)
        repo.set_basket_item(basket, product, 2)
        new = cartrun.stamp_of(basket)
        assert old != new
        assert cartrun.attach_link_bg(phone, "lenta", basket, new)
        workers[1].join(5)
        assert not workers[1].is_alive()
        release.set()
        workers[0].join(5)
        assert not workers[0].is_alive()
        row = cartrun.get("lenta")
        assert (row.stamp, row.link) == (new, "https://lenta.test/2")
    finally:
        release.set()
        for worker in workers:
            worker.join(5)
        users.deactivate()


def test_last_stamp_check_and_write_are_atomic_against_basket_edit(tmp_path, monkeypatch):
    from app import config
    from app.models import Product

    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(users, "USERS_DIR", str(tmp_path / "users"))
    phone = "79990000002"
    users.open_workspace(phone)
    workers = []
    original_thread, real_stamp = threading.Thread, cartrun.stamp_of
    checked, release, edit_done = threading.Event(), threading.Event(), threading.Event()
    checks = []

    class ObservedThread(original_thread):
        def start(self):
            workers.append(self)
            super().start()

    def stamp_with_pause(bid):
        value = real_stamp(bid)
        if threading.current_thread().name == "mcplink-lenta":
            checks.append(value)
            if len(checks) == 3:
                checked.set()
                assert release.wait(5)
        return value

    monkeypatch.setattr(cartrun.threading, "Thread", ObservedThread)
    monkeypatch.setattr(cartrun, "stamp_of", stamp_with_pause)
    monkeypatch.setattr(cartrun, "_lines", lambda code, bid: repo.basket_items(bid))
    monkeypatch.setattr(cartrun, "_ours", lambda lines: (None, None))
    monkeypatch.setattr(cartplan, "build", lambda code, lines, force: SimpleNamespace(lines=lines, unknown=[]))
    monkeypatch.setattr(handover, "for_store", lambda code, lines: SimpleNamespace(link="https://lenta.test/cart", note="тест"))
    try:
        product = repo.upsert_product(Product(id=None, name="Тест", unit="pcs"))
        basket = repo.create_basket("Тест")
        repo.set_basket_item(basket, product, 1)
        repo.set_setting("basket:last", str(basket))
        old = real_stamp(basket)
        assert cartrun.attach_link_bg(phone, "lenta", basket, old)
        assert checked.wait(5)

        def edit():
            users.activate(phone)
            try:
                repo.set_basket_item(basket, product, 2)
                edit_done.set()
            finally:
                users.deactivate()

        editor = original_thread(target=edit, name="qa-edit")
        editor.start()
        changed_before_save = edit_done.wait(0.5)
        release.set()
        editor.join(5)
        for worker in workers:
            worker.join(5)
        assert not editor.is_alive() and all(not worker.is_alive() for worker in workers)
        assert not changed_before_save, "корзина изменилась между финальной проверкой и записью"
        assert edit_done.is_set() and real_stamp(basket) != old
    finally:
        release.set()
        for worker in workers:
            worker.join(5)
        users.deactivate()

@pytest.mark.parametrize("basket,stamp,kept", [(1, "new", True), (2, "new", False), (1, "old", False)])
def test_device_report_prepared_before_link_is_merged_on_write(harness, basket, stamp, kept):
    pending = cartrun.Row(code="lenta", by=cartrun.DEVICE, state=cartrun.DONE,
                          basket_id=basket, stamp=stamp, landed=["Молоко"])
    start(harness)()
    assert cartrun.get("lenta").link
    cartrun.save(pending)
    saved = cartrun.get("lenta")
    assert saved.landed == ["Молоко"]
    assert saved.link == ("https://lenta.test/new" if kept else None)
