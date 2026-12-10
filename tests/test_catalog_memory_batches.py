"""Пересборка большими каталогами: ограниченные пачки и освобождение групп."""
from __future__ import annotations

import gc
import io
import weakref

import pytest

from app import users
from app.catalog import match, refresh, store
from app.catalog.model import ChainProduct as P


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "path", lambda: str(tmp_path / "catalog.db"))
    monkeypatch.setattr(users, "list_workspaces", lambda: [])
    store.init()


def test_batched_memory_keeps_competing_ids_and_links(catalog, monkeypatch):
    # Минимальная пачка заставляет пройти несколько INSERT и UPDATE обоих типов.
    monkeypatch.setattr(refresh, "_MATCH_BATCH", 2)
    lenta = ["Молоко Простоквашино 930 мл", "Хлеб Бородинский 400 г",
             "Сыр Российский 200 г", "Сахар 1000 г"]
    magnit = ["Сметана 300 г", "Йогурт 120 г", "Кефир 900 мл"]
    store.upsert_products("lenta", [P(f"l{i}", name) for i, name in enumerate(lenta)])
    store.upsert_products("magnit", [P(f"m{i}", name) for i, name in enumerate(magnit)])
    assert refresh.match_all()["items"] == 7
    old = {r["sku"]: r["item_id"] for r in store.all_products()}

    # Имитируем изменённые правила группировки: раньше строки имели разные номера,
    # а теперь совпадают. Изменение исходных строк здесь намеренно НЕ сбрасывает
    # item_id, чтобы проверить именно конкуренцию живых голосов и переадресацию.
    with store.connect() as conn:
        for i, name in enumerate(lenta[:3]):
            conn.execute("UPDATE chain_products SET name=?, weight_g=NULL, category=?"
                         " WHERE sku=?", (name, "Обновлённая категория", f"m{i}"))
    store.upsert_products("dixy", [P(f"d{i}", name) for i, name in enumerate(
        ["Чай чёрный 100 г", "Кофе молотый 250 г", "Рис длиннозёрный 800 г"])])

    calls = []
    original = refresh._executemany_batched

    def trace(conn, sql, rows):
        count = 0

        def counted():
            nonlocal count
            for row in rows:
                count += 1
                yield row

        original(conn, sql, counted())
        calls.append((sql, count))

    monkeypatch.setattr(refresh, "_executemany_batched", trace)
    summary = refresh.match_all()
    assert {k: summary[k] for k in ("products", "items", "multi", "kept", "moved")} == {
        "products": 10, "items": 7, "multi": 3, "kept": 4, "moved": 3}
    # Три старые строки также получают новый способ связи self → words.
    assert [count for _, count in calls] == [4, 3, 6]

    linked = {r["sku"]: r for r in store.all_products()}
    with store.connect() as conn:
        aliases = dict(conn.execute("SELECT old_id, new_id FROM item_aliases"))
        for i in range(3):
            assert linked[f"l{i}"]["item_id"] == old[f"l{i}"]
            assert linked[f"m{i}"]["item_id"] == old[f"l{i}"]
            assert linked[f"m{i}"]["prev_item_id"] == old[f"m{i}"]
            assert aliases[old[f"m{i}"]] == old[f"l{i}"]
            assert conn.execute("SELECT category FROM catalog_items WHERE id=?",
                                (old[f"l{i}"],)).fetchone()[0] == "Обновлённая категория"
            assert linked[f"d{i}"]["item_id"] is not None
            assert linked[f"d{i}"]["prev_item_id"] is None
        assert linked["l3"]["item_id"] == old["l3"]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        run = conn.execute("SELECT products, items, multi, finished_at FROM match_runs"
                           " ORDER BY id DESC LIMIT 1").fetchone()
        assert tuple(run[:3]) == (10, 7, 3)
        assert run["finished_at"]
        assert conn.execute("SELECT COUNT(*) FROM name_variants WHERE source='chain'").fetchone()[0] >= 10


def test_match_streams_narrow_rows_and_releases_groups_before_variants(catalog, monkeypatch):
    store.upsert_products("lenta", [P("1", "Молоко Простоквашино 930 мл")])
    store.upsert_products("magnit", [P("2", "Хлеб Бородинский 400 г")])
    refs = []
    phases = []
    real_cluster = match.cluster

    def forbidden(*args, **kwargs):
        pytest.fail("match_all не должен материализовать store.all_products()")

    def cluster(products):
        assert not isinstance(products, list)

        def narrow_rows():
            for row in products:
                assert set(row) == {"id", "chain", "name", "brand", "weight_g",
                                    "unit", "barcode", "category"}
                yield row

        groups = real_cluster(narrow_rows())
        refs.extend(weakref.ref(row) for group in groups for row, _, _ in group)
        return groups

    def variants(progress=None):
        # Варианты должны видеть зафиксированную БД, а не живую копию кластеров.
        gc.collect()
        assert len(refs) == 2 and all(ref() is None for ref in refs)
        with store.connect() as conn:
            assert conn.execute("SELECT COUNT(*) FROM catalog_items").fetchone()[0] == 2
        return {"checked": True}

    monkeypatch.setattr(store, "all_products", forbidden)
    monkeypatch.setattr(match, "cluster", cluster)
    monkeypatch.setattr(refresh, "fill_name_variants", variants)
    monkeypatch.setattr(refresh, "_log_match_memory", lambda say, phase: phases.append(phase))
    summary = refresh.match_all()
    assert summary["products"] == 2 and summary["variants"] == {"checked": True}
    assert phases == ["начало", "подготовка строк", "кластеризация", "сохранение номеров",
                      "каноны подготовлены", "связи записаны",
                      "пересборка завершена, данные освобождены", "словарь названий"]


def test_stream_closes_on_cluster_failure_before_any_write(catalog, monkeypatch):
    store.upsert_products("lenta", [P("1", "Молоко 930 мл")])
    real_connect = store.connect
    opened = []
    closed = []

    class Tracked:
        def __init__(self):
            self.conn = real_connect()
            opened.append(self)

        def __enter__(self):
            self.conn.__enter__()
            return self

        def __exit__(self, *args):
            return self.conn.__exit__(*args)

        def __getattr__(self, name):
            return getattr(self.conn, name)

        def close(self):
            self.conn.close()
            closed.append(self)

    def fail_after_one(products):
        assert next(products)["id"]
        raise RuntimeError("ошибка кластеризации")

    monkeypatch.setattr(store, "connect", Tracked)
    monkeypatch.setattr(match, "cluster", fail_after_one)
    with pytest.raises(RuntimeError, match="ошибка кластеризации"):
        refresh.match_all()
    assert opened[-1] in closed
    with real_connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM match_runs").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM catalog_items").fetchone()[0] == 0


def test_memory_log_has_current_and_high_water_mark(monkeypatch):
    lines = []
    monkeypatch.setattr(refresh, "open", lambda *args, **kwargs: io.StringIO(
        "VmRSS:\t2048 kB\nVmHWM:\t4096 kB\n"), raising=False)
    refresh._log_match_memory(lines.append, "тест")
    assert lines == ["память (тест): RSS 2.0 МиБ, пик 4.0 МиБ"]

    def unavailable(*args, **kwargs):
        raise OSError("нет /proc/self/status")

    monkeypatch.setattr(refresh, "open", unavailable)
    refresh._log_match_memory(lines.append, "пропускаем")
    assert len(lines) == 1


def test_batch_writer_never_holds_more_than_batch(monkeypatch):
    monkeypatch.setattr(refresh, "_MATCH_BATCH", 2)
    seen = []
    class Probe:
        def executemany(self, sql, rows):
            seen.append((sql, tuple(rows)))
    refresh._executemany_batched(Probe(), "sql", ((i,) for i in range(5)))
    assert seen == [("sql", ((0,), (1,))), ("sql", ((2,), (3,))), ("sql", ((4,),))]
