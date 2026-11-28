"""Сверка двух реализаций одного расчёта: клиентской (src/optimizer.ts) и серверной.

«Где дешевле» считается в приложении дважды: SPA считает разбиение корзины на
TypeScript (src/optimizer.ts через client/engine.ts), а серверные сценарии — на
Python (app/optimizer/optimizer.py). Обе цифры попадают к владельцу, поэтому
расходиться им нельзя. Кейсы лежат в одном JSON (tests/fixtures/optimizer_parity_cases.json)
и прогоняются через обе реализации.

Копейка допуска: проценты по карте округляются в каждой реализации своим
round (Python — банковский, JS — от нуля), поэтому суммы сверяются с допуском
в одну копейку, а состав магазинов, непокрытые позиции и порядок вариантов —
точно.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.models import BasketLine, Offer, Store
from app.optimizer import optimize

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "tests" / "fixtures" / "optimizer_parity_cases.json"
RUNNER = ROOT / "tools" / "optimizer_parity.ts"
NODE = shutil.which("node")

CASES_DATA = json.loads(CASES.read_text(encoding="utf-8"))["cases"]


def _kopecks(rub: float) -> int:
    return int(round(rub * 100))


def _money(actual: float, expected: float) -> None:
    assert abs(_kopecks(actual) - _kopecks(expected)) <= 1, f"{actual} != {expected} (допуск 1 коп.)"


def _run_python(case: dict) -> list[dict]:
    stores = [
        Store(
            id=s["id"],
            code=s["code"],
            name=s["name"],
            delivery_fee=s["delivery_fee"],
            free_delivery_from=s["free_delivery_from"],
            min_order=s["min_order"],
        )
        for s in case["stores"]
    ]
    lines = [
        BasketLine(
            product_id=l["product_id"],
            name=l["name"],
            title=l["title"],
            unit=l["unit"],
            qty=l["qty"],
            prices=dict(l["prices"]),
            in_stock=dict(l.get("in_stock") or {}),
            adjust=dict(l.get("adjust") or {}),
        )
        for l in case["lines"]
    ]
    offers: dict[int, list[Offer]] = {}
    for o in case["offers"]:
        offers.setdefault(o["store_id"], []).append(
            Offer(
                id=o["id"],
                card_id=o["card_id"],
                store_id=o["store_id"],
                percent=o["percent"],
                cap_rub=o["cap_rub"],
                min_check_rub=o["min_check_rub"],
            )
        )
    variants = optimize(
        lines,
        stores,
        offers,
        baseline=case["baseline"],
        penalty=case["penalty"],
        top_n=case["top_n"],
        max_stores=case["max_stores"],
        handover=dict(case["handover"]),
    )
    return [
        {
            "stores": [b.store_code for b in v.stores],
            "total": v.total,
            "baseline": v.baseline,
            "effort_total": v.effort_total,
            "penalty": v.penalty,
            "handover": v.handover,
            "pack_extra": v.pack_extra,
            "missing": list(v.missing_products),
            "subtotals": [b.subtotal for b in v.stores],
            "deliveries": [b.delivery for b in v.stores],
            "discounts": [b.discount for b in v.stores],
            "below_min_order": [b.below_min_order for b in v.stores],
        }
        for v in variants
    ]


def _run_typescript() -> dict[str, list[dict]]:
    assert NODE, "для сверки нужен node (он же собирает интерфейс)"
    out = subprocess.run(
        [NODE, str(RUNNER), str(CASES)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    return {case["name"]: case["variants"] for case in json.loads(out.stdout)}


@pytest.fixture(scope="module")
def ts_results() -> dict[str, list[dict]]:
    return _run_typescript()


@pytest.mark.parametrize("case", CASES_DATA, ids=[c["name"] for c in CASES_DATA])
def test_both_optimizers_pick_the_same_basket(case: dict, ts_results: dict[str, list[dict]]) -> None:
    py_variants = _run_python(case)
    ts_variants = ts_results[case["name"]]

    assert [v["stores"] for v in py_variants] == [v["stores"] for v in ts_variants], (
        "реализации предлагают разный набор магазинов"
    )
    assert [v["missing"] for v in py_variants] == [v["missing"] for v in ts_variants], (
        "реализации по-разному отмечают непокрытые позиции"
    )

    for py_v, ts_v in zip(py_variants, ts_variants):
        where = " + ".join(ts_v["stores"]) or "пусто"
        _money(py_v["total"], ts_v["total"])          # «К оплате» — главная цифра
        _money(py_v["baseline"], ts_v["baseline"])
        _money(py_v["effort_total"], ts_v["effort_total"])  # по ней выбирается вариант
        _money(py_v["penalty"], ts_v["penalty"])
        _money(py_v["handover"], ts_v["handover"])
        _money(py_v["pack_extra"], ts_v["pack_extra"])
        assert py_v["below_min_order"] == ts_v["below_min_order"], where
        for i, (py_sub, ts_sub) in enumerate(zip(py_v["subtotals"], ts_v["subtotals"])):
            _money(py_sub, ts_sub)
            _money(py_v["deliveries"][i], ts_v["deliveries"][i])
            _money(py_v["discounts"][i], ts_v["discounts"][i])
