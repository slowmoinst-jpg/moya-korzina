"""Обход сети в своём процессе: коды точек и закрытие оборванного обхода."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

from app.catalog import refresh, store, worker
from app.catalog.model import ChainProduct
from app.catalog.crawlers import make


def test_make_accepts_point_code_strings():
    crawler = make("magnit", ["992301", "264856"])
    assert crawler.stores == ["992301", "264856"]
    lenta = make("lenta", ["359"])
    assert str(lenta.store_id) == "359"


def test_interrupt_runs_closes_only_hanging_chain(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "path", lambda: str(tmp_path / "catalog.db"))
    store.init()
    store.start_run("fixprice")
    store.start_run("dixy")
    store.interrupt_runs("fixprice", "обход прерван: нет хода 15 мин")
    assert [row["chain"] for row in store.running_runs()] == ["dixy"]
    with store.connect() as conn:
        row = conn.execute("SELECT status, note FROM crawl_runs WHERE chain='fixprice'"
                          " ORDER BY id DESC LIMIT 1").fetchone()
    assert row["status"] == "failed"
    assert "нет хода" in row["note"]
    assert worker.chain_stall_min() > 0


@pytest.fixture
def isolated_catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "path", lambda: str(tmp_path / "catalog.db"))
    store.init()


def _run_offline_child(monkeypatch, script):
    """Настоящие каналы, ожидание и завершение процесса, без походов в сеть."""
    popen = subprocess.Popen

    def launch(cmd, **kwargs):
        if cmd[:4] == [sys.executable, "-u", "-m", "app.catalog.chain_process"]:
            cmd = [sys.executable, "-u", "-c", script, *cmd[4:]]
        return popen(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", launch)


def test_child_receives_points_lock_and_returns_a_result(isolated_catalog, monkeypatch):
    with worker.one_crawler() as lock_fd:
        probe = """
from app.catalog import chain_process, crawlers
from app.catalog.model import ChainProduct

class Shop:
    code = "magnit"

    def crawl(self, progress):
        progress("страница получена")
        yield ChainProduct(sku="101", name="Сыр 400 г", price=300)

def offline(code, points):
    assert code == "magnit" and points == ["992301", "264856"]
    return Shop()

crawlers.make = offline
raise SystemExit(chain_process.main())
"""
        if os.name == "posix":
            assert lock_fd is not None
            probe = (f"import os\nassert os.fstat({lock_fd}).st_ino == "
                     f"{os.fstat(lock_fd).st_ino}\n") + probe
        _run_offline_child(monkeypatch, probe)
        result = worker._crawl_isolated("magnit", ["992301", "264856"], 1, lock_fd)
    assert (result["status"], result["seen"], result["added"]) == ("ok", 1, 1)
    assert store.running_runs() == []


def test_stalled_child_keeps_counts_for_committed_batches(isolated_catalog, monkeypatch):
    class Stopped(BaseException):
        pass

    class Shop:
        code = "dixy"

        def crawl(self, progress):
            for i in range(201):
                yield ChainProduct(sku=str(i), name="Сыр 400 г")
            raise Stopped

    # Имитируем обрыв между сохранением первой пачки и завершением обхода.
    with pytest.raises(Stopped):
        refresh.run_chain(Shop())
    store.start_run("magnit")
    _run_offline_child(monkeypatch, "import time; time.sleep(20)")
    monkeypatch.setattr(worker, "chain_stall_min", lambda: .002)
    result = worker._crawl_isolated("dixy", [], 1)
    assert result["status"] == "failed" and "нет хода" in result["note"]
    assert (result["seen"], result["added"], result["updated"], result["gone"]) == (200, 200, 0, 0)
    assert [r["chain"] for r in store.running_runs()] == ["magnit"]
    with store.connect() as conn:
        row = conn.execute("SELECT status,seen,added FROM crawl_runs WHERE chain='dixy'").fetchone()
        assert tuple(row) == ("failed", 200, 200)
        assert conn.execute("SELECT COUNT(*) FROM chain_products WHERE chain='dixy'").fetchone()[0] == 200


def test_bad_exit_does_not_confirm_a_crawl(isolated_catalog, monkeypatch):
    store.start_run("dixy")
    _run_offline_child(monkeypatch, "import sys; sys.exit(7)")
    result = worker._crawl_isolated("dixy", [], None)
    assert result["status"] == "failed" and "кодом 7" in result["note"]
    assert result["seen"] == 0 and not store.running_runs()
