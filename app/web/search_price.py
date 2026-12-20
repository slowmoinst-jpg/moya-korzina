"""Цена для поиска: упаковку продают целиком, развес — за килограмм."""
from __future__ import annotations

import math


def search_price(snap: dict | None) -> float | None:
    if not snap:
        return None
    try:
        price = float(snap.get("price"))
        per_kg = float(snap.get("price_per_kg") or 0)
        weight = float(snap.get("weight_g") or 0)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(price) or price < 0:
        return None
    packed = math.isfinite(weight) and weight > 0 and (snap.get("unit") or "").lower() not in ("kg", "кг")
    if packed:
        return price if price > 0 else None
    if math.isfinite(per_kg) and per_kg > 0:
        return per_kg
    return price if price > 0 else None
