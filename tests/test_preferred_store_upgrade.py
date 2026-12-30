"""Миграция отпечатка корзины с закреплёнными сетями из схемы выпуска 1.105."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import socket
import sqlite3
import threading

import pytest

from app import cartrun, chains, config, db, location, repo


@pytest.fixture
def old_workspace(tmp_path, monkeypatch):
    """Схема и данные старого выпуска; никаких настоящих рабочих мест."""
    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(config, "db_path", lambda: str(tmp_path / "workspace.db"))
    monkeypatch.setattr(location, "address", lambda: "Тестовый адрес")
    monkeypatch.setattr(location, "point_key", lambda: "test-point")
    db.init_db()
    with db.get_conn() as conn:
        conn.executemany(
            "INSERT INTO products (id, name, unit) VALUES (?, ?, 'pcs')",
            [(1, "Исходный товар"), (2, "Запасной товар"), (3, "Другой товар"),
             (4, "Ещё один товар")],
        )
        conn.executemany(
            "INSERT INTO baskets (id, name, created_at) VALUES (?, ?, '2026-01-01')",
            [(1, "Основная"), (2, "Другая")],
        )
        conn.executemany(
            "INSERT INTO basket_items (basket_id, product_id, qty, fallback_product_id, preferred_store) "
            "VALUES (?, ?, ?, ?, ?)",
            [(1, 1, 2, 2, "magnit"), (1, 2, 1, None, "vprok"), (1, 4, 1, None, "dixy"),
             (2, 3, 3, None, "vkusvill")],
        )
        conn.execute("INSERT INTO settings (key, value) VALUES (?, ?)", (cartrun.LINK_REV_KEY, "7"))
        conn.execute("PRAGMA user_version = 4")
        conn.commit()
    return tmp_path


def old_stamp(basket_id):
    """Формула действовавшего выпуска: закрепление не входило в stamp."""
    pairs = []
    for row in repo.basket_items(basket_id):
        pair = (int(row["product_id"]), round(float(row["qty"]), 3))
        if row.get("fallback_product_id") is not None:
            pair += (int(row["fallback_product_id"]),)
        pairs.append(pair)
    payload = repr((sorted(pairs), "link_rev", 7))
    payload = repr((payload, "тестовый адрес", "test-point", ""))
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def set_preference(basket_id, product_id, value):
    with db.get_conn() as conn:
        conn.execute("UPDATE basket_items SET preferred_store=? WHERE basket_id=? AND product_id=?",
                     (value, basket_id, product_id))
        conn.commit()


def test_upgrade_preserves_old_stamps_and_basket_rows(old_workspace):
    old_one, old_two = old_stamp(1), old_stamp(2)
    with db.get_conn() as conn:
        before = [tuple(row) for row in conn.execute("SELECT * FROM basket_items ORDER BY basket_id, product_id")]
    db.init_db()
    with db.get_conn() as conn:
        after = [tuple(row) for row in conn.execute("SELECT * FROM basket_items ORDER BY basket_id, product_id")]
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    assert after == before
    assert cartrun.stamp_of(1) == old_one
    assert cartrun.stamp_of(2) == old_two
    assert version > 4


def test_change_and_removal_of_old_preference_change_stamp(old_workspace):
    original = old_stamp(1)
    db.init_db()
    assert cartrun.stamp_of(1) == original
    set_preference(1, 1, "vkusvill")
    changed = cartrun.stamp_of(1)
    assert changed != original
    set_preference(1, 1, None)
    removed = cartrun.stamp_of(1)
    assert removed not in (original, changed)
    set_preference(1, 1, "vprok")
    assert cartrun.stamp_of(1) == removed
    set_preference(1, 1, "magnit")
    assert cartrun.stamp_of(1) == original


def test_new_basket_and_repeat_initialization(old_workspace):
    original = old_stamp(1)
    db.init_db()
    set_preference(1, 1, None)
    removed = cartrun.stamp_of(1)
    assert removed != original
    db.init_db()
    assert cartrun.stamp_of(1) == removed
    new_basket = repo.create_basket("Новая")
    repo.set_basket_item(new_basket, 3, 1)
    before = cartrun.stamp_of(new_basket)
    set_preference(new_basket, 3, "magnit")
    assert cartrun.stamp_of(new_basket) != before


def test_concurrent_initializations_capture_only_one_original_baseline(old_workspace):
    original = old_stamp(1)
    barrier = threading.Barrier(4)

    def initialize():
        barrier.wait(timeout=10)
        db.init_db()

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(initialize) for _ in range(4)]
        for future in futures:
            future.result(timeout=30)
    assert cartrun.stamp_of(1) == original
    set_preference(1, 1, None)
    changed = cartrun.stamp_of(1)
    db.init_db()
    assert changed != original
    assert cartrun.stamp_of(1) == changed


def test_closed_network_and_stamp_reads_do_not_write(old_workspace, monkeypatch):
    original = old_stamp(1)
    db.init_db()
    monkeypatch.setattr(chains, "INACTIVE", frozenset({"vprok", "magnit", "dixy"}))
    connect = repo.get_conn

    def read_only_connection():
        conn = connect()
        def authorize(operation, *_args):
            if operation in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        conn.set_authorizer(authorize)
        return conn

    monkeypatch.setattr(repo, "get_conn", read_only_connection)
    assert cartrun.stamp_of(1) == original
    assert cartrun.stamp_of(1) == original


def test_failed_migration_rolls_back_and_can_be_retried(old_workspace, monkeypatch):
    original = old_stamp(1)
    migrate = db._migrate_preferred_baselines

    def interrupted(conn):
        migrate(conn)
        raise RuntimeError("прервано во время миграции")

    monkeypatch.setattr(db, "_migrate_preferred_baselines", interrupted)
    with pytest.raises(RuntimeError, match="прервано"):
        db.init_db()
    with db.get_conn() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
        assert conn.execute("SELECT COUNT(*) FROM settings WHERE key LIKE ?",
                            (db.PREFERRED_BASELINE_PREFIX + "%",)).fetchone()[0] == 0
    monkeypatch.setattr(db, "_migrate_preferred_baselines", migrate)
    db.init_db()
    assert cartrun.stamp_of(1) == original


def test_old_apk_reads_previous_stamp_from_server(old_workspace, monkeypatch):
    from app import phonecart, users
    from app.catalog import store as catalog_store
    from app.web import auth, create_app

    original = old_stamp(1)
    repo.set_setting("basket:last", "1")
    monkeypatch.setattr(users, "USERS_DIR", str(old_workspace / "users"))
    monkeypatch.setattr(users, "PIN_FILE", str(old_workspace / "install.pin"))
    monkeypatch.setattr(catalog_store, "path", lambda: str(old_workspace / "catalog.db"))
    monkeypatch.setattr(phonecart, "_link", lambda *_a, **_kw: {"linked": 0, "recent": 0, "later": 0})
    def no_network(*_args, **_kwargs):
        raise AssertionError("Сеть в тесте запрещена")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket.socket, "connect_ex", no_network)
    application = create_app()
    application.config["TESTING"] = True
    client = application.test_client()
    with client.session_transaction() as session:
        session[auth.KEY_PHONE] = "79990000088"
    try:
        # Старый APK получает отпечаток через те же серверные ручки, что и раньше.
        snapshot = client.get("/api/sync")
        assert snapshot.status_code == 200
        assert snapshot.get_json()["snapshot"]["basketStamp"] == original
        runs = client.get("/api/runs?basket=1")
        assert runs.status_code == 200
        assert runs.get_json()["basketStamp"] == original
        plan = client.post("/api/device/cartplan", json={
            "store": "magnit", "basket": 1, "app_version": "1.105", "background": True,
        })
        assert plan.status_code == 200, plan.get_json()
        assert plan.get_json()["stamp"] == original
        set_preference(1, 1, None)
        changed = client.get("/api/sync")
        assert changed.status_code == 200
        assert changed.get_json()["snapshot"]["basketStamp"] != original
    finally:
        users.deactivate()
