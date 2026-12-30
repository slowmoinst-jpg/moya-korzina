import React, { useEffect, useMemo, useRef } from 'react';
import {
  num,
  rub,
  stepForUnit,
  where,
  wholeText,
} from '../../src/shared/format';
import { purchasedProducts } from '../../src/shared/searchRank';
import { searchPrice } from '../../src/shared/searchPrice';
import { packSuffix, productSize } from '../../src/shared/packSize';
import type { StoreProductPrice, Variant } from '../../src/types';
import { usablePrice, type BasketItemView } from '../engine';
import type {
  HabitItem,
  SearchResultItem,
  WorkspaceSnapshot,
} from '../types';
import { pluralGoods } from '../utils/unifiedBasket';
import { linePrice } from '../utils/linePrice';
import { Icon, MoneyExact, MoneyWhole, ProductPic } from './Icons';
import { SearchPic } from './SearchPic';

interface SearchOverlaySheetProps {
  open: boolean;
  ws: WorkspaceSnapshot;
  query: string;
  searching: boolean;
  searchError: string;
  results: SearchResultItem[];
  habits: HabitItem[];
  replacing: BasketItemView | null;
  targetStoreCode: string | null;
  targetStoreName: string | null;
  scopeStoreCodes: string[];
  replacementEmpty: string;
  inBasketMap: Map<number, number>;
  confirmingId: number | null;
  storeNameByCode: Map<string, string>;
  onQueryChange: (next: string) => void;
  onRetry: () => void;
  onClose: () => void;
  onAddProduct: (item: SearchResultItem, storeCode?: string) => void;
  onAddHabit: (habit: HabitItem) => void;
  onStepQty: (productId: number, currentQty: number, unit: 'pcs' | 'kg', delta: number) => void;
  onChooseReplacement: (row: SearchResultItem, storeCode: string) => void;
  onOpenStoreCatalog?: (storeCode: string) => void;
}

export const SearchOverlaySheet: React.FC<SearchOverlaySheetProps> = ({
  open,
  ws,
  query,
  searching,
  searchError,
  results,
  habits,
  replacing,
  targetStoreCode,
  targetStoreName,
  scopeStoreCodes,
  replacementEmpty,
  inBasketMap,
  confirmingId,
  storeNameByCode,
  onQueryChange,
  onRetry,
  onClose,
  onAddProduct,
  onAddHabit,
  onStepQty,
  onChooseReplacement,
  onOpenStoreCatalog,
}) => {
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) return;
    const t = window.setTimeout(() => {
      inputRef.current?.focus();
    }, 30);
    return () => window.clearTimeout(t);
  }, [open, replacing?.product_id, targetStoreCode]);

  const boughtIds = useMemo(() => purchasedProducts(ws.history), [ws.history]);
  const connectedStoreCodes = useMemo(
    () =>
      Object.entries(ws.connections || {})
        .filter(([, conn]) => Boolean(conn?.connected))
        .map(([code]) => code),
    [ws.connections]
  );

  // Quick-add suggestions when query < 2 chars in regular add mode
  const quickSuggestions = useMemo(() => {
    if (replacing || query.trim().length >= 2) return [];
    const list: SearchResultItem[] = [];
    const seen = new Set<number>();
    const allowedCodes = targetStoreCode
      ? [targetStoreCode]
      : connectedStoreCodes.length > 0
        ? connectedStoreCodes
        : null;
    const matchAllowed = (prices: Record<string, StoreProductPrice>) =>
      allowedCodes
        ? allowedCodes.some((code) => Boolean(prices[code]?.in_stock && searchPrice(prices[code])))
        : Object.values(prices).some((p) => p.in_stock && searchPrice(p));

    // First include habits not yet in basket
    for (const h of habits) {
      if (inBasketMap.has(h.pid) || seen.has(h.pid)) continue;
      const prod = ws.products.find((p) => p.id === h.pid);
      if (!prod) continue;
      const prices = ws.prices[String(prod.id)] || {};
      if (allowedCodes && !matchAllowed(prices)) continue;
      seen.add(prod.id);
      list.push({
        product: prod,
        prices,
        chainsCount: Object.values(prices).filter(
          (p) => p.in_stock && searchPrice(p) && (!allowedCodes || allowedCodes.includes(p.store_code))
        ).length,
        small: h.why,
      });
      if (list.length >= 8) break;
    }

    // Fill from catalog available in target/connected stores (or all stores if none connected)
    if (list.length < 8) {
      for (const prod of ws.products) {
        if (prod.active === false || inBasketMap.has(prod.id) || seen.has(prod.id)) continue;
        const prices = ws.prices[String(prod.id)] || {};
        if (!matchAllowed(prices)) continue;
        seen.add(prod.id);
        list.push({
          product: prod,
          prices,
          chainsCount: Object.values(prices).filter(
            (p) => p.in_stock && searchPrice(p) && (!allowedCodes || allowedCodes.includes(p.store_code))
          ).length,
          small: productSize(prod),
        });
        if (list.length >= 8) break;
      }
    }

    return list;
  }, [replacing, query, habits, ws.products, ws.prices, inBasketMap, targetStoreCode, connectedStoreCodes]);

  if (!open) return null;

  const trimmed = query.trim();
  const title = replacing ? 'Подобрать аналог' : 'Добавить в корзину';
  const subtitle = replacing
    ? `Вместо «${replacing.name}»${targetStoreName ? ` · ${where(targetStoreCode, targetStoreName)}` : ''}`
    : targetStoreName
      ? `Подберём наличие ${where(targetStoreCode, targetStoreName)}`
      : connectedStoreCodes.length > 0
        ? 'Ищем товары в подключённых магазинах'
        : 'Найдём товар и сразу сравним цены по сетям';

  return (
    <div className="ub-sheet-backdrop" onClick={onClose}>
      <div
        className="ub-sheet ub-search-sheet"
        role="dialog"
        aria-modal="true"
        aria-label={title}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="ub-sheet-handle" />
        <div className="ub-sheet-head">
          <div className="ub-sheet-head-txt">
            <div className="ub-sheet-title">{title}</div>
            <div className="ub-sheet-sub">{subtitle}</div>
          </div>
          <button
            type="button"
            className="ub-icon-btn"
            aria-label="Закрыть поиск"
            onClick={onClose}
          >
            <Icon name="x" className="i ub-i-sm" />
          </button>
        </div>

        <div className="ub-search-box">
          <Icon name="search" className="i ub-search-ic" />
          <input
            ref={inputRef}
            type="search"
            className="ub-search-inp"
            value={query}
            onChange={(e) => onQueryChange(e.target.value)}
            placeholder={replacing ? 'Введите название аналога…' : 'Например: кефир, сыр, яблоки…'}
            aria-label={title}
          />
          {query && (
            <button
              type="button"
              className="ub-search-clr"
              aria-label="Очистить запрос"
              onClick={() => onQueryChange('')}
            >
              <Icon name="x" className="i ub-i-xs" />
            </button>
          )}
        </div>

        <div className="ub-search-results">
          {searchError && (
            <div className="ub-search-empty" role="status">
              <span>{searchError}</span>
              <button type="button" className="bt sm" onClick={onRetry}>
                Повторить
              </button>
            </div>
          )}

          {trimmed.length >= 2 ? (
            searchError && results.length === 0 ? null : searching && results.length === 0 ? (
              <div className="ub-search-empty">Ищем в каталоге…</div>
            ) : results.length === 0 ? (
              <div className="ub-search-empty">
                <span>{replacing ? replacementEmpty : `По запросу «${trimmed}» ничего не нашлось`}</span>
                {replacing && targetStoreCode && targetStoreName && onOpenStoreCatalog && (
                  <button
                    type="button"
                    className="bt sm"
                    onClick={() => {
                      const code = targetStoreCode;
                      onClose();
                      onOpenStoreCatalog(code);
                    }}
                  >
                    Открыть каталог {targetStoreName}
                  </button>
                )}
              </div>
            ) : (
              results.map((res) => {
                const qty = inBasketMap.get(res.product.id) || 0;
                const offers = Object.values(res.prices)
                  .filter(
                    (p) =>
                      p.in_stock && usablePrice(ws, p) &&
                      searchPrice(p) &&
                      (!replacing || scopeStoreCodes.includes(p.store_code))
                  )
                  .sort((a, b) => (linePrice(res.product, 1, a, a.store_code)?.value ?? searchPrice(a)!.value) -
                    (linePrice(res.product, 1, b, b.store_code)?.value ?? searchPrice(b)!.value));
                const preferredStoreOffer =
                  !replacing && targetStoreCode && res.prices[targetStoreCode]?.in_stock &&
                    usablePrice(ws, res.prices[targetStoreCode]) && searchPrice(res.prices[targetStoreCode])
                    ? res.prices[targetStoreCode]
                    : undefined;
                const bestOffer = preferredStoreOffer || offers[0];
                const bestPrice = searchPrice(bestOffer);
                const trustTag =
                  res.trustLabel ||
                  (res.product.previouslyBought || boughtIds.has(res.product.id)
                    ? 'Вы покупали'
                    : '');
                const isRowBusy = confirmingId === res.product.id;

                return (
                  <div key={res.product.id} className="ub-search-res-row">
                    <SearchPic item={res} />
                    <div className="ub-search-res-body">
                      <div className="ub-search-res-name">
                        {res.product.title || res.product.name}
                      </div>
                      <div className="ub-search-res-sub">
                        {bestPrice && (
                          <span className="ub-row-price num">
                            {!replacing && !preferredStoreOffer && offers.length > 1 ? 'от ' : ''}
                            <MoneyWhole value={bestPrice.value} />{bestPrice.perKg ? ' /кг' :
                              res.product.unit === 'kg' && bestOffer?.weight_g ? packSuffix(bestOffer.weight_g, bestOffer.raw_name) : ''}
                          </span>
                        )}
                        {!bestPrice && <span className="ub-price-unknown">Нет цены</span>}
                        {trustTag && !!res.product.weight_g && <span>{productSize(res.product, bestOffer?.raw_name)}</span>}
                        {trustTag && <span className="ub-trust-tag">{trustTag}</span>}
                        {!trustTag && res.small && <span>{res.small}</span>}
                        {replacing && bestOffer && (
                          <span>
                            {storeNameByCode.get(bestOffer.store_code) || bestOffer.store_code}
                          </span>
                        )}
                      </div>
                    </div>

                    {replacing ? (
                      <button
                        type="button"
                        className="ub-btn-dark sm"
                        disabled={isRowBusy || !bestOffer}
                        onClick={() => bestOffer && onChooseReplacement(res, bestOffer.store_code)}
                      >
                        {isRowBusy ? '…' : 'Выбрать'}
                      </button>
                    ) : qty > 0 ? (
                      <div className="ub-mini-step">
                        <button
                          type="button"
                          aria-label={qty <= stepForUnit(res.product.unit) ? 'Убрать товар' : 'Уменьшить'}
                          onClick={() => onStepQty(res.product.id, qty, res.product.unit, -1)}
                        >
                          <Icon
                            name={qty <= stepForUnit(res.product.unit) ? 'trash' : 'minus'}
                            className="i ub-i-xs"
                          />
                        </button>
                        <span className="num">{num(qty)}{res.product.unit === 'kg' ? ' кг' : ''}</span>
                        <button
                          type="button"
                          aria-label="Увеличить"
                          onClick={() => onStepQty(res.product.id, qty, res.product.unit, 1)}
                        >
                          <Icon name="plus" className="i ub-i-xs" />
                        </button>
                      </div>
                    ) : (
                      <button
                        type="button"
                        className="ub-search-add-plus"
                        aria-label={`Добавить ${res.product.title || res.product.name}`}
                        onClick={() => onAddProduct(res, targetStoreCode || undefined)}
                      >
                        <Icon name="plus" className="i ub-i-xs" />
                      </button>
                    )}
                  </div>
                );
              })
            )
          ) : (
            <>
              {quickSuggestions.length > 0 ? (
                <>
                  <div className="ub-search-section-lbl">
                    {targetStoreName ? `Есть ${where(targetStoreCode, targetStoreName)}` : 'Часто покупаете'}
                  </div>
                  {quickSuggestions.map((res) => {
                    const offer =
                      (targetStoreCode && res.prices[targetStoreCode]?.in_stock && searchPrice(res.prices[targetStoreCode])
                        ? res.prices[targetStoreCode]
                        : Object.values(res.prices)
                            .filter((p) => p.in_stock && searchPrice(p))
                            .sort((a, b) => (linePrice(res.product, 1, a, a.store_code)?.value ?? searchPrice(a)!.value) -
                              (linePrice(res.product, 1, b, b.store_code)?.value ?? searchPrice(b)!.value))[0]) || null;
                    const shownPrice = searchPrice(offer);
                    return (
                      <button
                        key={res.product.id}
                        type="button"
                        className="ub-search-res-row is-clickable"
                        onClick={() => {
                          const habit = habits.find((h) => h.pid === res.product.id);
                          if (habit && !targetStoreCode) {
                            onAddHabit(habit);
                          } else {
                            onAddProduct(res, targetStoreCode || undefined);
                          }
                          onClose();
                        }}
                      >
                        <ProductPic photo={res.product.photo} title={res.product.name} />
                        <div className="ub-search-res-body">
                          <div className="ub-search-res-name">
                            {res.product.title || res.product.name}
                          </div>
                          <div className="ub-search-res-sub">
                            {shownPrice && (
                              <span className="ub-row-price num">
                                <MoneyWhole value={shownPrice.value} />{shownPrice.perKg ? ' /кг' :
                                  res.product.unit === 'kg' && offer?.weight_g ? packSuffix(offer.weight_g, offer.raw_name) : ''}
                              </span>
                            )}
                            {res.small && <span>{res.small}</span>}
                          </div>
                        </div>
                        <span className="ub-search-add-plus" aria-hidden="true">
                          <Icon name="plus" className="i ub-i-xs" />
                        </span>
                      </button>
                    );
                  })}
                </>
              ) : (
                <div className="ub-search-empty">Введите минимум 2 буквы названия товара</div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
};

interface ReceiptBottomSheetProps {
  open: boolean;
  variant: Variant | null;
  when: string;
  address: string | null;
  hasAnyBonuses: boolean;
  applyBonuses: boolean;
  onToggleApplyBonuses?: (next: boolean) => void;
  onRefreshLive?: () => void;
  onClose: () => void;
}

export const ReceiptBottomSheet: React.FC<ReceiptBottomSheetProps> = ({
  open,
  variant,
  when,
  address,
  hasAnyBonuses,
  applyBonuses,
  onToggleApplyBonuses,
  onRefreshLive,
  onClose,
}) => {
  if (!open || !variant) return null;

  const totalDelivery = variant.stores.reduce((s, b) => s + (b.delivery || 0), 0);
  const totalService = variant.stores.reduce((s, b) => s + (b.service_fee || 0), 0);
  const totalPromo = variant.stores.reduce((s, b) => s + (b.promo_discount || 0), 0);
  const totalBonus = variant.stores.reduce((s, b) => s + (b.bonus_applied || 0), 0);
  const totalBonusAvail = variant.stores.reduce((s, b) => s + (b.bonus_available || 0), 0);
  const totalCashback = variant.stores.reduce((s, b) => s + (b.discount || 0), 0);
  const networkTotal = variant.stores.length === 1 ? variant.stores[0].network_total : null;

  return (
    <div className="ub-sheet-backdrop" onClick={onClose}>
      <div
        className="ub-sheet"
        role="dialog"
        aria-modal="true"
        aria-label="Расчёт заказа"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="ub-sheet-handle" />
        <div className="ub-sheet-head">
          <div className="ub-sheet-head-txt">
            <div className="ub-sheet-title">Расчёт · {variant.title}</div>
            <div className="ub-sheet-sub">
              {networkTotal != null ? '✓ Итог из корзины магазина' : 'Цены и доставка могут измениться'} · {when}
              {address ? ` · ${address}` : ''}
            </div>
          </div>
          <button
            type="button"
            className="ub-icon-btn"
            aria-label="Закрыть расчёт"
            onClick={onClose}
          >
            <Icon name="x" className="i ub-i-sm" />
          </button>
        </div>

        <div className="ub-receipt">
          {networkTotal != null ? (
            <>
              <div className="ub-rc-row">
                <span>К оплате в магазине</span>
                <span className="num"><MoneyExact value={networkTotal} /></span>
              </div>
              {totalDelivery > 0 && (
                <div className="ub-rc-row">
                  <span>В том числе доставка</span>
                  <span className="num"><MoneyExact value={totalDelivery} /></span>
                </div>
              )}
              {totalService > 0 && (
                <div className="ub-rc-row">
                  <span>В том числе сборы</span>
                  <span className="num"><MoneyExact value={totalService} /></span>
                </div>
              )}
            </>
          ) : (<>
          {variant.stores.map((sb) => (
            <div key={sb.store_code} className="ub-rc-row">
              <span>
                {sb.store_name} ({pluralGoods(sb.lines.length)})
                {sb.lines.filter(line => line.note).map(line => (
                  <span className="ub-pack-note" key={line.product_id}>{line.product_name} · {line.note}</span>
                ))}
              </span>
              <span className="num">
                <MoneyExact value={sb.subtotal} />
              </span>
            </div>
          ))}

          <div className="ub-rc-row">
            <span>Доставка</span>
            <span className="num">
              {totalDelivery > 0 ? <MoneyExact value={totalDelivery} /> : 'Уточните в магазине'}
            </span>
          </div>

          {totalService > 0 && (
            <div className="ub-rc-row">
              <span>Сервисный сбор</span>
              <span className="num">
                <MoneyExact value={totalService} />
              </span>
            </div>
          )}

          {totalPromo > 0 && (
            <div className="ub-rc-row is-ok">
              <span>Скидки и акции сетей</span>
              <span className="num">{rub(-totalPromo)}</span>
            </div>
          )}

          {totalBonus > 0 ? (
            <div className="ub-rc-row is-ok">
              <span>Бонусы магазинов</span>
              <span className="num">{rub(-totalBonus)}</span>
            </div>
          ) : totalBonusAvail > 0 && !applyBonuses ? (
            <div className="ub-rc-row">
              <span>Бонусы магазинов (выкл.)</span>
              <span className="num">до {rub(totalBonusAvail)}</span>
            </div>
          ) : null}
          </>)}

          {totalCashback > 0 && networkTotal == null && (
            <div className="ub-rc-row">
              <span>До кэшбэка</span>
              <span className="num"><MoneyExact value={variant.total + totalCashback} /></span>
            </div>
          )}

          {totalCashback > 0 && (
            <div className="ub-rc-row is-ok">
              <span>Ожидаемый кэшбэк</span>
              <span className="num">{rub(-totalCashback)}</span>
            </div>
          )}

          <div className="ub-rc-total">
            <span>{totalCashback > 0 ? 'С учётом кэшбэка' : networkTotal != null ? 'К оплате' : 'Предварительно'}</span>
            <span className="num">
              <MoneyExact value={variant.total} />
            </span>
          </div>
        </div>

        {networkTotal != null && totalBonusAvail > 0 && (
          <div className="ub-sheet-sub">Бонусы учитываются в корзине магазина</div>
        )}

        {networkTotal == null && hasAnyBonuses && onToggleApplyBonuses && (
          <button
            type="button"
            className={`ub-bonus-inline${applyBonuses ? ' is-on' : ''}`}
            role="switch"
            aria-checked={applyBonuses}
            onClick={() => onToggleApplyBonuses(!applyBonuses)}
          >
            <span>Списывать бонусы магазинов</span>
            <span className={`spa-switch${applyBonuses ? ' on' : ''}`} aria-hidden="true">
              <i />
            </span>
          </button>
        )}

        {onRefreshLive && (
          <button
            type="button"
            className="ub-btn-ghost full"
            onClick={() => {
              onRefreshLive();
              onClose();
            }}
          >
            Обновить цены и наличие
          </button>
        )}
      </div>
    </div>
  );
};
