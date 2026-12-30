"""JSON API единого React SPA поверх реальных SQLite-баз «Моей корзины».

Работает напрямую с боевыми таблицами `data/users/<phone>/basket.db` и единым
каталогом `data/catalog.db`, разделяя данные с `/api/device/*` (Android APK)
и фоновым воркером каталога (`korzina-jobs`).

Аутентификация:
  1. Сессионная кука Flask (`auth.current_phone()`).
  2. Подписанный токен `Authorization: Bearer <token>` (itsdangerous, 30 дней) —
     для Android WebView (`file://`), cross-origin и iframe.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import tempfile
import threading
import time
from datetime import datetime, timedelta
from typing import Any

import requests
from flask import Blueprint, Response, abort, current_app, has_request_context, jsonify, make_response, request, send_file, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app import address_search, cartrun, chains, config, db, freshness, geo, location, netprice, repo, store_accounts, users
from app.chains import is_active as active_store
from app.catalog import nonfood
from app.matcher.normalize import pack_size_label
from app.models import Product
from app.web import apk, auth, device, login as web_login
from app.web.search_price import search_price

log = logging.getLogger(__name__)

TOKEN_SALT = "korzina-spa-v1"
TOKEN_MAX_AGE = 30 * 24 * 3600  # 30 дней

SETTING_LAST_BASKET = "basket:last"
SETTING_REPEATED = "spa.repeated"
SETTING_STORE_PERKS = "spa.store_perks"
SETTING_APPLY_BONUSES = "spa.apply_bonuses"

# Прокси тайлов карты OpenStreetMap с дисковым кэшем (7 дней)
TILE_URL = "https://a.tile.openstreetmap.org/{z}/{x}/{y}.png"
TILE_UA = "moya-korzina/1.0 (adresa; owner app)"
TILE_MIN_Z, TILE_MAX_Z = 3, 18
TILE_TTL_SEC = 7 * 24 * 3600
TILE_CACHE_CONTROL = "public, max-age=604800"
TILES_PER_HOUR = 600
TILE_WINDOW_SEC = 3600
PNG_MAGIC = b"\x89PNG"
_tile_lock = threading.Lock()
_tile_hits: dict[str, tuple[float, int]] = {}

# ---------- подписанный Bearer-токен ----------

def _serializer() -> URLSafeTimedSerializer:
    secret = current_app.secret_key
    if isinstance(secret, bytes):
        secret = secret.decode("ascii", errors="ignore")
    return URLSafeTimedSerializer(str(secret or "korzina-dev"), salt=TOKEN_SALT)


def issue_token(phone: str) -> str:
    """Выпустить подписанный Bearer-токен для SPA/APK."""
    return _serializer().dumps({"p": phone})


def phone_from_bearer() -> str | None:
    """Извлечь номер телефона из заголовка Authorization: Bearer <token>."""
    header = (request.headers.get("Authorization") or "").strip()
    if not header.lower().startswith("bearer "):
        return None
    raw = header[7:].strip()
    if not raw:
        return None
    try:
        data = _serializer().loads(raw, max_age=TOKEN_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("p"), str):
        return None
    return users.normalize_phone(data["p"])


def current_spa_phone(*, restore_session: bool = True) -> str | None:
    """Кто пришёл в SPA API: кука сессии или Bearer-токен.

    Если SPA вошла по Bearer-токену, а сессионная кука пропала (например, после
    перезапуска Android WebView или обновления APK), восстанавливаем постоянную
    куку сессии, чтобы нативные запросы телефона (/api/device/*) не получали 401.
    """
    cookie_phone = auth.current_phone()
    # Запрос принадлежит профилю, который его отправил. При смене профиля
    # WebView может подставить куку другого пользователя в уже начатый запрос.
    # Не используем её вместо явно указанного токена, даже если он истёк.
    if not (request.headers.get("Authorization") or "").strip():
        return cookie_phone
    bearer_phone = phone_from_bearer()
    if restore_session and bearer_phone and not cookie_phone:
        auth.sign_in(bearer_phone)
    return bearer_phone


def _json(payload: dict, status: int = 200):
    from app.web.api import _cors_response

    return _cors_response(make_response(jsonify(payload), status))


def _auth_payload(phone: str | None) -> dict:
    return {
        "authenticated": bool(phone),
        "phone": phone,
        "phoneLabel": users.display(phone) if phone else "",
        "isDemo": phone == users.DEMO,
        "pinRequired": users.pin_is_set(),
    }


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ---------- сериализация реальной базы SQLite в снимок SPA ----------

def _load_json_setting(key: str, default: Any) -> Any:
    raw = repo.get_setting(key)
    if not raw:
        return default
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, type(default)) else default
    except (TypeError, ValueError):
        return default


def _active_perks() -> dict:
    perks = _load_json_setting(SETTING_STORE_PERKS, {})
    return {code: value for code, value in perks.items() if active_store(code)}


def _thumbnail_url(digest: str | None) -> str | None:
    if not digest:
        return None
    if has_request_context():
        return url_for("api.spa_thumbnail", digest=digest, _external=True)
    return f"/api/catalog/images/{digest}.webp"


def _product_photos(pids: list[int], titles: dict[int, str] | None = None) -> dict[int, str]:
    """Фото товаров из единой базы сетей data/catalog.db (мягкий отказ, если базы нет)."""
    pids = sorted({int(p) for p in pids if p})
    if not pids:
        return {}
    try:
        from app.catalog import store as catalog_store

        pairs = {
            pid: [(m["store_code"], str(m["sku"])) for m in repo.product_mappings(pid)]
            for pid in pids
        }
        all_skus = [p for ps in pairs.values() for p in ps]
        masters = {int(r["id"]): int(r["master_id"]) for r in
                   db.query("SELECT id,master_id FROM products WHERE master_id IS NOT NULL")}
        if not all_skus and not any(pid in masters for pid in pids):
            return {}
        conn = catalog_store.connect()
        try:
            found = {
                (r["chain"], str(r["sku"])): r
                for r in catalog_store.rows_by_skus(all_skus, conn=conn)
            }
            out: dict[int, str] = {}

            def _img(rows) -> str | None:
                for r in rows:
                    if r.get("photo_digest"):
                        return _thumbnail_url(r["photo_digest"])
                return None

            for pid, ps in pairs.items():
                own = [found[p] for p in ps if p in found]
                if titles is not None:
                    # Some feeds supply transliterated URL slugs as names.
                    title = next((r["name"] for r in own
                                  if re.search(r"[А-Яа-яЁё]", r.get("name") or "")), None)
                    if title:
                        titles[pid] = title
                url = _img(own)
                if not url:
                    ids = [r["item_id"] for r in own if r.get("item_id")]
                    if pid in masters:
                        ids.append(masters[pid])
                    for item_id in dict.fromkeys(ids):
                        url = _img(catalog_store.item_rows(item_id, conn=conn))
                        if url:
                            break
                if url:
                    out[pid] = url
            return out
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 — отсутствие catalog.db не повод ронять синк
        return {}


def _prices_version() -> int:
    return int(db.query("SELECT COALESCE(MAX(id), 0) AS v FROM store_prices")[0]["v"])


def _bulk_latest_prices(product_ids: list[int] | None = None, *, calculation_only: bool = False) -> dict[str, dict[str, dict]]:
    """Все свежие цены по подтверждённым связям одним SQL-запросом (или только для нужных товаров)."""
    params: list = []
    pid_filter = ""
    if product_ids is not None:
        clean_ids = sorted({int(x) for x in product_ids if x is not None})
        if not clean_ids:
            return {}
        placeholders = ",".join("?" for _ in clean_ids)
        pid_filter = f"AND m.product_id IN ({placeholders})"
        params.extend(clean_ids)
    from app import freshness
    now = datetime.now()
    fresh_hours = freshness.max_age_hours()
    cutoff = (now - timedelta(hours=fresh_hours)).isoformat(timespec="seconds")
    point = location.point_key()
    moved = freshness.moment(location.moved_at()) if calculation_only else None
    rows = db.query(
        f"""
        SELECT
            m.product_id,
            s.code AS store_code,
            sp.sku,
            sp.raw_name,
            sp.unit,
            sp.weight_g,
            p.price,
            p.price_per_kg,
            p.in_stock,
            p.fetched_at,
            p.source
        FROM product_mapping m
        JOIN store_products sp ON sp.id = m.store_product_id
        JOIN stores s ON s.id = sp.store_id
        JOIN (
            SELECT v.*, ROW_NUMBER() OVER (PARTITION BY v.store_product_id ORDER BY
                (v.source IS 'cart' AND v.fetched_at>=?) DESC,
                (v.point_key IS NOT NULL AND v.fetched_at>=?) DESC, v.fetched_at DESC, v.id DESC) AS rn
            FROM store_prices v WHERE v.point_key IS NULL OR v.point_key=?
        ) p ON p.store_product_id=sp.id AND p.rn=1
        WHERE m.confirmed = 1 {pid_filter}
        ORDER BY (p.in_stock=1 AND p.price>0 AND p.fetched_at>=? AND COALESCE(p.source,'')!='fallback') DESC,
                 (p.source IS 'cart' AND p.fetched_at>=?) DESC,
                 (p.point_key IS NOT NULL AND p.fetched_at>=?) DESC,
                 CASE WHEN p.in_stock=1 AND p.fetched_at>=? THEN p.price END, p.fetched_at DESC, p.id DESC
        """, (cutoff, cutoff, point, *params, cutoff, cutoff, cutoff, cutoff)
    )
    from app import personal
    prices: dict[str, dict[str, dict]] = {}
    for r in rows:
        pid_key = str(int(r["product_id"]))
        code = str(r["store_code"])
        if not active_store(code) or code in prices.get(pid_key, {}):
            continue
        # У весового товара отсутствие единицы не равнозначно упаковке.
        raw_unit = str(r["unit"] or "").strip().lower()
        unit = ("kg" if raw_unit in ("kg", "кг") else "pcs") if raw_unit else None
        sku_str = str(r["sku"] or "")
        raw_name_str = str(r["raw_name"] or "")
        try:
            price_val = float(r["price"])
            ppk_val = float(r["price_per_kg"]) if r["price_per_kg"] is not None else None
        except (TypeError, ValueError):
            continue
        raw_source = r["source"]
        if not math.isfinite(price_val) or (ppk_val is not None and not math.isfinite(ppk_val)):
            continue
        if calculation_only and (
            raw_source == freshness.REFERENCE
            or not freshness.is_fresh(r["fetched_at"], now=now, hours=fresh_hours)
            or (code in location.ADDRESS_STORES and moved is not None
                and (freshness.moment(r["fetched_at"]) is None or freshness.moment(r["fetched_at"]) < moved))
            or price_val < 0
            or (price_val <= 0 and not (ppk_val is not None and ppk_val > 0))
        ):
            continue
        if raw_source != "cart" and price_val > 0:
            discounted, _coupon = personal.best(code, sku_str, raw_name_str, price_val)
            if discounted < price_val:
                if ppk_val is not None:
                    ppk_val = round(ppk_val * (discounted / price_val), 2)
                price_val = discounted
        by_store = prices.setdefault(pid_key, {})
        by_store[code] = {
            "store_code": code,
            "sku": sku_str,
            "raw_name": raw_name_str,
            "price": price_val,
            "unit": unit,
            "weight_g": float(r["weight_g"]) if r["weight_g"] is not None else None,
            "price_per_kg": ppk_val,
            "in_stock": bool(r["in_stock"]),
            "fetched_at": str(r["fetched_at"] or _now_iso()),
            "expires_at_ms": freshness.expires_at_ms(r["fetched_at"], hours=fresh_hours),
            "source": "fallback" if raw_source == "fallback" else "live",
            "from_cart": raw_source == "cart",
        }
    return prices


def _filter_fallback_original_prices(items: list[dict], stores: list, prices: dict | None) -> None:
    """Убрать цену другой связи исходной строки, у которой выбран запасной."""
    if not prices:
        return
    from app import cartstatus
    from app.catalog.model import placeholder_sku

    by_code = {st.code: st for st in stores if st.id is not None}
    point = location.point_key()
    for item in items:
        if not item.get("fallback_product_id"):
            continue
        pid = int(item["product_id"])
        offers = prices.get(str(pid), {})
        for code, offer in list(offers.items()):
            st = by_code.get(code)
            mapping = repo.confirmed_mapping(pid, st.id) if st else None
            sku = str(mapping.get("sku") or "") if mapping else ""
            if not sku.strip() or placeholder_sku(sku, code) or sku != str(offer.get("sku") or ""):
                del offers[code]
                continue
            status = cartstatus.status(pid, st, point_key=point)
            if status not in (cartstatus.HAVE, cartstatus.GONE) or bool(offer.get("in_stock")) != (status == cartstatus.HAVE):
                del offers[code]


def _serialize_fallbacks(basket_id: int | None, items: list[dict], stores: list,
                         prices: dict | None) -> dict | None:
    """Решение по запасным строкам одной корзины для текущего адреса."""
    from app import cartstatus
    from app.catalog.model import placeholder_sku

    with_fallback = [item for item in items if item.get("fallback_product_id")]
    if basket_id is None or not with_fallback:
        return None

    point = location.point_key()
    decisions = {}
    for item in with_fallback:
        by_store = {}
        for st in stores:
            if st.id is None:
                continue
            pid = cartstatus.fallback_in(item, st, point_key=point)
            if pid is None:
                by_store[st.code] = None
                continue
            # fallback_in проверяет последнюю подтверждённую связь, включая
            # заглушки. Не подменяем её другим, возможно устаревшим артикулом.
            mapping = repo.confirmed_mapping(pid, st.id)
            sku = str(mapping.get("sku") or "") if mapping else ""
            if placeholder_sku(sku, st.code):
                sku = ""
            price = (prices or {}).get(str(pid), {}).get(st.code)
            if price and str(price.get("sku") or "") != sku:
                sku = ""
            by_store[st.code] = {"productId": int(pid), "sku": sku or None}
        decisions[str(item["product_id"])] = by_store
    return {"basketId": int(basket_id), "items": decisions}


def _serialize_connections(stores: list) -> dict[str, dict]:
    by_code = {c.store_code: c for c in store_accounts.connections()}
    raw_runs = cartrun._all()
    out: dict[str, dict] = {}
    for st in stores:
        c = by_code.get(st.code)
        row = cartrun.Row.of(raw_runs.get(st.code))
        last_ts = (
            (row.finished_at or row.started_at)
            if row
            else (c.last_seen_at if c else None)
        )
        # У сервера своя сессия. Только явный отказ на телефоне отменяет
        # сохранённый там вход. Ошибка адреса или связи оставляет его в силе.
        again = bool(getattr(c, "device_login_required", False)
                     or (row and row.state == cartrun.LOGIN and row.login != "store"
                         and (not (c and c.device) or (row.by == cartrun.DEVICE and row.login == "again"))))
        out[st.code] = {
            "store_code": st.code,
            "connected": bool(c and c.connected and not again),
            "connectedAt": c.connected_at if c else None,
            "again": again,
            "last": str(last_ts)[:16].replace("T", " ") if last_ts else None,
            "mode": "session" if (c and c.device) else ("manual" if (c and c.connected) else None),
        }
    return out


def _quote_reason(row: cartrun.Row) -> str | None:
    if row.state == cartrun.LOGIN:
        return "address" if row.login == "store" else "login"
    if row.state == cartrun.REFUSED:
        return "refused"
    if row.state == cartrun.EMPTY:
        return "empty"
    if row.state == cartrun.CANT:
        return "cant"
    if row.state == cartrun.FAILED:
        return "lost" if row.lost else "failed"
    return None


def _serialize_quotes(stores: list, address: str | None) -> dict[str, dict]:
    out: dict[str, dict] = {}
    by_code = {c.store_code: c for c in store_accounts.connections()}
    raw_runs = cartrun._all()
    for st in stores:
        row = cartrun.Row.of(raw_runs.get(st.code))
        if not row or row.state == cartrun.IDLE:
            continue
        if row.state == cartrun.GOING and not cartrun.alive(row):
            lost = row.by == cartrun.DEVICE
            row = cartrun.Row(
                **{**row.__dict__,
                   "state": cartrun.FAILED,
                   "lost": lost,
                   "now": "",
                   "note": cartrun.PHONE_LOST if lost else row.note}
            )
        if row.state == cartrun.GOING:
            status = "collecting"
        elif row.state in (cartrun.DONE, cartrun.SENT):
            status = "ready"
        elif row.state in (cartrun.FAILED, cartrun.REFUSED, cartrun.LOGIN):
            status = "error"
        else:
            status = "idle"
        tot = row.total
        missing_names = [
            str(m.get("name") or "")
            for m in (row.missing or [])
            if isinstance(m, dict) and m.get("name")
        ]
        avail = len(row.landed or [])
        total_cnt = int(row.planned or (avail + len(missing_names)))
        acc = by_code.get(st.code)
        tot_pts = float(tot.points) if (tot and tot.points is not None) else None
        acc_pts = float(acc.points) if (acc and acc.points is not None) else 0.0
        bonus_bal = tot_pts if (tot_pts is not None and tot_pts > 0) else acc_pts
        raw_link = str(row.link or "").strip()
        cart_link = raw_link if raw_link.startswith(("http://", "https://")) else None
        # Ссылка на корзину может существовать без денежной сметы: сохраняем её отдельно.
        # Сумму сети разрешаем использовать лишь после общей проверки netprice и после
        # последней смены адреса. Совпадение состава проверяет клиент по stamp.
        checked_total, _ = netprice.check(row, total_cnt) if total_cnt > 0 else (None, "")
        moved = freshness.moment(location.moved_at())
        taken = freshness.moment((tot.at or row.finished_at) if tot else None)
        after_move = moved is None or (taken is not None and taken > moved)
        totals_usable = bool(status == "ready" and checked_total and after_move)
        items_at = row.finished_at or row.started_at
        items_time = freshness.moment(items_at)
        items_after_move = moved is None or (items_time is not None and items_time > moved)
        items_confirmed = bool(
            status == "ready" and total_cnt > 0 and avail == total_cnt
            and not row.missing and not row.unknown and not row.extra
            and freshness.is_fresh(items_at) and items_after_move
        )
        # `unmatched` сообщает именно о прочитанном составе сети; обычное extra
        # может происходить из журнала телефона и не доказывает чтение при сбое.
        failed_with_read_extra = bool(
            row.state == cartrun.FAILED and row.by == cartrun.DEVICE and not row.lost
            and row.finished_at and row.planned > 0 and missing_names and not row.landed
            and isinstance(row.extra, list)
            and any(isinstance(item, dict) and item.get("unmatched") is True for item in row.extra)
        )
        has_extra_items = bool(
            (status == "ready" or failed_with_read_extra) and not row.lost
            and row.finished_at and total_cnt > 0 and (row.landed or missing_names) and row.stamp
            and isinstance(row.extra, list) and row.extra
            and freshness.is_fresh(items_at) and items_after_move
        )
        # Один срок безопасен и для состава, и для денежного итога: когда они
        # сняты в разное время, доверие к котировке заканчивается по раннему.
        expiries = [freshness.expires_at_ms(items_at)]
        if tot and tot.source == cartrun.NETWORK:
            expiries.append(freshness.expires_at_ms(tot.at or row.finished_at))
        quote_expires = min(expiries) if all(value is not None for value in expiries) else None
        out[st.code] = {
            "store_code": st.code,
            "status": status,
            "reason": _quote_reason(row),
            "basket_id": row.basket_id,
            "stamp": row.stamp or None,
            "updated_at": row.finished_at or row.started_at or None,
            "expires_at_ms": quote_expires,
            "address": address,
            "available_count": avail,
            "total_count": total_cnt,
            "missing_names": missing_names,
            "goods_total": float(tot.goods) if (tot and tot.goods is not None) else None,
            "delivery_fee": float(tot.delivery) if (tot and tot.delivery is not None) else None,
            "service_fee": float(tot.service) if (tot and tot.service is not None) else 0.0,
            "cart_subtotal": tot.cart_subtotal if totals_usable else None,
            "min_order": float(tot.minimal) if (tot and tot.minimal is not None) else None,
            "free_delivery_from": (
                float(tot.free_delivery_from)
                if (tot and tot.free_delivery_from is not None)
                else None
            ),
            "promo_discount": float(tot.discount) if (tot and tot.discount is not None) else 0.0,
            "promo_label": None,
            "bonus_balance": bonus_bal,
            "bonus_max_use": round(bonus_bal, 2),
            "store_total": float(tot.sum) if (tot and tot.source == cartrun.NETWORK) else None,
            "totals_usable": totals_usable,
            "items_confirmed": items_confirmed,
            "has_extra_items": has_extra_items,
            "source": tot.source if tot else None,
            "note": row.note or None,
            "cart_link": cart_link,
        }
    return out


def _fns_state() -> tuple[bool, str | None, str | None]:
    try:
        from app.fns import sync as cabinet

        st = cabinet.status()
        if isinstance(st, dict):
            return (
                bool(st.get("connected")),
                st.get("phone"),
                (str(st.get("last_sync_at") or "").replace("T", " ")[:16] or None),
            )
    except Exception:  # noqa: BLE001
        pass
    return False, None, None


def serialize_workspace(phone: str) -> dict:
    """Собрать полный WorkspaceSnapshot из реальной базы рабочего места."""
    stores = repo.list_stores()
    products_raw = repo.list_products(active_only=False)
    next_product_id = max((p.id for p in products_raw if p.id is not None), default=0) + 1

    cards = [{"id": int(c.id), "bank": c.bank, "name": c.name} for c in repo.list_cards() if c.id is not None]
    offers = [
        {
            "id": int(o.id),
            "card_id": int(o.card_id),
            "store_id": int(o.store_id),
            "percent": float(o.percent),
            "cap_rub": float(o.cap_rub),
            "min_check_rub": float(o.min_check_rub),
            "valid_from": o.valid_from,
            "valid_to": o.valid_to,
            "requires_activation": bool(o.requires_activation),
            "activated": bool(o.activated),
            "cap_used": float(o.cap_used),
        }
        for o in repo.list_offers()
        if o.id is not None
    ]

    baskets_raw = repo.list_baskets()
    baskets = [
        {
            "id": int(b["id"]),
            "name": str(b["name"]),
            "created_at": str(b["created_at"] or "")[:10],
            "source": b["source"] if b["source"] in ("manual", "average", "history") else "manual",
        }
        for b in baskets_raw
    ]
    next_basket_id = max((b["id"] for b in baskets), default=0) + 1

    basket_items: dict[str, list[dict]] = {}
    basket_rows: dict[int, list[dict]] = {}
    for b in baskets:
        bid = b["id"]
        rows = repo.basket_items(bid)
        basket_rows[bid] = rows
        basket_items[str(bid)] = [
            {
                "basket_id": bid,
                "product_id": int(r["product_id"]),
                "qty": float(r["qty"]),
                "preferred_store": r.get("preferred_store") if active_store(r.get("preferred_store")) else None,
                "fallback_product_id": (
                    int(r["fallback_product_id"]) if r.get("fallback_product_id") is not None else None
                ),
            }
            for r in rows
        ]

    basket_product_ids = {pid for items in basket_items.values() for item in items
                          for pid in (item["product_id"], item["fallback_product_id"]) if pid is not None}
    visible = [p for p in products_raw if p.id is not None and (p.active or p.id in basket_product_ids)]
    titles = repo.human_titles({p.id: p.name for p in visible if p.id in basket_product_ids})
    photos = _product_photos([p.id for p in visible], titles)
    bought_ids, _ = _bought_ids()
    products = [
        {"id": p.id, "name": p.name, "title": titles.get(p.id), "brand": p.brand, "weight_g": p.weight_g,
         "unit": "kg" if p.unit == "kg" else "pcs", "category": p.category,
         "active": bool(p.active), "photo": photos.get(p.id), "previouslyBought": p.id in bought_ids}
        for p in visible
    ]
    visible_ids = {str(p.id) for p in visible}
    prices = {pid: values for pid, values in _bulk_latest_prices(calculation_only=phone != users.DEMO).items() if pid in visible_ids}

    last_raw = repo.get_setting(SETTING_LAST_BASKET)
    last_basket_id: int | None = None
    if last_raw:
        try:
            cand = int(last_raw)
            if any(b["id"] == cand for b in baskets):
                last_basket_id = cand
        except ValueError:
            pass
    if last_basket_id is None and baskets:
        last_basket_id = baskets[0]["id"]

    if phone != users.DEMO:
        _filter_fallback_original_prices(basket_rows.get(last_basket_id, []), stores, prices)

    store_by_id = {int(s.id): s for s in stores if s.id is not None}
    history_raw = repo.list_history(limit=600)
    # Повтор покупки переносит товар в новый список, магазин подберём заново.
    habit_stores = chains.orderable() | chains.INACTIVE
    history = []
    for h in history_raw:
        sid = int(h["store_id"]) if h.get("store_id") is not None else 0
        st = store_by_id.get(sid)
        store_code = str(h.get("store_code") or (st.code if st else "unknown"))
        is_service = nonfood.is_service_name(h["raw_name"] or h.get("product_name"))
        is_product = nonfood.is_receipt_product(h["raw_name"], h.get("product_key"))
        history.append(
            {
                "id": int(h["id"]),
                "date": str(h["date"] or "")[:10],
                "store_id": sid,
                "store_code": store_code,
                "store_name": str(h.get("store_name") or (st.name if st else "Магазин")),
                "product_id": int(h["product_id"]) if h.get("product_id") is not None else None,
                "raw_name": str(h["raw_name"] or ""),
                "is_service": is_service,
                "recommendable": bool(h["product_id"] and store_code in habit_stores and is_product),
                "qty": float(h["qty"] or 1),
                "unit_price": float(h["unit_price"] or 0),
                "total": float(h["total"] or 0),
                "receipt_key": str(h.get("receipt_key") or f"row-{h['id']}"),
            }
        )

    receipts_raw = repo.imported_receipts()
    other_receipts = repo.other_store_receipts(limit=5)
    receipts = [
        {
            "key": str(r["key"]),
            "date": str(r.get("date") or "")[:10],
            "store": str(r.get("store") or "Магазин"),
            "total": float(r.get("total") or 0),
            "rows": int(r.get("rows") or 0),
            "source": str(r.get("source") or "paste"),
        }
        for r in receipts_raw
    ]

    addr = location.address()
    pt = location.point()
    connections = _serialize_connections(stores)
    store_quotes = _serialize_quotes(stores, addr)
    store_perks = _active_perks()
    apply_bonuses_raw = repo.get_setting(SETTING_APPLY_BONUSES)
    apply_bonuses = False if apply_bonuses_raw == "0" else True
    repeated = _load_json_setting(SETTING_REPEATED, None)
    if not isinstance(repeated, dict):
        repeated = None
    fns_connected, fns_phone, fns_synced_at = _fns_state()
    _, active_stamp = _active_basket_id_and_stamp()

    return {
        "phone": phone,
        "phoneLabel": users.display(phone),
        "isDemo": phone == users.DEMO,
        "address": addr,
        "point": [pt[0], pt[1]] if pt else None,
        "stores": [
            {
                "id": int(s.id),
                "code": s.code,
                "name": s.name,
                "delivery_fee": float(s.delivery_fee),
                "free_delivery_from": float(s.free_delivery_from),
                "min_order": float(s.min_order),
                "connector_type": s.connector_type,
            }
            for s in stores
            if s.id is not None
        ],
        "products": products,
        "nextProductId": next_product_id,
        "prices": prices,
        "cards": cards,
        "offers": offers,
        "baskets": baskets,
        "nextBasketId": next_basket_id,
        "basketItems": basket_items,
        "fallbacks": _serialize_fallbacks(last_basket_id, basket_rows.get(last_basket_id, []), stores, prices),
        "history": history,
        "receipts": receipts,
        "otherReceipts": {"count": repo.saved_receipt_count() - len(receipts), "recent": [
            {k: r[k] for k in ("key", "date", "store", "total")} for r in other_receipts]},
        "connections": connections,
        "storeQuotes": store_quotes,
        "storePerks": store_perks,
        "applyBonuses": apply_bonuses,
        "lastBasketId": last_basket_id,
        "basketStamp": active_stamp or None,
        "repeated": repeated,
        "fnsConnected": fns_connected,
        "fnsPhone": fns_phone,
        "fnsSyncedAt": fns_synced_at,
        "syncedAt": _now_iso(),
    }


# ---------- импорт товара из единого каталога data/catalog.db ----------

def _import_catalog_product(catalog_item_id: int, fallback_data: dict | None = None) -> int | None:
    """Перенести товар из data/catalog.db в личную basket.db со всеми связями и ценами."""
    store_by_code = {s.code: int(s.id) for s in repo.list_stores() if s.id is not None}
    name = str((fallback_data or {}).get("name") or "").strip()
    brand = (fallback_data or {}).get("brand")
    weight_g = (fallback_data or {}).get("weight_g")
    unit = "kg" if (fallback_data or {}).get("unit") == "kg" else "pcs"
    category = (fallback_data or {}).get("category")

    rows: list[dict] = []
    try:
        from app.catalog import store as catalog_store

        item = catalog_store.item(catalog_item_id)
        if item:
            name = str(item.get("name") or name).strip()
            brand = item.get("brand") or brand
            weight_g = item.get("weight_g") if item.get("weight_g") is not None else weight_g
            unit = "kg" if item.get("unit") == "kg" else unit
            category = item.get("category") or category
        rows = catalog_store.item_rows(catalog_item_id) or []
    except Exception:  # noqa: BLE001
        pass

    if not name:
        return None

    # Название не идентифицирует товар: одинаково могут называться разные
    # фасовки и даже разные товары одной фасовки. Сначала ищем тот же master;
    # старую личную карточку без master можно использовать лишь при совпадении
    # характеристик и отсутствии подтверждённых связей с магазинами.
    def normalized(value):
        return str(value or "").strip().casefold()

    weight = float(weight_g) if weight_g is not None else None
    # Выбор и закрепление карточки — одна транзакция, иначе два параллельных
    # импорта разных master могут выбрать одну свободную личную карточку.
    with db.get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        linked = conn.execute(
            "SELECT * FROM products WHERE master_id=? ORDER BY active DESC, id LIMIT 1",
            (catalog_item_id,),
        ).fetchone()
        candidates = [] if linked else conn.execute(
            "SELECT * FROM products p WHERE master_id IS NULL AND NOT EXISTS "
            "(SELECT 1 FROM product_mapping m WHERE m.product_id=p.id AND m.confirmed=1)"
        ).fetchall()
        same = [r for r in candidates if normalized(r["name"]) == normalized(name)
                and normalized(r["brand"]) == normalized(brand)
                and r["weight_g"] == weight and r["unit"] == unit]
        existing = linked or (same[0] if len(same) == 1 else None)
        if existing:
            if not existing["active"] and not rows:
                return None
            pid = int(existing["id"])
            if not existing["active"]:
                conn.execute("UPDATE products SET active=1 WHERE id=?", (pid,))
            if not linked:
                conn.execute("UPDATE products SET master_id=?, master_method=?, master_at=? WHERE id=?",
                             (catalog_item_id, "catalog", repo.NOW(), pid))
        else:
            cur = conn.execute(
                "INSERT INTO products (name, brand, weight_g, unit, category, active, master_id, master_method, master_at) "
                "VALUES (?,?,?,?,?,1,?,?,?)",
                (name, brand, weight, unit, category, catalog_item_id, "catalog", repo.NOW()),
            )
            pid = int(cur.lastrowid)
        conn.commit()

    for r in rows:
        chain = str(r.get("chain") or "").strip().lower()
        sid = store_by_code.get(chain)
        sku = str(r.get("sku") or "").strip()
        if not sid or not sku:
            continue
        sp_id = repo.upsert_store_product(
            sid,
            sku,
            str(r.get("name") or name),
            weight_g=float(r["weight_g"]) if r.get("weight_g") is not None else None,
            unit=r.get("unit"),
            url=r.get("url"),
        )
        repo.confirm_mapping(pid, sp_id, confirmed=True, method="master")
        price_val = r.get("price")
        # first_seen — дата появления карточки, а не наблюдения цены. Каталог
        # может нести старую цену из базы без подтверждения сети (price_seen=None).
        price_seen = r.get("price_seen")
        if price_val is not None and price_seen:
            try:
                p_num = float(price_val)
                if p_num > 0:
                    repo.save_price(
                        sp_id,
                        p_num,
                        in_stock=bool(r.get("in_stock")),
                        fetched_at=price_seen,
                        source="live",
                    )
            except (TypeError, ValueError):
                pass
    return pid


# ---------- сохранение снимка SPA обратно в SQLite ----------

class UnknownBasketProduct(ValueError):
    """The submitted basket contains a line that has no persistent product."""


class UnknownAlternative(ValueError):
    """Не удалось однозначно определить выбранный пользователем аналог."""


def _apply_sync(body: dict) -> bool:
    """Применить правки и сообщить, нужно ли вернуть клиенту постоянные ID."""
    # 1. Товары (включая новые из каталога с отрицательными временными ID)
    pid_map: dict[int, int] = {}
    skipped_archived = False
    existing_pids = {int(p.id) for p in repo.list_products(active_only=False) if p.id is not None}
    raw_products = body.get("products")
    if isinstance(raw_products, list):
        for p in raw_products:
            if not isinstance(p, dict):
                continue
            raw_id = p.get("id")
            if raw_id is None:
                continue
            try:
                pid_int = int(raw_id)
            except (TypeError, ValueError):
                continue
            if pid_int < 0:
                imported_id = _import_catalog_product(-pid_int, p)
                if imported_id:
                    pid_map[pid_int] = imported_id
            elif pid_int not in existing_pids and p.get("name"):
                new_id = repo.upsert_product(
                    Product(
                        id=None,
                        name=str(p["name"]).strip(),
                        brand=p.get("brand"),
                        weight_g=float(p["weight_g"]) if p.get("weight_g") is not None else None,
                        unit="kg" if p.get("unit") == "kg" else "pcs",
                        category=p.get("category"),
                        active=bool(p.get("active", True)),
                    )
                )
                pid_map[pid_int] = new_id
                existing_pids.add(new_id)

    # 2. Корзины и позиции
    raw_baskets = body.get("baskets")
    raw_items = body.get("basketItems")
    basket_id_map: dict[int, int] = {}
    if isinstance(raw_baskets, list):
        with db.get_conn() as conn:
            current_ids = {
                int(r["id"]) for r in conn.execute("SELECT id FROM baskets").fetchall()
            }
            kept_ids: set[int] = set()
            for b in raw_baskets:
                if not isinstance(b, dict):
                    continue
                try:
                    bid = int(b.get("id") or 0)
                except (TypeError, ValueError):
                    bid = 0
                name = str(b.get("name") or "Корзина").strip() or "Корзина"
                created_at = str(b.get("created_at") or _now_iso()[:10])[:19]
                source = b.get("source") if b.get("source") in ("manual", "average", "history") else "manual"
                if bid in current_ids:
                    conn.execute(
                        "UPDATE baskets SET name=?, source=? WHERE id=?",
                        (name, source, bid),
                    )
                    basket_id_map[bid] = bid
                    kept_ids.add(bid)
                elif bid > 0:
                    conn.execute(
                        "INSERT INTO baskets (id, name, created_at, source) VALUES (?,?,?,?)",
                        (bid, name, created_at, source),
                    )
                    basket_id_map[bid] = bid
                    kept_ids.add(bid)
                else:
                    cur = conn.execute(
                        "INSERT INTO baskets (name, created_at, source) VALUES (?,?,?)",
                        (name, created_at, source),
                    )
                    new_bid = int(cur.lastrowid)
                    basket_id_map[bid] = new_bid
                    kept_ids.add(new_bid)

            for obsolete in current_ids - kept_ids:
                conn.execute("DELETE FROM baskets WHERE id=?", (obsolete,))

            if isinstance(raw_items, dict):
                store_codes = {s.code for s in repo.list_stores()}
                active_pids = {
                    int(r["id"]) for r in conn.execute("SELECT id FROM products WHERE active=1")
                }
                for key, item_list in raw_items.items():
                    try:
                        orig_bid = int(key)
                    except (TypeError, ValueError):
                        continue
                    real_bid = basket_id_map.get(orig_bid)
                    if not real_bid or real_bid not in kept_ids:
                        continue
                    previous_lines = {pid: (fb, pref) for pid, fb, pref in conn.execute(
                        "SELECT product_id, fallback_product_id, preferred_store FROM basket_items WHERE basket_id=?",
                        (real_bid,),
                    )}
                    valid_pids = active_pids | previous_lines.keys() | {
                        fb for fb, _ in previous_lines.values() if fb is not None
                    }
                    conn.execute("DELETE FROM basket_items WHERE basket_id=?", (real_bid,))
                    if not isinstance(item_list, list):
                        continue
                    for item in item_list:
                        if not isinstance(item, dict):
                            continue
                        try:
                            orig_pid = int(item.get("product_id") or 0)
                            qty = float(item.get("qty") or 0)
                        except (TypeError, ValueError):
                            continue
                        real_pid = pid_map.get(orig_pid, orig_pid)
                        if qty <= 0:
                            continue
                        if real_pid not in valid_pids:
                            if real_pid in existing_pids:
                                # Older snapshots can still contain deliberately
                                # archived receipt lines. Do not resurrect them.
                                skipped_archived = True
                                continue
                            # Roll back the basket transaction, including deleted rows.
                            raise UnknownBasketProduct(orig_pid)
                        old_fb, previous = previous_lines.get(real_pid, (None, None))
                        # Старый APK может не знать про аналог. Убрать его можно
                        # явным null. Ошибка импорта не должна стирать прежний выбор.
                        fb = item.get("fallback_product_id", old_fb)
                        fb_id = None
                        if fb is not None:
                            if isinstance(fb, str) and re.fullmatch(r"-?[0-9]{1,19}", fb):
                                fb = int(fb)
                            if type(fb) is not int:
                                raise UnknownAlternative
                            fb_id = pid_map.get(fb, fb)
                            if fb_id not in valid_pids or fb_id == real_pid:
                                raise UnknownAlternative
                        preferred_store = item.get("preferred_store", previous)
                        if preferred_store is None and "fallback_product_id" not in item and old_fb is not None:
                            preferred_store = previous
                        if not isinstance(preferred_store, str) or preferred_store not in store_codes:
                            # Старая привязка скрыта. Синхронизация не переносит её на новые товары.
                            preferred_store = previous if previous and not active_store(previous) else None
                        conn.execute(
                            "INSERT INTO basket_items (basket_id, product_id, qty, fallback_product_id, preferred_store)"
                            " VALUES (?,?,?,?,?) ON CONFLICT(basket_id, product_id) DO UPDATE SET "
                            "qty=ROUND(basket_items.qty + excluded.qty, 3), "
                            "fallback_product_id=COALESCE(excluded.fallback_product_id, basket_items.fallback_product_id), "
                            "preferred_store=COALESCE(excluded.preferred_store, basket_items.preferred_store)",
                            (real_bid, real_pid, qty, fb_id, preferred_store),
                        )
            conn.commit()

    if "lastBasketId" in body:
        last_val = body.get("lastBasketId")
        if last_val is None:
            repo.set_setting(SETTING_LAST_BASKET, None)
        else:
            try:
                mapped = basket_id_map.get(int(last_val), int(last_val))
                repo.set_setting(SETTING_LAST_BASKET, str(mapped))
            except (TypeError, ValueError):
                pass

    if "repeated" in body:
        rep = body.get("repeated")
        repo.set_setting(
            SETTING_REPEATED,
            json.dumps(rep, ensure_ascii=False) if isinstance(rep, dict) else None,
        )

    # 3. Адрес и точка на карте
    if "address" in body:
        addr = str(body.get("address") or "").strip() or None
        previous_addr = (location.address() or "").strip()
        location.save_address(addr)
        if previous_addr and not addr:
            repo.set_setting(location.KEY_MOVED, repo.NOW())
    if "point" in body:
        pt = body.get("point")
        if isinstance(pt, (list, tuple)) and len(pt) == 2:
            location.save_point(pt[0], pt[1])
        elif pt is None:
            location.save_point(None, None)

    # 4. Подключения магазинов
    raw_conns = body.get("connections")
    if isinstance(raw_conns, dict):
        for code, st in raw_conns.items():
            if code not in store_accounts.ABILITIES or not isinstance(st, dict):
                continue
            want = bool(st.get("connected"))
            cur = store_accounts.connection(code)
            if want and not cur.connected:
                store_accounts.mark_connected(
                    code,
                    device=(st.get("mode") == "session"),
                    confirmed_on_device=False,
                )
            elif not want and cur.connected and (not cur.device or (
                st.get("disconnectSeen") and st["disconnectSeen"] == cur.connected_at
            )):
                store_accounts.forget(code)

    # 5. Перки/скидки/бонусы сетей и флаг списания бонусов
    if isinstance(body.get("storePerks"), dict):
        saved = _load_json_setting(SETTING_STORE_PERKS, {})
        perks = {code: value for code, value in saved.items() if not active_store(code)}
        perks.update({code: value for code, value in body["storePerks"].items() if active_store(code)})
        repo.set_setting(SETTING_STORE_PERKS, json.dumps(perks, ensure_ascii=False))
    if "applyBonuses" in body:
        repo.set_setting(SETTING_APPLY_BONUSES, "1" if body["applyBonuses"] else "0")

    # 6. Карты и предложения кэшбэка
    raw_cards = body.get("cards")
    raw_offers = body.get("offers")
    if isinstance(raw_cards, list) and isinstance(raw_offers, list):
        valid_store_ids = {int(s.id) for s in repo.list_stores() if s.id is not None}
        with db.get_conn() as conn:
            # Клиент видит только действующие сети, поэтому не стираем
            # скрытые предложения оставшихся карт при синхронизации.
            conn.executemany("DELETE FROM offers WHERE store_id=?", [(sid,) for sid in valid_store_ids])
            existing_cards = {r[0] for r in conn.execute("SELECT id FROM cards")}
            card_id_map: dict[int, int] = {}
            for c in raw_cards:
                if not isinstance(c, dict):
                    continue
                try:
                    cid = int(c.get("id") or 0)
                except (TypeError, ValueError):
                    cid = 0
                bank = str(c.get("bank") or "Банк").strip() or "Банк"
                name = str(c.get("name") or "Карта").strip() or "Карта"
                if cid > 0:
                    conn.execute("INSERT INTO cards (id, bank, name) VALUES (?,?,?) ON CONFLICT(id)"
                                 " DO UPDATE SET bank=excluded.bank, name=excluded.name", (cid, bank, name))
                    card_id_map[cid] = cid
                else:
                    cur = conn.execute("INSERT INTO cards (bank, name) VALUES (?,?)", (bank, name))
                    card_id_map[cid] = int(cur.lastrowid)

            removed_cards = existing_cards - set(card_id_map.values())
            conn.executemany("DELETE FROM cards WHERE id=?", [(cid,) for cid in removed_cards])
            for o in raw_offers:
                if not isinstance(o, dict):
                    continue
                try:
                    orig_cid = int(o.get("card_id") or 0)
                    sid = int(o.get("store_id") or 0)
                except (TypeError, ValueError):
                    continue
                real_cid = card_id_map.get(orig_cid)
                if not real_cid or sid not in valid_store_ids:
                    continue
                conn.execute(
                    """
                    INSERT INTO offers (
                        card_id, store_id, percent, cap_rub, min_check_rub,
                        valid_from, valid_to, requires_activation, activated, cap_used
                    ) VALUES (?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        real_cid,
                        sid,
                        float(o.get("percent") or 0),
                        float(o.get("cap_rub") or 0),
                        float(o.get("min_check_rub") or 0),
                        o.get("valid_from"),
                        o.get("valid_to"),
                        1 if o.get("requires_activation") else 0,
                        1 if o.get("activated", True) else 0,
                        float(o.get("cap_used") or 0),
                    ),
                )
            conn.commit()


    return skipped_archived or any(pid != saved for pid, saved in pid_map.items()) or any(
        bid != saved for bid, saved in basket_id_map.items()
    )


# ---------- поиск по личной базе и единому каталогу data/catalog.db ----------

def _bought_ids() -> tuple[set[int], set[int]]:
    rows = db.query("SELECT DISTINCT h.product_id, p.master_id FROM purchase_history h"
                    " JOIN products p ON p.id=h.product_id WHERE h.qty>0 AND h.total>=0")
    return ({int(r["product_id"]) for r in rows},
            {int(r["master_id"]) for r in rows if r["master_id"]})


_MILK_DERIVATIVE_RE = re.compile(
    r"сгущен|кокосов|соев|овсян|миндал|рисов|гречнев|фундуч|бананов|коктейл|сухое|\bсух\."
    r"|какао|кофейн|\bкофе\b|хлопь|батончик|сырок|творож|печень|вафл|конфет|шоколад"
    r"|морожен|крем|гель|мыло|лосьон|шампун|стирк|молочк"
)
_EGG_DERIVATIVE_RE = re.compile(
    r"декорат|шоколад|сюрприз|пасхальн|мармелад|сладк|подар|короб|глазур|игруш"
    r"|подставк|краск|наклейк|конфет|желе|киндер|kinder|термоэтикетк|окраш"
)
_PREPOSITION_BEFORE_RE = r"(?:^|\s)(?:с|со|из|под|для|в|вкусом)\s+"


def _search_relevance(query: str, name: str, category: str | None = None) -> int:
    """Ступень релевантности названия к запросу (0 — сам продукт, 1 — рядом с началом,
    2 — производный/добавка/второстепенное вхождение, 3 — сувенир/сладость/непродукт)."""
    q_low = query.casefold().replace("ё", "е")
    n_low = (name or "").casefold().replace("ё", "е")
    q_words = re.findall(r"[0-9a-zа-я]+", q_low)
    n_words = re.findall(r"[0-9a-zа-я]+", n_low)
    if not q_words or not n_words:
        return 0
    first = q_words[0]

    is_milk_q = any(w.startswith("молок") for w in q_words)
    is_egg_q = any(w in ("яйцо", "яйца") or w.startswith("яйц") for w in q_words)

    if is_egg_q and not _EGG_DERIVATIVE_RE.search(q_low) and _EGG_DERIVATIVE_RE.search(n_low):
        return 3
    if is_milk_q and not _MILK_DERIVATIVE_RE.search(q_low) and _MILK_DERIVATIVE_RE.search(n_low):
        return 2

    # «Куриное яйцо …» / «Яйцо куриное …» — прямой хит для запроса «яйца» / «яйцо».
    if is_egg_q:
        if n_words[0] in ("яйцо", "яйца") or (len(n_words) >= 2 and n_words[0].startswith("курин") and n_words[1] in ("яйцо", "яйца")):
            return 0
        if any(w in ("яйцо", "яйца") for w in n_words[:3]) and not re.search(_PREPOSITION_BEFORE_RE + r"яйц", n_low):
            return 1
        return 2

    # Если главное слово запроса встречается только после предлога («с молоком», «под яйцо», «в бачок омывателя») — это не сам товар.
    first_esc = re.escape(first)
    if re.search(_PREPOSITION_BEFORE_RE + first_esc, n_low) and not n_words[0].startswith(first):
        return 2

    if n_words[0] == first or n_words[0].startswith(first):
        return 0
    if any(w == first or w.startswith(first) for w in n_words[:2]):
        return 1
    return 2


def _search_order(item: dict, chain: str | None, query: str = "", chains: set[str] | None = None) -> tuple:
    allowed = {chain} if chain else chains
    prices = [p for code, p in item["prices"].items() if not allowed or code in allowed]
    minimum = min((value for p in prices if (not item["available"] or p["in_stock"])
                   and (value := search_price(p)) is not None), default=float("inf"))
    rel = _search_relevance(query, item["product"].get("name") or "", item["product"].get("category"))
    return not item["product"]["previouslyBought"], not item["available"], rel, minimum


def _search_products(query: str, limit: int = 30, chain: str | None = None,
                     chains: set[str] | None = None) -> list[dict]:
    q = " ".join((query or "").split())
    if len(q) < 2:
        return []
    allowed_chains: set[str] | None = {chain} if chain else (set(chains) if chains else None)
    if allowed_chains:
        allowed_chains = {code for code in allowed_chains if active_store(code)}
        if not allowed_chains:
            return []

    def normalized(s: str) -> str:
        s = re.sub(r"\bяйцо\b", "яйца", s.casefold())
        return re.sub(r"\bc([012])\b", r"с\1", s)

    words = normalized(q).split()
    bought_ids, bought_masters = _bought_ids()
    prices_map = _bulk_latest_prices()
    all_prods = repo.list_products(active_only=True)
    own_hits = [
        p for p in all_prods
        if all(word in normalized(f"{p.name} {p.brand or ''}") for word in words)
        or normalized(p.category or "") == normalized(q)
    ]
    if chain:
        own_hits = [p for p in own_hits if prices_map.get(str(p.id), {}).get(chain, {}).get("in_stock")]
    titles: dict[int, str] = {}
    results: list[dict] = []
    pending_details: dict[int, list[tuple[str,str]]] = {}

    for p in own_hits:
        if p.id is None:
            continue
        raw_prices = {code: price for code, price in prices_map.get(str(int(p.id)), {}).items()
                      if price.get("source") != "fallback"}
        if allowed_chains:
            p_prices = {code: price for code, price in raw_prices.items() if code in allowed_chains}
            # Личный товар без цен вообще (только что добавлен/из чека) оставляем;
            # если цены есть только в неподключённых сетях — скрываем.
            if raw_prices and not any(s.get("in_stock") and search_price(s) is not None for s in p_prices.values()):
                continue
        else:
            p_prices = raw_prices
        chains_n = sum(bool(s["in_stock"] and search_price(s) is not None) for s in p_prices.values())
        size = pack_size_label(p.weight_g, p.unit, p.name, titles.get(int(p.id)))
        small_parts = [x for x in (size, p.brand or "") if x]
        if chain and not (p_prices.get(chain, {}).get("in_stock") and search_price(p_prices[chain]) is not None):
            continue
        if chains_n:
            small_parts.append("в 1 сети" if chains_n == 1 else f"в {chains_n} сетях")
        else:
            small_parts.append("нет подтверждённого предложения")
        results.append(
            {
                "product": {
                    "id": int(p.id),
                    "name": p.name,
                    "title": titles.get(int(p.id)),
                    "brand": p.brand,
                    "weight_g": p.weight_g,
                    "unit": "kg" if p.unit == "kg" else "pcs",
                    "category": p.category,
                    "active": True,
                    "photo": None,
                    "previouslyBought": p.id in bought_ids,
                },
                "prices": p_prices,
                "chainsCount": chains_n,
                "available": any(v["in_stock"] for k, v in p_prices.items() if not allowed_chains or k in allowed_chains),
                "small": " · ".join(small_parts),
            }
        )

    # Добираем из единого каталога data/catalog.db
    if limit > 0:
        try:
            from app.catalog import store as catalog_store

            conn = catalog_store.connect()
            try:
                linked = db.query("SELECT id,master_id FROM products WHERE active=1 AND master_id IS NOT NULL"
                                  " ORDER BY id")
                aliases = dict(conn.execute("SELECT old_id,new_id FROM item_aliases"))
                def canonical(mid: int) -> int:
                    return (catalog_store.resolve_alias(mid, conn) or mid) if mid in aliases else mid
                personal_ids = {}
                for record in linked:
                    mid, pid = canonical(int(record["master_id"])), int(record["id"])
                    if mid not in personal_ids or pid in bought_ids:
                        personal_ids[mid] = pid
                bought_masters = {canonical(mid) for mid in bought_masters}
                hits = catalog_store.search_items(
                    q,
                    limit=max(limit * 4, 120),
                    conn=conn,
                    by_name=True,
                    chain=chain,
                    chains=allowed_chains if not chain else None,
                    purchased=bought_masters,
                )
                candidate_hits = []
                for h in hits:
                    item_id = int(h.get("id") or 0)
                    name = str(h.get("name") or "").strip()
                    if not item_id or not name:
                        continue
                    candidate_hits.append((item_id, name, h))
                rows_by_item = catalog_store.batch_item_rows(
                    [item_id for item_id, _, _ in candidate_hits], conn=conn
                )
                for item_id, name, h in candidate_hits:
                    rows = [r for r in rows_by_item.get(item_id) or [] if active_store(r.get("chain"))]
                    if not rows:
                        continue
                    cat_prices: dict[str, dict] = {}
                    photo_url: str | None = None
                    for r in rows:
                        if not photo_url:
                            photo_url = _thumbnail_url(r.get("photo_digest"))
                        store_code = str(r.get("chain") or "").strip().lower()
                        if allowed_chains and store_code not in allowed_chains:
                            continue
                        price_val = r.get("price")
                        if not store_code or price_val is None:
                            continue
                        try:
                            pv = float(price_val)
                        except (TypeError, ValueError):
                            continue
                        if pv <= 0:
                            continue
                        stock = bool(r.get("in_stock"))
                        prior = cat_prices.get(store_code)
                        if prior and (not prior["in_stock"], prior["price"]) <= (not stock, pv):
                            continue
                        cat_prices[store_code] = {
                            "store_code": store_code,
                            "sku": str(r.get("sku") or ""),
                            "raw_name": str(r.get("name") or name),
                            "price": pv,
                            "unit": ("kg" if r.get("unit") in ("kg", "кг") else "pcs") if r.get("unit") else None,
                            "weight_g": float(r["weight_g"]) if r.get("weight_g") is not None else None,
                            "price_per_kg": None,
                            "in_stock": stock,
                            "fetched_at": str(r.get("price_seen") or r.get("first_seen") or ""),
                            # first_seen подтверждает товар, а не наблюдение цены.
                            "expires_at_ms": freshness.expires_at_ms(r.get("price_seen")),
                            "source": "live",
                        }
                    if chain and not cat_prices.get(chain, {}).get("in_stock"):
                        continue
                    if allowed_chains and not any(s.get("in_stock") for s in cat_prices.values()):
                        continue
                    chains_n = sum(bool(s["in_stock"]) for s in cat_prices.values())
                    unit = "kg" if h.get("unit") == "kg" else "pcs"
                    size = pack_size_label(h.get("weight_g"), unit, name, h.get("title"))
                    small_parts = [x for x in (size, h.get("brand") or "") if x]
                    if chains_n:
                        small_parts.append("каталог · в 1 сети" if chains_n == 1 else f"каталог · в {chains_n} сетях")
                    else:
                        small_parts.append("цена не подтверждена")
                    pid = personal_ids.get(item_id, -item_id)
                    scoped = [r for r in rows if not allowed_chains or r["chain"] in allowed_chains]
                    pending_details[pid] = [(r["chain"], r["sku"]) for r in scoped
                        if r["chain"] in ("lenta", "vkusvill") and not r.get("detail_requested_at")
                        and (not r.get("price") or (r["chain"] == "lenta" and r.get("in_stock") is None))]
                    if not chains_n:
                        if any(r.get("in_stock") for r in scoped):
                            small_parts[-1] = "есть в наличии · цена не указана"
                        elif all(r.get("in_stock") == 0 for r in scoped):
                            small_parts[-1] = "нет в наличии"
                        else:
                            small_parts[-1] = "наличие неизвестно" if cat_prices else "цена и наличие неизвестны"
                    results.append(
                        {
                            "product": {
                                "id": pid,
                                "name": name,
                                "brand": h.get("brand"),
                                "weight_g": float(h["weight_g"]) if h.get("weight_g") is not None else None,
                                "unit": unit,
                                "category": h.get("category"),
                                "active": True,
                                "photo": photo_url,
                                "previouslyBought": item_id in bought_masters,
                            },
                            "prices": cat_prices,
                            "chainsCount": chains_n,
                            "available": any(r.get("in_stock") and (not allowed_chains or r["chain"] in allowed_chains)
                                             for r in rows),
                            "small": " · ".join(small_parts),
                        }
                    )
            finally:
                conn.close()
        except Exception:  # noqa: BLE001 — отсутствие catalog.db не ломает поиск
            pass

    results.sort(key=lambda item: _search_order(item, chain, q, allowed_chains))
    visible: list[dict] = []
    ids: set[int] = set()
    for row in results:
        pid = row["product"]["id"]
        if pid not in ids:
            visible.append(row)
            ids.add(pid)
            if len(visible) == limit:
                break
    photos = _product_photos([row["product"]["id"] for row in visible if row["product"]["id"] > 0], titles)
    for row in visible:
        p = row["product"]
        if p["id"] > 0:
            p.update(photo=photos.get(p["id"]) or p.get("photo"), title=titles.get(p["id"]))
            _, separator, rest = row["small"].partition(" · ")
            row["small"] = pack_size_label(p.get("weight_g"), p.get("unit"), p.get("name"), p.get("title")) + separator + rest
    cards = [card for row in visible[:5] for card in pending_details.get(row["product"]["id"], [])]
    if cards:
        try:
            catalog_store.request_details(cards)
        except sqlite3.OperationalError:
            pass  # A busy catalogue still serves its results. The nightly scan also finds these gaps.
    return visible


# ---------- ручной импорт чека текстом ----------

def _parse_receipt_lines(text: str) -> list[tuple[str, float, float]]:
    out: list[tuple[str, float, float]] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if ";" in line or "\t" in line:
            parts = [p.strip() for p in re.split(r"[;\t]+", line) if p.strip()]
            if len(parts) >= 3:
                name = parts[0]
                try:
                    qty = max(0.01, float(parts[1].replace(",", ".")))
                    price = float(re.sub(r"[^\d.,]", "", parts[2]).replace(",", "."))
                    if name and price > 0:
                        out.append((name, qty, price))
                        continue
                except ValueError:
                    pass
            elif len(parts) == 2:
                name = parts[0]
                try:
                    price = float(re.sub(r"[^\d.,]", "", parts[1]).replace(",", "."))
                    if name and price > 0:
                        out.append((name, 1.0, price))
                        continue
                except ValueError:
                    pass
        m = re.match(r"^(.+?)\s+(?:[-—–]\s*)?(\d+(?:[.,]\d{1,2})?)\s*(?:₽|р\.?|руб\.?)?$", line, re.I)
        if m:
            name = m.group(1).strip(" -—–")
            price = float(m.group(2).replace(",", "."))
            if name and price > 0:
                out.append((name, 1.0, price))
    return out


# ---------- подсказки адреса и тайлы карты ----------

def _tile_path(z: int, x: int, y: int) -> str:
    return os.path.join(config.ROOT, "data", "tiles", str(z), str(x), f"{y}.png")


def _tile_allowed() -> bool:
    key = current_spa_phone() or request.remote_addr or "?"
    now = time.time()
    with _tile_lock:
        start, count = _tile_hits.get(key, (now, 0))
        if now - start >= TILE_WINDOW_SEC:
            start, count = now, 0
        if count >= TILES_PER_HOUR:
            _tile_hits[key] = (start, count)
            return False
        count += 1
        _tile_hits[key] = (start, count)
        return True


def _serve_tile(z: int, x: int, y: int):
    edge = 1 << z
    if not (TILE_MIN_Z <= z <= TILE_MAX_Z) or not (0 <= x < edge and 0 <= y < edge):
        return Response("нет такого тайла", status=404, mimetype="text/plain")
    path = _tile_path(z, x, y)
    data: bytes | None = None
    try:
        if os.path.exists(path) and (time.time() - os.path.getmtime(path)) <= TILE_TTL_SEC:
            with open(path, "rb") as fh:
                raw = fh.read()
                if raw.startswith(PNG_MAGIC):
                    data = raw
    except OSError:
        data = None

    if data is None:
        if not _tile_allowed():
            return Response("карта ненадолго отдыхает", status=429, mimetype="text/plain")
        try:
            r = requests.get(
                TILE_URL.format(z=z, x=x, y=y),
                headers={"User-Agent": TILE_UA, "Accept": "image/png,image/*;q=0.8"},
                timeout=8.0,
            )
            if r.status_code == 404:
                return Response("тайла нет", status=404, mimetype="text/plain")
            if r.status_code != 200 or not (r.content or b"").startswith(PNG_MAGIC):
                return Response("тайл недоступен", status=502, mimetype="text/plain")
            data = r.content
            folder = os.path.dirname(path)
            os.makedirs(folder, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".tile-", suffix=".tmp", dir=folder)
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp, path)
        except Exception:  # noqa: BLE001
            return Response("тайл недоступен", status=502, mimetype="text/plain")

    resp = Response(data, mimetype="image/png")
    resp.headers["Cache-Control"] = TILE_CACHE_CONTROL
    return resp


def _active_basket_id_and_stamp() -> tuple[int | None, str]:
    """Текущая активная корзина и её отпечаток состава."""
    baskets = repo.list_baskets()
    if not baskets:
        return None, ""
    raw_last = repo.get_setting(SETTING_LAST_BASKET)
    active_id = None
    if raw_last:
        try:
            cand = int(raw_last)
            if any(int(b["id"]) == cand for b in baskets):
                active_id = cand
        except (TypeError, ValueError):
            pass
    if active_id is None:
        active_id = int(baskets[0]["id"])
    items = repo.basket_items(active_id)
    if not items:
        return active_id, ""
    return active_id, cartrun.stamp_of(active_id)


def _auto_start_server_carts(phone: str, basket_id: int | None, stamp: str) -> list[str]:
    """Параллельно запустить серверные сети (дорога LINK: Лента, ВкусВилл) при правке корзины.

    Не трогает сети телефона (Пятёрочка, Самокат, Дикси, Перекрёсток, Магнит) и не мешает
    Android-сборке: по одному daemon-потоку на сеть, только если для этого stamp ещё не собрано.
    """
    if not phone or phone == users.DEMO or basket_id is None or not stamp:
        return []
    started: list[str] = []
    # road("metro") загружает пакет коннекторов. Завершаем инициализацию
    # до запуска потока Ленты, который импортирует модуль из того же пакета.
    routes = {}
    for code in cartrun.networks():
        try:
            routes[code] = cartrun.road(code)
        except ImportError as exc:
            log.warning("Не удалось загрузить коннектор %s при синхронизации: %s", code, exc)
    for code, road in routes.items():
        if road != cartrun.LINK:
            if code == "lenta":
                try:
                    if cartrun.attach_link_bg(phone, code, int(basket_id), stamp):
                        started.append(code)
                except Exception as exc:  # noqa: BLE001
                    log.debug("MCP-ссылка lenta не стартовала: %s", exc)
            continue
        cur = cartrun.get(code)
        if cartrun.alive(cur):
            started.append(code)
            continue
        if (
            cur is not None
            and cur.state == cartrun.DONE
            and cur.basket_id == int(basket_id)
            and cur.stamp == stamp
        ):
            continue
        try:
            rows = cartrun.start(phone, int(basket_id), only=code)
            if any(r.code == code and r.state == cartrun.GOING for r in rows):
                started.append(code)
        except Exception as exc:  # noqa: BLE001 — фоновый старт не должен ломать /api/sync
            log.warning("автосборка %s после sync не стартовала: %s", code, exc)
    return started


# ---------- регистрация маршрутов на Blueprint api ----------

def register_routes(bp: Blueprint) -> None:
    """Повесить все маршруты React SPA на общий Blueprint /api (endpoint api.*)."""

    @bp.route("/auth/me", methods=["GET"])
    def spa_auth_me():
        phone = current_spa_phone()
        payload = {"ok": True, **_auth_payload(phone)}
        if phone:
            payload["token"] = issue_token(phone)
        update = apk.update_for(device.app_version())
        if update and apk.fresh_path():
            payload["apkUpdate"] = {
                "version": update["version"],
                "canDownload": update["can_download"],
                "url": url_for("apk.download", _external=True),
            }
        response = _json(payload)
        response.headers["Cache-Control"] = "no-store"
        return response

    @bp.route("/auth/login", methods=["POST"])
    def spa_auth_login():
        body = request.get_json(silent=True) or {}
        typed = str(body.get("phone") or "").strip()
        pin = str(body.get("pin") or "").strip()

        if web_login.failure_counts()[0] >= web_login.FAIL_LIMIT:
            return _json({"ok": False, "error": web_login.TOO_MANY}, 429)

        if users.pin_is_set():
            attempt = web_login.reserve_attempt()
            if attempt is None:
                return _json({"ok": False, "error": web_login.TOO_MANY}, 429)
            web_login._pause_before_check()
            if not users.check_pin(pin):
                return _json({"ok": False, "error": web_login.BAD_PIN}, 401)
            web_login.release_attempt(attempt)

        phone, err = users.resolve_login(typed)
        if not phone:
            web_login.note_failure()
            return _json({"ok": False, "error": err or "Введите номер телефона"}, 400)

        users.open_workspace(phone)
        auth.sign_in(phone)
        token = issue_token(phone)
        snapshot = serialize_workspace(phone)
        try:
            from app.catalog import link

            link.link_soon(phone)
        except Exception:  # noqa: BLE001
            pass
        return _json({"ok": True, "token": token, "auth": _auth_payload(phone), "snapshot": snapshot})

    @bp.route("/auth/demo", methods=["POST"])
    def spa_auth_demo():
        users.open_workspace(users.DEMO)
        web_login._fill_demo()
        auth.sign_in(users.DEMO)
        token = issue_token(users.DEMO)
        snapshot = serialize_workspace(users.DEMO)
        return _json({"ok": True, "token": token, "auth": _auth_payload(users.DEMO), "snapshot": snapshot})

    @bp.route("/auth/logout", methods=["POST"])
    def spa_auth_logout():
        auth.sign_out()
        return _json({"ok": True})

    @bp.route("/sync", methods=["GET", "POST"])
    def spa_sync():
        phone = current_spa_phone()
        if not phone:
            return _json({"ok": False, "error": "Требуется вход"}, 401)
        users.open_workspace(phone)

        if request.method == "GET":
            return _json({"ok": True, "snapshot": serialize_workspace(phone)})

        if phone == users.DEMO:
            return _json({"ok": False, "error": auth.DEMO_READ_ONLY}, 403)

        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return _json({"ok": False, "error": "Ожидается JSON-объект"}, 400)

        # Older APKs don't send an owner. New clients cannot replay a queued
        # write with the next profile's token after switching accounts.
        if "workspacePhone" in body and body["workspacePhone"] != phone:
            return _json({"ok": False, "error": "Профиль изменился. Войдите в нужный профиль."}, 409)

        prev_bid, prev_stamp = _active_basket_id_and_stamp()
        try:
            ids_changed = _apply_sync(body)
        except UnknownAlternative:
            return _json({"ok": False, "error": "Не удалось сохранить замену. Выберите другой товар или уберите замену."}, 422)
        except UnknownBasketProduct:
            return _json({"ok": False, "error": "Товар не найден. Удалите его из списка и выберите заново."}, 422)
        next_bid, next_stamp = _active_basket_id_and_stamp()
        server_started: list[str] = []
        if next_bid is not None and next_stamp and (
            next_bid != prev_bid or next_stamp != prev_stamp
        ):
            server_started = _auto_start_server_carts(phone, next_bid, next_stamp)
        return _json({
            "ok": True,
            "syncedAt": _now_iso(),
            "basketStamp": next_stamp,
            "serverStarted": server_started,
            # New catalog entries have negative IDs only on the search screen.
            # The phone plan and the split cart link both require actual IDs.
            **({"snapshot": serialize_workspace(phone)} if ids_changed else {}),
        })

    @bp.route("/cart-link", methods=["POST"])
    def spa_cart_link():
        """Ссылка только на выбранную часть текущей корзины, без цен от клиента."""
        import math
        from urllib.parse import urlsplit

        from app import cartstatus, chains, purchase, service
        from app.connectors import lenta, vkusvill
        from app.models import BasketLine

        phone = current_spa_phone()
        if not phone:
            return _json({"ok": False, "error": "Требуется вход"}, 401)
        if phone == users.DEMO:
            return _json({"ok": False, "error": "В демо ссылку на магазин создать нельзя."}, 403)
        users.open_workspace(phone)

        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return _json({"ok": False, "error": "Ожидается JSON-объект."}, 400)
        code, basket, stamp, ids = (body.get("store"), body.get("basket"),
                                    body.get("stamp"), body.get("productIds"))
        limits = {"lenta": lenta.CART_LIMIT, "vkusvill": vkusvill.CART_LIMIT}
        if not isinstance(code, str) or code not in limits:
            return _json({"ok": False, "error": "Ссылка доступна только для Ленты и ВкусВилла."}, 400)
        if type(basket) is not int or basket <= 0 or not isinstance(stamp, str) or not re.fullmatch(r"[0-9a-f]{12}", stamp):
            return _json({"ok": False, "error": "Укажите корзину и её актуальный отпечаток."}, 400)
        if not isinstance(ids, list) or not ids or any(type(pid) is not int or pid <= 0 for pid in ids):
            return _json({"ok": False, "error": "Выберите товары из текущей корзины."}, 400)
        if len(ids) != len(set(ids)):
            return _json({"ok": False, "error": "Один товар указан несколько раз."}, 400)
        expected = body.get("expectedProductIds")
        if "expectedProductIds" in body and (
                not isinstance(expected, list) or len(expected) != len(ids)
                or any(type(pid) is not int or pid <= 0 for pid in expected)):
            return _json({"ok": False, "error": "Укажите ожидаемые товары в том же порядке."}, 400)
        expected_skus = body.get("expectedSkus")
        if "expectedSkus" in body and (
                not isinstance(expected_skus, list) or len(expected_skus) != len(ids)
                or any(sku is not None and (not isinstance(sku, str)
                       or not re.fullmatch(r"[0-9]{1,32}", sku) or int(sku) <= 0)
                       for sku in expected_skus)):
            return _json({"ok": False, "error": "Укажите ожидаемые артикулы в том же порядке."}, 400)
        if len(ids) > limits[code]:
            return _json({"ok": False, "error": f"В одну ссылку этой сети помещается не больше {limits[code]} позиций."}, 400)

        active_id, active_stamp = _active_basket_id_and_stamp()
        if active_id != basket or active_stamp != stamp:
            return _json({"ok": False, "error": "Корзина или адрес изменились. Обновите выбор и попробуйте снова."}, 409)
        store = repo.get_store(code)
        if not store:
            return _json({"ok": False, "error": "Магазин не найден."}, 422)
        items = {int(item["product_id"]): item for item in repo.basket_items(basket)}
        if any(pid not in items for pid in ids):
            return _json({"ok": False, "error": "Выбранного товара нет в текущей корзине."}, 400)

        def wrong_store(item):
            preferred = item.get("preferred_store")
            return bool((expected is not None or expected_skus is not None) and preferred
                        and chains.is_active(preferred) and preferred != code)

        if any(wrong_store(items[pid]) for pid in ids):
            return _json({"ok": False, "error": "Товар закреплён за другой сетью. Обновите выбор."}, 409)

        point_key = location.point_key()
        actual_ids = [cartstatus.fallback_in(items[pid], store, point_key=point_key) or pid for pid in ids]
        if expected is not None and actual_ids != expected:
            return _json({"ok": False, "error": "Выбранные товары изменились. Обновите корзину."}, 409)

        def signature_of(item, actual_id, product, mapping):
            return (item["name"], item.get("title"), item.get("unit"), item.get("weight_g"),
                    float(item["qty"]), item.get("fallback_product_id"), actual_id,
                    product.name, product.unit, product.weight_g,
                    mapping.get("id"), str(mapping.get("sku") or ""), mapping.get("raw_name"),
                    mapping.get("unit"), mapping.get("weight_g"))

        lines = []
        signatures = {}
        mappings = {}
        skus = {}
        amounts = {}
        for index, (pid, actual_id) in enumerate(zip(ids, actual_ids)):
            item = items[pid]
            product = repo.get_product(actual_id)
            mapping = repo.confirmed_mapping(actual_id, store.id)
            sku = str((mapping or {}).get("sku") or "")
            if expected_skus is not None and expected_skus[index] is not None and sku != expected_skus[index]:
                return _json({"ok": False, "error": "Артикул товара изменился. Обновите выбор."}, 409)
            if not product or not re.fullmatch(r"[0-9]{1,32}", sku) or int(sku) <= 0:
                return _json({"ok": False, "error": "Не для всех выбранных товаров найден подтверждённый артикул магазина."}, 422)
            if int(sku) in skus and skus[int(sku)] != actual_id:
                return _json({"ok": False, "error": "Несколько выбранных товаров связаны с одним артикулом магазина."}, 422)
            skus[int(sku)] = actual_id
            try:
                qty = float(item["qty"])
                pack = float(mapping.get("weight_g") or 0)
            except (TypeError, ValueError, OverflowError):
                return _json({"ok": False, "error": "Не удалось определить количество или фасовку товара."}, 422)
            if not math.isfinite(qty) or qty <= 0 or not math.isfinite(pack):
                return _json({"ok": False, "error": "Не удалось определить количество или фасовку товара."}, 422)
            unit = str(product.unit or "pcs")
            shop_unit = str(mapping.get("unit") or "").lower() or None
            if unit not in ("pcs", "kg"):
                return _json({"ok": False, "error": "Не удалось определить единицу товара."}, 422)
            if service.volume_weight_conflict(unit, shop_unit, product.weight_g, pack,
                                              product.name, mapping.get("raw_name")):
                return _json({"ok": False, "error": "Объём нельзя перевести в вес без массы. Проверьте товар вручную."}, 422)
            send_unit, send_qty = unit, qty
            # В Ленте известный вес развесной карточки — вес одной порции.
            # Штучную строку передаём числом порций, как в line_price.
            if unit == "pcs" and shop_unit == "kg" and not (code == "lenta" and pack > 0):
                try:
                    reference_grams = float(product.weight_g or 0)
                except (TypeError, ValueError, OverflowError):
                    reference_grams = 0
                if not math.isfinite(reference_grams) or reference_grams <= 0:
                    return _json({"ok": False, "error": "Неизвестен вес штуки для товара, который сеть продаёт на вес."}, 422)
                send_unit, send_qty = "kg", qty * reference_grams / 1000
                if not math.isfinite(send_qty):
                    return _json({"ok": False, "error": "Не удалось определить количество товара."}, 422)
            if send_unit == "kg" and shop_unit != "kg" and pack <= 0:
                return _json({"ok": False, "error": "Для весового товара неизвестна фасовка магазина."}, 422)
            if send_unit == "kg" and shop_unit == "kg":
                amount = send_qty
            else:
                amount, _ = purchase.pieces(send_qty, shop_unit, pack or None, send_unit, limit=None)
            if code == "vkusvill" and (amount < vkusvill.MIN_QTY or amount > vkusvill.MAX_QTY
                                         or abs(amount - round(amount, 2)) > 1e-9):
                return _json({"ok": False, "error": "Количество товара не помещается в одну ссылку ВкусВилла."}, 422)
            amounts[int(sku)] = amounts.get(int(sku), 0) + amount
            if code == "vkusvill" and amounts[int(sku)] > vkusvill.MAX_QTY:
                return _json({"ok": False, "error": "Количество товара не помещается в одну ссылку ВкусВилла."}, 422)
            lines.append(BasketLine(product_id=actual_id, name=product.name, unit=send_unit,
                                    qty=send_qty, title=str(item.get("title") or "") if actual_id == pid else product.name))
            signatures[pid] = signature_of(item, actual_id, product, mapping)
            mappings[actual_id] = dict(mapping)

        try:
            link = service.cart_link(code, lines, strict=True, mappings=mappings)
        except Exception:  # noqa: BLE001 — ошибка сети не должна отдавать неполную ссылку
            log.warning("Не удалось создать ссылку корзины %s", code, exc_info=True)
            link = None

        active_id, active_stamp = _active_basket_id_and_stamp()
        latest_items = {int(item["product_id"]): item for item in repo.basket_items(basket)}
        if active_id != basket or active_stamp != stamp:
            return _json({"ok": False, "error": "Корзина или адрес изменились. Обновите выбор и попробуйте снова."}, 409)
        for index, pid in enumerate(ids):
            signature = signatures[pid]
            item = latest_items.get(pid)
            actual_id = (cartstatus.fallback_in(item, store, point_key=point_key) or pid) if item else None
            product = repo.get_product(actual_id) if actual_id else None
            mapping = repo.confirmed_mapping(actual_id, store.id) if actual_id else None
            try:
                unchanged = bool(item and product and mapping and
                                 (expected is None or expected[index] == actual_id) and
                                 not wrong_store(item) and
                                 (expected_skus is None or expected_skus[index] is None
                                  or expected_skus[index] == str(mapping.get("sku") or "")) and
                                 signature == signature_of(item, actual_id, product, mapping))
            except (TypeError, ValueError, OverflowError):
                unchanged = False
            if not unchanged:
                return _json({"ok": False, "error": "Данные товаров изменились. Обновите выбор и попробуйте снова."}, 409)

        try:
            parsed = urlsplit(link if isinstance(link, str) else "")
            host = (parsed.hostname or "").lower()
            domain = {"lenta": "lenta.com", "vkusvill": "vkusvill.ru"}[code]
            valid_url = (isinstance(link, str) and not re.search(r"[\x00-\x20\x7f]", link)
                         and parsed.scheme == "https" and not parsed.username and not parsed.password
                         and parsed.port in (None, 443) and (host == domain or host.endswith("." + domain)))
        except ValueError:
            valid_url = False
        if not valid_url:
            return _json({"ok": False, "error": "Не удалось получить ссылку на все выбранные товары. Попробуйте позже."}, 424)
        return _json({"ok": True, "url": link, "stamp": stamp})

    @bp.route("/runs", methods=["GET"])
    def spa_runs():
        phone = current_spa_phone()
        if not phone:
            return _json({"ok": False, "error": "Требуется вход"}, 401)
        users.open_workspace(phone)
        stores = repo.list_stores()
        addr = location.address()
        apply_bonuses_raw = repo.get_setting(SETTING_APPLY_BONUSES)
        active_bid, active_stamp = _active_basket_id_and_stamp()
        current_pv = _prices_version()
        client_pv_raw = request.args.get("pv")
        client_pv: int | None = None
        if client_pv_raw is not None and str(client_pv_raw).strip() != "":
            try:
                client_pv = int(client_pv_raw)
            except (TypeError, ValueError):
                client_pv = None

        raw_bid = request.args.get("basket")
        target_bid = active_bid
        if raw_bid is not None and str(raw_bid).strip() != "":
            try:
                target_bid = int(raw_bid)
            except (TypeError, ValueError):
                target_bid = active_bid
        items = repo.basket_items(target_bid) if target_bid is not None else []
        fallback_items = [item for item in items if item.get("fallback_product_id")]
        prices_payload: dict | None
        if client_pv is not None and client_pv == current_pv and not fallback_items:
            prices_payload = None
        elif target_bid is not None:
            # Даже при прежней версии цен мог измениться выбор запасного или
            # адрес. Обновляем обе стороны только строк с запасным товаром.
            priced_items = fallback_items if client_pv == current_pv else items
            pids = repo.priced_pids(priced_items)
            prices_payload = _bulk_latest_prices(list(pids), calculation_only=phone != users.DEMO)
            for pid in pids:
                prices_payload.setdefault(str(pid), {})
        else:
            prices_payload = _bulk_latest_prices(calculation_only=phone != users.DEMO)

        if phone != users.DEMO:
            _filter_fallback_original_prices(items, stores, prices_payload)

        return _json(
            {
                "ok": True,
                "storeQuotes": _serialize_quotes(stores, addr),
                "connections": _serialize_connections(stores),
                "prices": prices_payload,
                "pricesVersion": current_pv,
                "fallbacks": _serialize_fallbacks(target_bid, items, stores, prices_payload),
                "storePerks": _active_perks(),
                "applyBonuses": False if apply_bonuses_raw == "0" else True,
                "basketStamp": active_stamp or None,
                "syncedAt": _now_iso(),
            }
        )

    @bp.route("/search", methods=["GET"])
    def spa_search():
        phone = current_spa_phone()
        if not phone:
            return _json({"ok": False, "error": "Требуется вход"}, 401)
        users.open_workspace(phone)
        q = (request.args.get("q") or "").strip()
        store_arg = request.args.get("store") or None
        scope_arg = (request.args.get("scope") or "").strip().lower()
        connected_chains: set[str] | None = None
        if not store_arg and scope_arg != "all":
            active = {c.store_code for c in store_accounts.connections() if c.connected}
            if active:
                connected_chains = active
        return _json({"ok": True, "results": _search_products(q, limit=30, chain=store_arg, chains=connected_chains)})

    @bp.get("/catalog/images/<digest>.webp")
    def spa_thumbnail(digest: str):
        from app.catalog.photos import path_for
        if not re.fullmatch("[0-9a-f]{64}", digest):
            abort(404)
        path = path_for(digest)
        if not path.is_file():
            abort(404)
        response = send_file(path, mimetype="image/webp", max_age=31536000, etag=digest)
        response.cache_control.immutable = True
        return response

    @bp.get("/catalog/photo/<chain>/<sku>")
    def spa_catalog_photo(chain: str, sku: str):
        if not current_spa_phone():
            return _json({"ok": False, "error": "Требуется вход"}, 401)
        from app.catalog import store
        rows = store.rows_by_skus([(chain, sku)]) if active_store(chain) else []
        return _json({"ok": True, "photo": _thumbnail_url(rows[0].get("photo_digest")) if rows else None})

    @bp.route("/replacements", methods=["GET", "POST"])
    def spa_replacements():
        from app.web import replacements

        phone = current_spa_phone()
        if not phone:
            return _json({"ok": False, "error": "Требуется вход"}, 401)
        users.open_workspace(phone)
        args = request.args
        codes = list(dict.fromkeys(args.getlist("store")))
        unit, original = args.get("unit"), args.get("exclude", type=int)
        active_codes = {s.code for s in repo.list_stores()}
        if (not 1 <= len(codes) <= 2 or any(code not in active_codes for code in codes)
                or unit not in ("pcs", "kg") or not original):
            return _json({"ok": False, "error": "Выберите вариант корзины заново"}, 400)
        q = (args.get("q") or "").strip()[:200]
        choosing = request.method == "POST"
        sku, pid = args.get("sku"), args.get("product", type=int)
        if choosing and (len(codes) != 1 or not sku or not pid):
            return _json({"ok": False, "error": "Выберите товар из списка"}, 400)
        if not choosing and len(q) < 2:
            return _json({"ok": True, "results": []})
        observed_stores = set()
        rows = replacements.search(q, codes, unit, original, *_bought_ids(),
                                   sku=sku if choosing else None, selected=pid if choosing else None, observed_stores=observed_stores)
        for row in rows:
            row["product"]["photo"] = _thumbnail_url(row["product"]["photo"])
            for snap in row.get("prices", {}).values():
                snap["expires_at_ms"] = freshness.expires_at_ms(snap.get("fetched_at"))
        if choosing:
            row = rows[0] if rows else None
            if row and replacements.materialize(row, codes[0]):
                return _json({"ok": True, "item": row})
            return _json({"ok": False, "error": "Магазин больше не подтверждает эту замену"}, 409)
        photos = _product_photos([r["product"]["id"] for r in rows if r["product"]["id"] > 0])
        for row in rows:
            product = row["product"]
            product["photo"] = product.get("photo") or photos.get(product["id"])
        return _json({"ok": True, "results": rows, "observedStores": sorted(observed_stores)})

    @bp.route("/address/suggest", methods=["GET"])
    def spa_address_suggest():
        q = (request.args.get("q") or "").strip()
        try:
            return _json({"ok": True, "items": address_search.suggest(q, limit=6)})
        except address_search.SearchUnavailable:
            return _json({"ok": False, "error": "Поиск адресов временно недоступен"}, 503)

    @bp.route("/address/reverse", methods=["GET"])
    def spa_address_reverse():
        try:
            lat = float((request.args.get("lat") or "").replace(",", "."))
            lon = float((request.args.get("lon") or "").replace(",", "."))
        except (TypeError, ValueError):
            return _json({"ok": True, "address": ""})
        try:
            addr = geo.reverse(lat, lon) or ""
        except Exception:  # noqa: BLE001
            addr = ""
        return _json({"ok": True, "address": addr})

    @bp.route("/map/tile/<int:z>/<int:x>/<int:y>.png", methods=["GET"])
    def spa_map_tile(z: int, x: int, y: int):
        return _serve_tile(z, x, y)

    @bp.route("/receipts/paste", methods=["POST"])
    def spa_receipts_paste():
        phone = current_spa_phone()
        if not phone:
            return _json({"ok": False, "error": "Требуется вход"}, 401)
        if phone == users.DEMO:
            return _json({"ok": False, "error": auth.DEMO_READ_ONLY}, 403)
        users.open_workspace(phone)
        body = request.get_json(silent=True) or {}
        store_code = str(body.get("store_code") or "").strip().lower()
        text = str(body.get("text") or "").strip()
        lines = _parse_receipt_lines(text)
        if not lines:
            return _json(
                {
                    "ok": False,
                    "error": "Не удалось распознать строки чека. Формат: «Название; кол-во; цена».",
                },
                400,
            )

        store = repo.get_store(store_code)
        if not store or not chains.accepts(store_code=store_code):
            return _json({"ok": False, "error": "Выберите сеть из списка"}, 400)

        from app.importers.bundle import store_receipts
        from app.importers.ofd_pdf import Receipt, ReceiptRow

        today = datetime.now().strftime("%Y-%m-%d")
        digest = hashlib.sha256(f"{store.code}:{today}:{text}".encode("utf-8")).hexdigest()[:16]
        rows = [ReceiptRow(name, qty, price, round(qty * price, 2)) for name, qty, price in lines]
        receipt = Receipt(today, store.name, rows, round(sum(row.total for row in rows), 2))
        result = store_receipts([{"key": f"paste-{digest}", "receipt": receipt}],
                                store_code=store.code, source="paste")
        return _json(
            {
                "ok": True,
                "imported": result["rows"],
                "total": result["total"],
                "snapshot": serialize_workspace(phone),
            }
        )

    @bp.post("/fns/device-progress")
    def spa_fns_device_progress():
        phone = current_spa_phone()
        if not phone or phone == users.DEMO:
            return _json({"ok": False}, 403 if phone else 401)
        body = request.get_json(silent=True)
        phases = ("running", "resuming", "waiting", "partial", "retry", "denied", "account", "upload", "cabinet", "done")
        if not isinstance(body, dict) or body.get("phase") not in phases or not all(
            type(body.get(k)) is int and 0 <= body[k] <= 2**31 - 1 for k in ("position", "total")
        ):
            return _json({"ok": False}, 400)
        users.open_workspace(phone)
        state = {k: body[k] for k in ("phase", "position", "total")}
        state["receivedAt"] = datetime.now().isoformat(timespec="seconds")
        repo.set_setting("fns.device_progress", json.dumps(state))
        return _json({"ok": True})

    @bp.get("/fns/status")
    def spa_fns_status():
        phone = current_spa_phone()
        if not phone:
            return _json({"ok": False, "error": "Требуется вход"}, 401)
        users.open_workspace(phone)
        from app.fns import sync as cabinet
        from app.fns import background
        running = background.running(phone)
        state = cabinet.status()
        error = repo.get_setting("fns.sync_error") or ""
        last = state.get("last_result") or {}
        return _json({"ok": True, "running": running, "message": error or (cabinet.headline(last) if last else ""),
                      "failed": bool(error), "needsConnection": bool(repo.get_setting(background.PAUSED)),
                      "lastSync": state.get("last_sync_at"),
                      "device": json.loads(repo.get_setting("fns.device_progress") or "null")})

    @bp.get("/receipts/other")
    def spa_other_receipts():
        phone = current_spa_phone()
        if not phone:
            return _json({"ok": False, "error": "Требуется вход"}, 401)
        users.open_workspace(phone)
        if key := request.args.get("key"):
            return _json({"ok": True, "lines": repo.other_receipt_lines(key)})
        offset = max(0, request.args.get("offset", default=0, type=int))
        page = repo.other_store_receipts(limit=25, offset=offset)
        return _json({"ok": True, "receipts": [
            {k: r[k] for k in ("key", "date", "store", "total")} for r in page]})

    @bp.post("/receipts/other/repeat")
    def spa_repeat_other_receipt():
        phone = current_spa_phone()
        if not phone:
            return _json({"ok": False, "error": "Требуется вход"}, 401)
        if phone == users.DEMO:
            return _json({"ok": False, "error": auth.DEMO_READ_ONLY}, 403)
        users.open_workspace(phone)
        body = request.get_json(silent=True) or {}
        key = str(body.get("key") or "").strip()
        if not key:
            return _json({"ok": False, "error": "Не указан чек"}, 400)
        lines = repo.other_receipt_lines(key)
        if not lines:
            return _json({"ok": False, "error": "Состав чека не найден"}, 404)
        meta_rows = db.query("SELECT store, date FROM receipts WHERE key=?", (key,))
        meta = meta_rows[0] if meta_rows else None
        store_name = str((meta["store"] if meta else None) or "Чек").strip()
        day = str((meta["date"] if meta else None) or "")[:10]

        grouped: dict[str, tuple[str, float]] = {}
        for ln in lines:
            raw_name = str(ln.get("name") or "").strip()
            if (
                not raw_name
                or re.match(r"^пакет(?:\s|$|-)", raw_name.casefold())
                or nonfood.is_service_name(raw_name)
                or not nonfood.is_receipt_product(raw_name)
            ):
                continue
            try:
                qty = float(ln.get("quantity") or 1)
            except (TypeError, ValueError):
                qty = 1.0
            if qty <= 0:
                qty = 1.0
            norm_k = raw_name.casefold()
            if norm_k in grouped:
                grouped[norm_k] = (grouped[norm_k][0], grouped[norm_k][1] + qty)
            else:
                grouped[norm_k] = (raw_name, qty)
        if not grouped:
            return _json({"ok": False, "error": "В этом чеке нет продуктовых позиций для повтора"}, 400)

        stores = repo.list_stores()
        store_by_code = {s.code: int(s.id) for s in stores if s.id is not None}
        from app.catalog import store as catalog_store

        basket_items: dict[int, float] = {}
        cat_conn = None
        try:
            cat_conn = catalog_store.connect()
        except Exception:  # noqa: BLE001
            cat_conn = None
        try:
            for raw_name, qty in grouped.values():
                pid: int | None = None
                existing = repo.find_product_by_name(raw_name)
                if existing and existing.id is not None:
                    if not existing.active:
                        existing.active = True
                        repo.upsert_product(existing)
                    pid = int(existing.id)
                elif cat_conn is not None:
                    try:
                        hits = catalog_store.search_items(raw_name, limit=1, conn=cat_conn, by_name=True)
                    except Exception:  # noqa: BLE001
                        hits = []
                    if hits and hits[0].get("id"):
                        pid = _materialize_catalog_product(
                            int(hits[0]["id"]),
                            {"name": hits[0].get("name") or raw_name},
                            store_by_code,
                        )
                if pid is None:
                    is_weight = (qty % 1 != 0) or bool(re.search(r"\bвес\b|\bкг\b", raw_name.casefold()))
                    pid = repo.upsert_product(
                        Product(
                            id=None,
                            name=raw_name,
                            unit="kg" if is_weight else "pcs",
                            active=True,
                        )
                    )
                basket_items[pid] = basket_items.get(pid, 0.0) + qty
        finally:
            if cat_conn is not None:
                cat_conn.close()

        day_label = ".".join(reversed(day.split("-"))) if "-" in day else day
        basket_name = f"{store_name} · {day_label}" if day_label else store_name
        bid = repo.create_basket(basket_name, source="history")
        for pid, qty in basket_items.items():
            repo.set_basket_item(bid, pid, qty)
        repo.set_setting("last_basket_id", str(bid))
        return _json({
            "ok": True,
            "basketId": int(bid),
            "count": len(basket_items),
            "snapshot": serialize_workspace(phone),
        })

    @bp.post("/receipts/needed")
    def spa_receipts_needed():
        phone = current_spa_phone()
        if not phone or phone == users.DEMO:
            return _json({"ok": False, "error": "Войдите в свой профиль"}, 403 if phone else 401)
        users.open_workspace(phone)
        body = request.get_json(silent=True) or {}
        keys = body.get("keys") if isinstance(body, dict) else None
        if not isinstance(keys, list) or len(keys) > 50 or not all(isinstance(k, str) and 0 < len(k) <= 256 for k in keys):
            return _json({"ok": False, "error": "Неверный список чеков"}, 400)
        known = repo.imported_receipt_keys() | repo.other_receipts_with_contents()
        return _json({"ok": True, "needed": [key for key in dict.fromkeys(keys) if key not in known]})

    @bp.post("/receipts/file")
    def spa_receipts_file():
        phone = current_spa_phone()
        if not phone:
            return _json({"ok": False, "error": "Требуется вход"}, 401)
        if phone == users.DEMO:
            return _json({"ok": False, "error": auth.DEMO_READ_ONLY}, 403)
        users.open_workspace(phone)
        body = request.get_json(silent=True) or {}
        encoded = body.get("content") if isinstance(body, dict) else None
        if not isinstance(encoded, str) or not encoded or len(encoded) > 24 * 1024 * 1024:
            return _json({"ok": False, "error": "Выберите файл чека до 18 МБ"}, 400)
        try:
            data = base64.b64decode(encoded, validate=True)
            from app.importers.bundle import import_bundle
            if data.startswith(b"%PDF-"):
                from app.importers.ofd_pdf import import_receipt
                with tempfile.TemporaryDirectory() as directory:
                    path = os.path.join(directory, "receipt.pdf")
                    with open(path, "wb") as output:
                        output.write(data)
                    result = import_receipt(path)
            else:
                result = import_bundle(data.decode("utf-8-sig"))
        except (ValueError, TypeError, KeyError, AttributeError, OSError, RuntimeError, binascii.Error):
            return _json({"ok": False, "error": "Не удалось прочитать чек. Выберите фискальный JSON или PDF с позициями."}, 400)
        counts = {k: int(result[k]) for k in ("receipts", "rows", "skipped")}
        counts.update(other=len(result.get("other") or []), failed=len(result.get("failed") or []))
        if not (counts["receipts"] or counts["skipped"] or counts["other"]):
            return _json({"ok": False, "error": "В файле не найдены чеки с позициями"}, 400)
        return _json({"ok": True, **counts, "storedCount": repo.saved_receipt_count()})

    @bp.route("/fns/sync", methods=["POST"])
    def spa_fns_sync():
        phone = current_spa_phone()
        if not phone:
            return _json({"ok": False, "error": "Требуется вход"}, 401)
        if phone == users.DEMO:
            return _json({"ok": False, "error": auth.DEMO_READ_ONLY}, 403)
        users.open_workspace(phone)
        body = request.get_json(silent=True) or {}
        fns_phone = str(body.get("phone") or "").strip() or phone
        keys = str(body.get("keys") or "").strip()
        try:
            from app.fns import background
            from app.fns import sync as cabinet
            from app.fns.client import CabinetError

            if keys:
                unpacked = keys if keys.startswith("{") else cabinet.unpack_keys(keys)
                background.connect(phone, unpacked, fns_phone)
            elif not cabinet.is_connected():
                return _json(
                    {
                        "ok": False,
                        "error": "Автоимпорт не подключён. Откройте «Мои чеки» в настройках.",
                    },
                    400,
                )
            # Запускаем обновление чеков в фоне (один поток на номер)
            if repo.get_setting(background.PAUSED):
                return _json({"ok": False, "error": "Подтвердите подключение автоимпорта."}, 409)
            background.start(phone)
        except CabinetError as exc:
            return _json({"ok": False, "error": str(exc)}, 400)
        except ValueError as exc:
            return _json({"ok": False, "error": f"Некорректный ключ ФНС: {exc}"}, 400)
        except Exception:
            log.warning("Не удалось подключить автоимпорт чеков")
            return _json({"ok": False, "error": "Не удалось подключить автоимпорт. Попробуйте позже."}, 400)

        return _json({"ok": True, "snapshot": serialize_workspace(phone)})

    @bp.route("/fns/disconnect", methods=["POST"])
    def spa_fns_disconnect():
        phone = current_spa_phone()
        if not phone:
            return _json({"ok": False, "error": "Требуется вход"}, 401)
        if phone == users.DEMO:
            return _json({"ok": False, "error": auth.DEMO_READ_ONLY}, 403)
        users.open_workspace(phone)
        from app.fns import background
        background.disconnect(phone)
        return _json({"ok": True, "snapshot": serialize_workspace(phone)})
