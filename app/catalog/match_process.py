"""Внутренний дочерний процесс пересборки единого каталога (зовёт worker)."""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from contextlib import redirect_stdout


def _require_lock(path: str, lock_fd: int | None) -> None:
    """В Linux принимаем только живой замок каталога, унаследованный от worker."""
    try:
        import fcntl
    except ImportError:
        return
    if lock_fd is None or not os.path.samestat(os.fstat(lock_fd), os.stat(path)):
        raise RuntimeError("нет унаследованного замка каталога")
    # Тот же open file description уже владеет flock; открывать файл заново
    # нельзя — это заблокировало бы ребёнка на собственном родителе.
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog-db", required=True)
    parser.add_argument("--users-dir", required=True)
    parser.add_argument("--root", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--lock-fd", type=int)
    parser.add_argument("--match-fd", type=int)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s",
                        stream=sys.stderr)
    log = logging.getLogger("catalog")
    directory = os.path.dirname(args.catalog_db)
    _require_lock(os.path.join(directory, "crawl.lock"), args.lock_fd)
    _require_lock(os.path.join(directory, "match.lock"), args.match_fd)
    log.info("сопоставление: отдельный процесс PID=%d", os.getpid())
    # stdout — исключительно результат для родителя. Даже случайный print
    # библиотеки не должен испортить JSON; весь прогресс остаётся в stderr.
    with redirect_stdout(sys.stderr):
        from app import config

        config.ROOT = args.root
        config.CONFIG_PATH = args.config
        config.load_config.cache_clear()
        from app import users
        from app.catalog import refresh, store

        users.USERS_DIR = args.users_dir
        store.path = lambda: args.catalog_db
        summary = refresh.match_all(progress=lambda m: log.info("сопоставление: %s", m))
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
