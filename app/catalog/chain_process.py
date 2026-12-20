"""Один обход сети в отдельном процессе — его можно убить вместе с браузером.

Зовётся из app/catalog/worker.py. Родитель держит замок обхода и следит за
ходом по строкам прогресса; если сеть застряла (нет хода дольше
catalog.chain_stall_min или превышен бюджет), он убивает всю группу процессов:
Python, Node-драйвер Playwright и Chromium. Так зависший вызов Playwright не
держит поток и браузер часами и не съедает память контейнера.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from contextlib import redirect_stdout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chain", required=True)
    parser.add_argument("--points", default="[]")
    parser.add_argument("--budget-min", type=float, default=0.0)
    parser.add_argument("--catalog-db", required=True)
    parser.add_argument("--users-dir", required=True)
    parser.add_argument("--root", required=True)
    parser.add_argument("--config", required=True)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s",
                        stream=sys.stderr)
    log = logging.getLogger("catalog")
    from app import config

    config.ROOT = args.root
    config.CONFIG_PATH = args.config
    config.load_config.cache_clear()
    from app import users

    users.USERS_DIR = args.users_dir
    from app.catalog import refresh, store
    from app.catalog.crawlers import make

    store.path = lambda: args.catalog_db
    points = json.loads(args.points or "[]")
    crawler = make(args.chain, points)
    budget = args.budget_min if args.budget_min > 0 else None
    protocol = sys.stdout

    def progress(message: str) -> None:
        log.info("%s: %s", args.chain, message)
        # Строки протокола для родителя: он видит, что работа идёт, и отличает
        # зависание от долгой, но живой сети. Журнал при этом идёт в stderr.
        print(json.dumps({"progress": message}), file=protocol, flush=True)

    with redirect_stdout(sys.stderr):
        result = refresh.run_chain(crawler, progress=progress, budget_min=budget)
    print(json.dumps({"result": result}), file=protocol, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
