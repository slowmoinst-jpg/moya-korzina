"""Корзины, собранные в приложении, — в кабинеты магазинов, всем разом и без нажатий.

ЗАЧЕМ ЭТО ЕСТЬ. На экране «Результат» у каждой сети своя кнопка: «Передать» кладёт
корзину в кабинет сети браузером нашего сервера, «Собрать корзину» у Ленты и
ВкусВилла получает от сети ссылку. Поручение владельца 22.09.2026 — «запусти
формирование корзин, собранных в приложении, в кабинетах магазинов» — значит
пройти эти кнопки за него: по каждому рабочему месту, по каждой сети того
варианта, который «Результат» показывает первым.

ТОТ ЖЕ ПУТЬ, ЧТО У КНОПКИ, И НИКАКОГО ДРУГОГО. Вариант выбирается тем же правилом,
что на экране (result._chosen), наряд собирает тот же cartplan.build, кладёт тот же
cart.start, отчёт ложится в ту же отметку о ходе, которую человек видит на
«Кабинетах». Своих правил здесь нет: будь они, пачка и кнопка разошлись бы при
первой же правке одной из них, и человек получил бы в корзине не то, что видел.

ЧЕГО ЗДЕСЬ НЕТ. Оформления и оплаты: наряд кончается наполненной корзиной, как и у
кнопки. Расписания: каждый прогон кладёт товары в корзину ЗАНОВО, и пачка,
пущенная по часам, наполняла бы её снова и снова. Поэтому её пускают руками, а
вторую передачу в сеть, куда уже идёт первая, не пускает сам cart.start.

На сервере — отдельным контейнером: выкладка его не снесёт, а входной скрипт образа
поднимет экран для браузера (tools/entrypoint.sh):

    docker run --rm --name korzina-carts -v korzina-data:/app/data korzina:latest \\
        python -m app.cartfill --dry-run      # что будет сделано; в сеть не ходит
    docker run --rm --name korzina-carts -v korzina-data:/app/data korzina:latest \\
        python -m app.cartfill                # сделать
"""
from __future__ import annotations

import argparse
import logging
import sys

log = logging.getLogger("cartfill")


def mask(phone: str) -> str:
    """Номер в отчёте — без середины: отчёт уходит в журнал и в переписку."""
    return phone if len(phone) < 7 else f"{phone[:2]}***{phone[-4:]}"


def _pick_preferred(variants):
    """Выбрать основной вариант: сплит или один магазин с учётом порога выгоды."""
    from app import config

    split = next((v for v in variants if len(getattr(v, "stores", ()) or ()) > 1), None)
    single = next((v for v in variants if len(getattr(v, "stores", ()) or ()) == 1), None)
    if not split or not single:
        return variants[0]
    mode = "split" if variants.index(split) < variants.index(single) else "single"
    threshold = float(config.get("split_threshold_rub", 250) or 250)
    gain = round(single.total - split.total, 2)
    if (
        mode == "split"
        and gain < threshold
        and len(getattr(single, "missing_products", ()) or ()) <= len(getattr(split, "missing_products", ()) or ())
    ):
        mode = "single"
    return split if mode == "split" else single


def preferred_variant(basket_id: int):
    """Вариант, который расчёт ставит первым. Нечего считать — None."""
    from app import service

    variants, _baseline = service.calculate(basket_id, False)
    if not variants:
        return None
    return _pick_preferred(variants)


def fill_store(phone: str, store, *, dry_run: bool = False, again: bool = False,
               basket_id: int | None = None) -> str:
    """Одна сеть варианта: положить в кабинет, получить ссылку или сказать, почему нельзя."""
    from app import cartplan, handover, store_accounts, users
    from app.shopbrowser import cart, driver
    from app.shopbrowser import store as shopstore

    code = store.store_code
    original_lines = list(store.lines or [])
    lines = original_lines
    kind = handover.KIND_BY_STORE.get(code, handover.LIST)
    changed_note = "Состав корзины или выбранный товар изменился — пересчитайте корзину."

    if basket_id is not None:
        from app import cartstatus, cartrun, repo
        from app.catalog.model import placeholder_sku

        shop = repo.get_store(code)
        if not shop:
            return changed_note
        stamp = cartrun.stamp_of(basket_id)

        def snapshot():
            items = {int(item["product_id"]): item for item in repo.basket_items(basket_id)}
            resolved = cartstatus.swap_lines(original_lines, shop, basket_id=basket_id)
            if len(resolved) != len(original_lines):
                return None
            state = []
            for original, actual in zip(original_lines, resolved):
                item = items.get(original.product_id)
                expected = getattr(original, "expected_product_id", None)
                if (not item or abs(float(item["qty"]) - float(original.qty)) > 1e-9
                        or (expected is not None and actual.product_id != expected)):
                    return None
                product = repo.get_product(actual.product_id)
                mapping = repo.confirmed_mapping(actual.product_id, shop.id)
                expected_sku = getattr(original, "expected_sku", None)
                if expected_sku is not None and str((mapping or {}).get("sku") or "") != expected_sku:
                    return None
                if kind != handover.LINK and mapping and placeholder_sku(mapping.get("sku"), code):
                    real = repo.confirmed_mapping(actual.product_id, shop.id, real_only=True)
                    if real and real.get("id") != mapping.get("id"):
                        return None
                state.append((original.product_id, float(item["qty"]), item.get("fallback_product_id"),
                              actual.product_id,
                              (product.name, product.unit, product.weight_g) if product else None,
                              tuple(mapping.get(k) for k in ("id", "sku", "raw_name", "unit", "weight_g"))
                              if mapping else None))
            return resolved, tuple(state)

        initial = snapshot()
        if initial is None:
            return changed_note
        lines, initial_state = initial

        def changed():
            current = snapshot()
            return cartrun.stamp_of(basket_id) != stamp or current is None or current[1] != initial_state
    else:
        # Старые прямые вызовы без номера корзины не могут подтверждать замену из расчёта.
        if any(getattr(line, "expected_product_id", None) is not None
               or getattr(line, "expected_sku", None) is not None for line in original_lines):
            return changed_note

        def changed():
            return False

    if kind == handover.LINK:
        # Лента и ВкусВилл принимают корзину ССЫЛКОЙ: её создаёт сеть, а корзина
        # появляется у того, кто ссылку откроет. Из сервера в кабинет её не
        # положить, поэтому ссылка и есть итог — её надо донести до человека.
        if dry_run:
            return f"сеть отдаст корзину ссылкой ({len(lines)} поз.)"
        if changed():
            return changed_note
        got = handover.for_store(code, lines)
        if got.link:
            if changed():
                return changed_note
            return f"корзина собрана по ссылке — откройте её, войдя в сеть: {got.link}"
        return f"ссылку сеть не выдала. {got.note}"

    plan = cartplan.build(code, lines, force=True, verify_prices=True)
    if changed():
        return changed_note
    if not plan.lines:
        return plan.note or "ни одна позиция этой сети не знакома — класть нечего"
    if basket_id is None:
        # В старых вызовах нет снимка корзины. Проверяем, что verify проверил
        # тот же артикул, который cartplan собирается отправить.
        from app import repo

        shop = repo.get_store(code)
        for line in plan.lines:
            product_id = getattr(line, "product_id", None)
            if not product_id:
                continue
            mapping = repo.confirmed_mapping(product_id, shop.id) if shop else None
            if not mapping or str(mapping.get("sku") or "") != str(line.sku):
                return changed_note
    if code == "metro":
        from app import purchase

        groups = {}
        for line in plan.lines:
            groups.setdefault(str(line.sku), []).append(line)
        for group in groups.values():
            if len(group) < 2:
                continue
            products = {line.product_id for line in group}
            if None in products or len(products) != 1:
                return "Разные товары связаны с одним артикулом METRO. Проверьте связи и пересчитайте корзину."
            count = sum(purchase.pieces(line.qty, line.unit, line.pack_g, line.per, limit=None)[0]
                        for line in group)
            if count > purchase.QTY_LIMIT:
                return f"Для одного товара получается больше {purchase.QTY_LIMIT} упаковок. Уменьшите количество."
    # Сеть, чью корзину мы умеем наполнять, без входа молчит о причине: умение
    # включает только вход, сохранённый на «Кабинете» (store_accounts.mark_connected),
    # и cartplan.why_not ответил бы описанием сети вместо «войдите». Говорим прямо.
    ability = store_accounts.ABILITIES.get(code)
    if ability and store_accounts.CART in ability.gives and shopstore.load(code) is None:
        return ("вход не сохранён — откройте сеть на «Кабинетах» и войдите, "
                f"тогда {len(plan.lines)} поз. лягут в корзину")
    why = cartplan.why_not(code)
    if why:
        return f"в кабинет не положить: {why}"
    unknown = f", незнакомых сети {len(plan.unknown)}" if plan.unknown else ""
    # Корзина сюда уже уезжала недавно — сеть кладёт поверх лежащего, и второй
    # заход удвоил бы её. Положить ещё раз можно только явно: --again.
    sent = None if again else cart.already_sent(code)
    if sent:
        return (f"корзина уже передана в {sent['finished_at'][11:16]} "
                f"({sent['landed']} поз.) — второй раз не кладу, иначе всё ляжет дважды; "
                "очистили корзину — запустите с --again")
    if dry_run:
        return f"положу в корзину {len(plan.lines)} поз. на {plan.total:.2f} ₽{unknown}"

    if changed():
        return changed_note
    started = cart.start(code, phone, plan, wait=True, again=again)
    # Передача с ожиданием закрывает рабочее место за собой, как её фоновый поток,
    # а пачке оно нужно дальше — под следующую сеть.
    users.open_workspace(phone)
    if not started:
        return "в эту сеть уже идёт передача — вторую не пускаю, иначе всё ляжет дважды"
    driver.close(code, phone)
    got = cart.progress(code) or {}
    landed = sum(1 for item in (got.get("items") or []) if item.get("ok"))
    return f"легло {landed} из {len(plan.lines)}{unknown}. {got.get('note') or ''}".strip()


def run(phones: list[str] | None = None, basket: int | None = None,
        dry_run: bool = False, again: bool = False) -> list[str]:
    """Пройти рабочие места и вернуть отчёт строками.

    Без номеров — все рабочие места, кроме демо: демо — витрина с выдуманной
    корзиной, и класть её в настоящие кабинеты незачем. Корзина — последняя
    созданная, как на «Результате», если номер корзины не назван.
    """
    from app import repo, users
    from app.shopbrowser import store as shopstore

    out: list[str] = []
    for phone in phones or [p for p in users.list_workspaces() if p != users.DEMO]:
        if not users.exists(phone):
            out.append(f"{mask(phone)}: рабочего места нет")
            continue
        users.open_workspace(phone)
        try:
            # Какие кабинеты открыты — первое, что надо знать про рабочее место:
            # без входа в корзину Магнита класть некуда, есть там корзина или нет.
            logins = shopstore.saved_stores()
            where = f"входы сохранены: {', '.join(logins)}" if logins else "входов в сети нет"
            baskets = repo.list_baskets()
            chosen = next((b for b in baskets if basket is None or int(b["id"]) == basket), None)
            if chosen is None:
                out.append(f"{mask(phone)}: корзин нет — соберите её на экране «Корзина» "
                           f"(«Как в прошлый раз»); {where}" if basket is None
                           else f"{mask(phone)}: корзины #{basket} нет; {where}")
                continue
            basket_id = int(chosen["id"])
            items = repo.basket_items(basket_id)
            if not items:
                out.append(f"{mask(phone)}: корзина «{chosen.get('name')}» пуста")
                continue
            best = preferred_variant(basket_id)
            if best is None:
                out.append(f"{mask(phone)}: корзина «{chosen.get('name')}» не посчиталась — "
                           "у её позиций нет цен ни в одной сети")
                continue
            out.append(f"{mask(phone)}: корзина «{chosen.get('name')}», {len(items)} поз. — "
                       f"{best.title}, {best.total:.2f} ₽; {where}")
            for store in best.stores:
                try:
                    note = fill_store(phone, store, dry_run=dry_run, again=again, basket_id=basket_id)
                except Exception as exc:  # noqa: BLE001 — одна сеть не должна ронять остальные
                    log.exception("%s: корзина не передалась", store.store_code)
                    users.open_workspace(phone)
                    note = f"не вышло: {type(exc).__name__}: {exc}"
                out.append(f"    {store.store_name}: {note}")
        finally:
            users.deactivate()
    return out


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(
        description="Положить корзины, посчитанные в приложении, в кабинеты сетей")
    parser.add_argument("--phone", action="append",
                        help="только это рабочее место (можно несколько раз)")
    parser.add_argument("--basket", type=int, help="номер корзины вместо последней")
    parser.add_argument("--dry-run", action="store_true",
                        help="показать, что будет сделано, ничего не кладя и не создавая")
    parser.add_argument("--again", action="store_true",
                        help="положить ещё раз, хотя корзина уже передавалась недавно "
                             "(сеть кладёт поверх лежащего — только после очистки корзины)")
    args = parser.parse_args(argv)
    report = run(args.phone, args.basket, args.dry_run, args.again)
    print("\n".join(report) if report else "рабочих мест нет")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
