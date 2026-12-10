"""Пересборка в отдельном процессе: база, конфигурация и блокировка не теряются."""
from __future__ import annotations

import ast
import os
import subprocess

import pytest

from app import config, users
from app.catalog import refresh, store, worker
from app.catalog.model import ChainProduct


@pytest.fixture
def isolated_catalog(tmp_path, monkeypatch):
    catalog = tmp_path / "каталог.db"
    users_dir = tmp_path / "пользователи"
    users_dir.mkdir()
    config_file = tmp_path / "config.yaml"
    config_file.write_text("weight_tolerance_pct: 1\n", encoding="utf-8")
    monkeypatch.setattr(store, "path", lambda: str(catalog))
    monkeypatch.setattr(users, "USERS_DIR", str(users_dir))
    monkeypatch.setattr(config, "ROOT", str(tmp_path))
    monkeypatch.setattr(config, "CONFIG_PATH", str(config_file))
    store.init()
    store.upsert_products("lenta", [
        ChainProduct("1", "Молоко Простоквашино", brand="Простоквашино", weight_g=900),
    ])
    store.upsert_products("magnit", [
        ChainProduct("2", "Молоко Простоквашино", brand="Простоквашино", weight_g=930),
    ])
    return catalog


def test_match_isolated_uses_temp_catalog_and_config(isolated_catalog, monkeypatch):
    # Если пересборка вдруг пойдёт в процессе службы, а не в дочернем, тест упадёт.
    def should_not_call(*args, **kwargs):
        pytest.fail("пересборка выполнена в родительском процессе")

    monkeypatch.setattr(refresh, "match_all", should_not_call)
    with worker.one_crawler() as lock_fd:
        summary = worker._match_isolated(lock_fd)
    assert summary["products"] == 2
    assert summary["items"] == 2  # 900 и 930 г не проходят переданный потолок 1 %.
    assert summary["variants"]["receipt"] == 0
    assert all(row["item_id"] is not None for row in store.all_products())


def test_manual_match_keeps_summary(isolated_catalog, capsys):
    assert worker.main(["--match"]) == 0
    summary = ast.literal_eval(capsys.readouterr().out.strip())
    assert summary["products"] == 2
    assert summary["items"] == 2


def test_failed_child_is_not_retried_in_parent(isolated_catalog, monkeypatch):
    calls = []

    def fail(command, **kwargs):
        calls.append((command, kwargs))
        raise subprocess.CalledProcessError(-9, command)

    def should_not_call(*args, **kwargs):
        pytest.fail("после падения ребёнка пересборку нельзя повторять в службе")

    monkeypatch.setattr(worker.subprocess, "run", fail)
    monkeypatch.setattr(refresh, "match_all", should_not_call)
    with worker.one_crawler() as lock_fd:
        with pytest.raises(subprocess.CalledProcessError) as error:
            worker._match_isolated(lock_fd)
        assert error.value.returncode == -9
        assert len(calls) == 1
        passed = calls[0][1].get("pass_fds", ())
        if lock_fd is None:
            assert passed == ()
        else:
            assert len(passed) == 2 and passed[0] == lock_fd
    assert all(row["item_id"] is None for row in store.all_products())


@pytest.mark.skipif(os.name == "nt", reason="flock работает в боевом Linux")
def test_child_uses_lock_without_releasing_parent_lock(isolated_catalog):
    import fcntl

    with worker.one_crawler() as lock_fd:
        assert lock_fd is not None
        worker._match_isolated(lock_fd)
        # Даже после выхода дочернего процесса родитель всё ещё владеет замком.
        with open(worker._lock_path(), "a") as another:
            with pytest.raises(BlockingIOError):
                fcntl.flock(another, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with open(worker._lock_path(), "a") as another:
        fcntl.flock(another, fcntl.LOCK_EX | fcntl.LOCK_NB)


@pytest.mark.skipif(os.name == "nt", reason="flock работает в боевом Linux")
def test_manual_match_guard_distinct_from_photo_lock(isolated_catalog, monkeypatch):
    def check_guard(command, **kwargs):
        assert worker.main(["--runs"]) == 3
        return subprocess.CompletedProcess(command, 0, stdout='{"items": 2}')

    monkeypatch.setattr(worker.subprocess, "run", check_guard)
    with worker.one_crawler() as lock_fd:
        # Фото держат общий замок, но не должны запрещать краткую выкладку.
        assert worker.main(["--runs"]) == 0
        assert worker._match_isolated(lock_fd) == {"items": 2}
        assert worker.main(["--runs"]) == 0
