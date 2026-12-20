"""Обход сети в своём процессе: коды точек и закрытие оборванного обхода."""
from __future__ import annotations

from app.catalog import store, worker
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
