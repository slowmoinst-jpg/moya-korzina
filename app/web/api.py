"""API-дверь внутри веб-приложения: те же маршруты на основном порту.

Позволяет расширению и внутренним службам стучаться прямо в порт веб-приложения
(например, 8501) без необходимости держать отдельный сервер на 8765.
Поддерживает два вида входа:
1. Замок по секрету (workplace + secret в теле JSON) — для расширения.
2. Сессия веб-интерфейса (если запрос идёт из браузера человека) — без ввода секрета.
"""
from __future__ import annotations

import logging
from flask import Blueprint, jsonify, make_response, request

from app import api, collector, store_accounts, users
from app.web import auth

log = logging.getLogger(__name__)

bp = Blueprint("api", __name__, url_prefix="/api")


def _cors_response(resp):
    # Cross-origin clients use their explicit Bearer token or workplace key.
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, Accept"
    resp.headers["Access-Control-Max-Age"] = "600"
    return resp


@bp.before_request
def api_options():
    if request.method == "OPTIONS":
        return _cors_response(make_response("", 204))
    return None


def _workplace(body: dict) -> str:
    """Определить рабочее место: замок (workplace + secret), сессия Flask или Bearer-токен SPA."""
    if body.get("workplace") and body.get("secret"):
        return api._unlock(body)

    from app.web import spa_api

    phone = spa_api.current_spa_phone(restore_session=False)
    if phone:
        users.activate(phone)
        return phone

    return api._unlock(body)


def _authenticate(body: dict) -> str:
    """Рабочее место запроса — но не демо: оно общее, и дверь его не пускает (403).

    Демо одно на всех, кто нажал «Посмотреть демо», и только для чтения (app/web/auth.py).
    Через эту дверь приложение берёт корзину рабочего места и кладёт её в настоящие корзины
    сетей, а вошедший в демо приложением положил бы туда демо-корзину. Сессию демо отказывает
    эта проверка (403), замок с секретом — ещё раньше app.api._unlock (401).
    """
    phone = _workplace(body)
    if phone == users.DEMO:
        users.deactivate()
        raise api.Refused(403, auth.DEMO_READ_ONLY, "рабочее место demo открыто только для чтения")
    return phone


@bp.route("/health", methods=["GET"])
def health():
    return _cors_response(jsonify({"ok": True, "service": "korzina-api"}))


@bp.route("/prices", methods=["POST"])
def prices():
    if not request.is_json:
        return _cors_response(make_response(
            jsonify({"ok": False, "error": "Тело запроса должно быть JSON"}), 415))

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _cors_response(make_response(
            jsonify({"ok": False, "error": "Тело запроса должно быть объектом JSON"}), 400))

    try:
        _authenticate(body)
        res = api.take_prices(body)
        return _cors_response(jsonify(res))
    except api.Refused as err:
        log.warning("отказ API /api/prices: %s (%s)", err.reason, request.remote_addr)
        return _cors_response(make_response(
            jsonify({"ok": False, "error": err.message}), err.status))
    except Exception as exc:
        log.exception("ошибка при обработке /api/prices")
        return _cors_response(make_response(
            jsonify({"ok": False, "error": str(exc)}), 500))


@bp.route("/cartplan", methods=["POST"])
def cartplan():
    if not request.is_json:
        return _cors_response(make_response(
            jsonify({"ok": False, "error": "Тело запроса должно быть JSON"}), 415))

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _cors_response(make_response(
            jsonify({"ok": False, "error": "Тело запроса должно быть объектом JSON"}), 400))

    try:
        _authenticate(body)
        res = api.take_cartplan(body)
        return _cors_response(jsonify(res))
    except api.Refused as err:
        log.warning("отказ API /api/cartplan: %s (%s)", err.reason, request.remote_addr)
        return _cors_response(make_response(
            jsonify({"ok": False, "error": err.message}), err.status))
    except Exception as exc:
        log.exception("ошибка при обработке /api/cartplan")
        return _cors_response(make_response(
            jsonify({"ok": False, "error": str(exc)}), 500))


@bp.route("/store_accounts/sync", methods=["POST"])
def store_sync():
    """Быстрая фиксация статуса входа / купонов / баллов без обязательного пакета цен."""
    if not request.is_json:
        return _cors_response(make_response(
            jsonify({"ok": False, "error": "Тело запроса должно быть JSON"}), 415))

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _cors_response(make_response(
            jsonify({"ok": False, "error": "Тело запроса должно быть объектом JSON"}), 400))

    try:
        _authenticate(body)
        res = collector.accept(body)
        return _cors_response(jsonify({"ok": True, **res}))
    except api.Refused as err:
        return _cors_response(make_response(
            jsonify({"ok": False, "error": err.message}), err.status))
    except Exception as exc:
        log.exception("ошибка при обработке /api/store_accounts/sync")
        return _cors_response(make_response(
            jsonify({"ok": False, "error": str(exc)}), 500))


def _accept_handoff(chain: str, text: str) -> dict:
    """Принять вход, снятый на телефоне/закладкой, и сохранить его в хранилище сети."""
    from app.shopbrowser import handoff, store as shopstore

    try:
        state = handoff.parse(chain, text)
    except handoff.Rejected as why:
        return {"ok": False, "error": str(why)}

    entered = handoff.looks_logged_in(chain, state)
    if entered is False:
        return {
            "ok": False,
            "error": (
                "В переданном нет куки входа этой сети — похоже, на телефоне вы "
                "ещё не вошли. Войдите в магазине на телефоне и повторите."
            ),
        }

    shopstore.save(chain, state)
    store_accounts.mark_connected(chain)
    note = "Вход принят с телефона. " + handoff.summary(state)
    if entered is None:
        note += (
            " Проверить, что это именно вход, приложение не смогло: имя куки входа у "
            "этой сети нам достоверно неизвестно."
        )
    return {"ok": True, "saved": True, "note": note, "store": chain}


@bp.route("/handoff", methods=["POST"])
def handoff_login():
    """Вход в магазин, снятый приложением на телефоне: {store, cookies: [{name, value}]}.

    Куки едут телом, а рабочее место — только то, чья сессия/Bearer или чей секрет пришёл.
    """
    import json as _json

    body = request.get_json(silent=True) if request.is_json else None
    if not isinstance(body, dict):
        return _cors_response(make_response(
            jsonify({"ok": False, "error": "Тело запроса должно быть объектом JSON"}), 400))
    chain = str(body.get("store") or "").strip().lower()
    if not chain or not isinstance(body.get("cookies"), list):
        return _cors_response(make_response(
            jsonify({"ok": False, "error": "Нужны магазин (store) и куки входа (cookies)"}), 400))
    try:
        _authenticate(body)
        payload = {k: v for k, v in body.items() if k not in api.AUTH_FIELDS}
        res = _accept_handoff(chain, _json.dumps(payload, ensure_ascii=False))
        return _cors_response(make_response(jsonify(res), 200 if res.get("ok") else 400))
    except api.Refused as err:
        log.warning("отказ API /api/handoff: %s (%s)", err.reason, request.remote_addr)
        return _cors_response(make_response(
            jsonify({"ok": False, "error": err.message}), err.status))
    except Exception:  # noqa: BLE001
        log.exception("ошибка при обработке /api/handoff")
        return _cors_response(make_response(
            jsonify({"ok": False, "error": "Вход не сохранился — попробуйте ещё раз."}), 500))


@bp.route("/cart_record", methods=["POST"])
def cart_record():
    """Запись запросов корзины магазина, снятая приложением на телефоне.

    {store, entries: [{method, host, path, query, headers, body, status, response}]}.
    Принимается только от вошедшего в «Мою корзину» (сессия) или по замку: запись —
    шаг к наполнению его же кабинетов. Что хранится и чего нет — app/cartrecord.py.
    """
    from app import cartrecord

    body = request.get_json(silent=True) if request.is_json else None
    if not isinstance(body, dict):
        return _cors_response(make_response(
            jsonify({"ok": False, "error": "Тело запроса должно быть объектом JSON"}), 400))
    try:
        _authenticate(body)
        payload = {k: v for k, v in body.items() if k not in api.AUTH_FIELDS}
        return _cors_response(jsonify(cartrecord.accept(payload)))
    except api.Refused as err:
        log.warning("отказ API /api/cart_record: %s (%s)", err.reason, request.remote_addr)
        return _cors_response(make_response(
            jsonify({"ok": False, "error": err.message}), err.status))
    except ValueError as err:
        return _cors_response(make_response(jsonify({"ok": False, "error": str(err)}), 400))
    except Exception:  # noqa: BLE001
        log.exception("ошибка при обработке /api/cart_record")
        return _cors_response(make_response(
            jsonify({"ok": False, "error": "Запись не сохранилась — попробуйте ещё раз."}), 500))


@bp.route("/carts/report", methods=["POST"])
def carts_report():
    """Отчёт исполнителя о сборке корзины в одной сети: {store, landed, missing, total, …}.

    Строка сети на экране «Сборка корзин» одна для сервера и телефона (app/cartrun.py),
    и эта дверь кладёт в неё отчёт, пришедший снаружи. Приложение 1.4 отчитывается
    своей дверью /api/device/cartreport (app/phonecart.py), и та сама кладёт итог в
    эту же строку. Принимается только от вошедшего в «Мою корзину» (сессия) или по
    замку — строка лежит в его же базе.
    """
    from app import cartrun

    body = request.get_json(silent=True) if request.is_json else None
    if not isinstance(body, dict):
        return _cors_response(make_response(
            jsonify({"ok": False, "error": "Тело запроса должно быть объектом JSON"}), 400))
    try:
        _authenticate(body)
        payload = {k: v for k, v in body.items() if k not in api.AUTH_FIELDS}
        row = cartrun.accept(payload, by=cartrun.DEVICE)
        return _cors_response(jsonify({"ok": True, "row": row.as_dict()}))
    except api.Refused as err:
        log.warning("отказ API /api/carts/report: %s (%s)", err.reason, request.remote_addr)
        return _cors_response(make_response(
            jsonify({"ok": False, "error": err.message}), err.status))
    except ValueError as err:
        return _cors_response(make_response(jsonify({"ok": False, "error": str(err)}), 400))
    except Exception:  # noqa: BLE001
        log.exception("ошибка при обработке /api/carts/report")
        return _cors_response(make_response(
            jsonify({"ok": False, "error": "Отчёт не сохранился — попробуйте ещё раз."}), 500))


def _device_call(name: str, work):
    """Общая дверь двух запросов телефона: JSON, вход «Моей корзины», понятный отказ."""
    body = request.get_json(silent=True) if request.is_json else None
    if not isinstance(body, dict):
        return _cors_response(make_response(
            jsonify({"ok": False, "error": "Тело запроса должно быть объектом JSON"}), 400))
    try:
        _authenticate(body)
        payload = {k: v for k, v in body.items() if k not in api.AUTH_FIELDS}
        return _cors_response(jsonify(work(payload)))
    except api.Refused as err:
        log.warning("отказ API /api/device/%s: %s (%s)", name, err.reason, request.remote_addr)
        return _cors_response(make_response(
            jsonify({"ok": False, "error": err.message}), err.status))
    except ValueError as err:
        return _cors_response(make_response(jsonify({"ok": False, "error": str(err)}), 400))
    except Exception:  # noqa: BLE001
        log.exception("ошибка при обработке /api/device/%s", name)
        return _cors_response(make_response(
            jsonify({"ok": False, "error": "Сервер не справился — попробуйте ещё раз."}), 500))


@bp.route("/device/cartplan", methods=["POST"])
def device_cartplan():
    """Что телефону положить в корзину сети: {store} → наряд и правила кнопок (app/phonecart.py)."""
    from app import phonecart

    return _device_call("cartplan", phonecart.plan)


@bp.route("/device/cartplans", methods=["POST"])
def device_cartplans():
    """Пакетный наряд сразу для нескольких сетей за один HTTP-запрос (app/phonecart.py)."""
    from app import phonecart

    return _device_call("cartplans", phonecart.plans)


@bp.route("/device/cartreport", methods=["POST"])
def device_cartreport():
    """Отчёт телефона: что легло и какой итог показала корзина сети (app/phonecart.py)."""
    from app import phonecart
    from app.web import device

    # Модель устройства — в журнал времени правок: по ней телефон отличим от эмулятора.
    return _device_call("cartreport",
                        lambda body: phonecart.accept_report(body, device=device.model()))


@bp.route("/device/orders", methods=["POST"])
def device_orders():
    """Заказы из кабинета сети, прочитанные телефоном: в историю и в артикулы (shoporders.py)."""
    from app.importers import shoporders

    return _device_call("orders", shoporders.accept)


@bp.route("/device/cartprogress", methods=["POST"])
def device_cartprogress():
    """Ход сборки телефона в сети: «кладу 3 из 9» — строка «Сборки корзин» живёт его пульсом."""
    from app import phonecart

    return _device_call("cartprogress", phonecart.progress)


@bp.route("/device/trace", methods=["POST"])
def device_trace():
    """Хроника приложения без отчёта (1.55): сборка идёт дольше 30 с, и отчёта к ней может не быть."""
    from app import phonecart
    from app.web import device

    return _device_call("trace", lambda body: phonecart.accept_trace(body, device=device.model()))


@bp.route("/device/cards", methods=["POST"])
def device_cards():
    """Карточки витрины, прочитанные телефоном: {store, cards} → товары в единой базе.

    Единственная дорога каталога для сетей, куда сервер не пробивается (Пятёрочка,
    Самокат — замеры 18–19.10.2026): витрину видит телефон человека.
    """
    from app import phonecart

    return _device_call("cards", phonecart.accept_cards)


def _mark_device_connected(payload: dict) -> dict:
    """Запись факта подключения сети на телефоне без передачи секретов.

    Концепция 2.0 (17.10.2026): токены и куки сессий живут на устройстве
    (KeyStore/Keychain) и не передаются серверу. Сервер узнаёт только о факте
    подключения, аккаунте (телефон/имя), способностях сети и балансе баллов.
    """
    from app import store_accounts

    store = str(payload.get("store") or "").strip().lower()
    if not store:
        return {"ok": False, "why": "не указан код сети"}
    if store not in store_accounts.ABILITIES:
        return {"ok": False, "why": f"неизвестная сеть: {store}"}

    connected = bool(payload.get("connected", True))
    account = str(payload.get("account") or "").strip() or None
    raw_points = payload.get("points")
    points = _number(raw_points) if raw_points is not None else None
    raw_gives = payload.get("gives")
    gives = tuple(str(g) for g in raw_gives) if isinstance(raw_gives, list) else None

    if connected:
        conn = store_accounts.mark_connected(store, account=account, gives=gives, points=points,
                                             device=True)
    else:
        conn = store_accounts.forget(store)

    return {
        "ok": True,
        "store": store,
        "connected": conn.connected,
        "gives": list(conn.gives),
        "points": conn.points,
        "account": conn.account,
    }


@bp.route("/device/connected", methods=["POST"])
def device_connected():
    """Регистрация подключённой сети с телефона: {store, connected?, account?, points?, gives?}.

    Сессионные токены и куки остаются зашифрованными в KeyStore на устройстве.
    """
    return _device_call("connected", _mark_device_connected)


def _device_login_required(payload: dict) -> dict:
    """Зафиксировать подтверждённый телефоном отказ входа без изменения корзины."""
    from app import store_accounts

    store = str(payload.get("store") or "").strip().lower()
    store_accounts.require_device_login(store)
    return {"ok": True, "store": store, "login_required": True}


@bp.route("/device/login-required", methods=["POST"])
def device_login_required():
    return _device_call("login-required", _device_login_required)


def _number(value) -> float | None:
    """Число из тела запроса. None — не прислали, пусто или мусор."""
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None


def _saved_point_for_address(location, address):
    """Сохранённая точка относится только к сохранённому адресу профиля."""
    try:
        saved_address = location.address()
        same_address = address is None or (
            saved_address and " ".join(address.casefold().split()) ==
            " ".join(saved_address.casefold().split())
        )
        return location.point() if same_address else None
    except Exception:  # noqa: BLE001 — нет базы: ищем без точки
        return None


def _find_in_store(payload: dict) -> dict:
    """Поиск товара в сети сервером. Точка человека — из его настроек, если не прислана.

    Телефон ищет в витрине и упирается в стены (Лента и Дикси — 403, Магнит — пустая
    SPA), а сервер ходит рабочими дорогами (app/storefind.py). Поэтому строка наряда
    без подтверждённого артикула сначала спрашивает эту дверь. Пустые поля и сбой
    сети — ответ с `ok: false` и причиной по-русски, а не молчание и не 500.
    """
    from app import location, storefind

    store = str(payload.get("store") or "").strip().lower()
    name = " ".join(str(payload.get("name") or "").split())
    if not store or not name:
        return {"ok": False, "why": "не указана сеть или название"}

    lat = _number(payload.get("lat"))
    lon = _number(payload.get("lon"))
    address = str(payload.get("address") or "").strip() or None
    # Точку человек не выбирает — она живёт в его настройках (app/location.py). Берём
    # её, только когда не прислали ни широту, ни долготу: половинку координат,
    # склеенную с чужой точкой, сети отдавать нельзя.
    if lat is None and lon is None and not any(payload.get(k) not in (None, "") for k in ("lat", "lon")):
        point = _saved_point_for_address(location, address)
        if point:
            lat, lon = float(point[0]), float(point[1])
    if address is None:
        try:
            address = location.address() or None
        except Exception:  # noqa: BLE001 — нет базы: ищем без адреса
            address = None

    try:
        return storefind.find(store, name, pack_g=_number(payload.get("pack_g")),
                              lat=lat, lon=lon, address=address)
    except Exception:  # noqa: BLE001 — сеть/база: причина для телефона, не падение двери
        log.warning("поиск «%s» в сети %s не удался", name[:40], store, exc_info=True)
        return {"ok": False, "why": "сервер не смог найти"}


@bp.route("/device/find", methods=["POST"])
def device_find():
    """Поиск товара в сети сервером: {store, name, pack_g?, product_id?, lat?, lon?, address?}.

    Ответ — как у app/storefind.find: {ok, exact, store, found: [...], why, cached}.
    Телефон кладёт товар только по уверенному `found` с ссылкой на карточку.
    """
    return _device_call("find", _find_in_store)


def _cart_link_for_phone(payload: dict) -> dict:
    """Ссылка на готовую корзину сети, собранная сервером (Z9, договор 21.10.2026).

    ЗАЧЕМ. У Ленты телефон получает 403 на сайте, и строка наряда в корзину не ложится.
    MCP Ленты умеет `storefront_cart_link_create`: сервер собирает корзину сам и отдаёт
    ссылку, где позиции уже лежат с количеством (app/storefind.cart_link). Телефон
    открывает её последним шагом наряда и говорит в отчёте, пустил ли сайт с этого
    подключения. Точку и адрес берём из настроек человека, если их не прислали: телефон
    их не выбирает, они живут в app/location.py.

    `items` — строки наряда: product_id, name, sku, qty, per, unit, pack_g, clicks,
    capped и merged, если они есть. Ответ уходит телефону
    КАК ЕСТЬ: {ok, url, matched, missing, why, note}. Исключение сети/базы — причина
    по-русски, а не пятисотая: телефон должен закрыть наряд, а не зависнуть.
    """
    from app import location, storefind

    store = str(payload.get("store") or "").strip().lower()
    raw_items = payload.get("items")
    items = [item for item in raw_items if isinstance(item, dict)] \
        if isinstance(raw_items, list) else []
    if not store or not items:
        return {"ok": False, "why": "не указана сеть или позиции"}

    lat = _number(payload.get("lat"))
    lon = _number(payload.get("lon"))
    address = str(payload.get("address") or "").strip() or None
    # Половинку координат не склеиваем с сохранённой точкой: сети нужна точка целиком.
    if lat is None and lon is None and not any(payload.get(k) not in (None, "") for k in ("lat", "lon")):
        point = _saved_point_for_address(location, address)
        if point:
            lat, lon = float(point[0]), float(point[1])
    if address is None:
        try:
            address = location.address() or None
        except Exception:  # noqa: BLE001 — нет базы: собираем без адреса
            address = None

    try:
        return storefind.cart_link(store, items, lat=lat, lon=lon, address=address)
    except Exception:  # noqa: BLE001 — сеть/база: причина для телефона, не падение двери
        log.warning("ссылку на корзину %s собрать не удалось", store, exc_info=True)
        return {"ok": False, "why": "сервер не смог собрать ссылку"}


@bp.route("/device/cartlink", methods=["POST"])
def device_cartlink():
    """Ссылка на готовую корзину сети: {store, items: [{product_id, name, sku?, qty?, per?,
    unit?, pack_g?, clicks?, capped?, merged?}],
    lat?, lon?, address?}.

    Ответ — как у app/storefind.cart_link: {ok, url, matched, missing, why, note}.
    Телефон открывает ссылку последним шагом наряда Ленты; остальные сети ссылку не
    просят. `ok: false` — тоже ответ: причина и не вошедшие позиции доходят до отчёта.
    """
    return _device_call("cartlink", _cart_link_for_phone)


def _board_for_device(_payload: dict) -> dict:
    from app import humansteps
    return {"ok": True, "board": humansteps.board()}


@bp.route("/device/board", methods=["POST"])
def device_board():
    """Состояние автосборки по всем подключённым сетям — для экрана «Настройки» на телефоне.

    Ответ — список по каждой сети: подключена ли, дорога, сколько легло в последнем
    прогоне, взят ли итог сети, что мешает. Не ходит в сети и ничего не меняет.

    Форма запроса: {workplace, secret}.
    """
    return _device_call("board", _board_for_device)


# Подключаем маршруты единого React SPA один раз на уровне модуля (повторные create_app в тестах безопасны).
from app.web import spa_api as _spa_api  # noqa: E402

_spa_api.register_routes(bp)


def install(flask_app):
    flask_app.register_blueprint(bp)
