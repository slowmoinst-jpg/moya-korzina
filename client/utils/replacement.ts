import { getActiveBasket, usablePrice, type BasketItemView } from '../engine';
import type { SearchResultItem, WorkspaceSnapshot } from '../types';
import { isAvailableStore, usableStoreSku } from '../../src/shared/storeAvailability';
import { searchPrice } from '../../src/shared/searchPrice';
import { linePrice } from './linePrice';

export function replacementTarget(ws: WorkspaceSnapshot, item: BasketItemView) {
  return {
    item, phone: ws.phone, demo: ws.isDemo, basketId: getActiveBasket(ws)?.id,
    address: ws.address, point: String(ws.point),
  };
}

export type ReplacementTarget = ReturnType<typeof replacementTarget>;

export function targetMatches(ws: WorkspaceSnapshot, target: ReplacementTarget): boolean {
  const { item, phone, demo, basketId, address, point } = target;
  if (ws.phone !== phone || ws.isDemo !== demo || !basketId || getActiveBasket(ws)?.id !== basketId ||
      ws.address !== address || String(ws.point) !== point) return false;
  const row = ws.basketItems[String(basketId)]?.find(r => r.product_id === item.product_id);
  return !!row && row.qty === item.qty && (row.fallback_product_id ?? null) === (item.fallback_product_id ?? null) &&
    (isAvailableStore(row.preferred_store) ? row.preferred_store ?? null : null) === (item.preferredStore ?? null) &&
    ws.products.find(p => p.id === item.product_id)?.unit === item.unit;
}

export function canChoose(ws: WorkspaceSnapshot, target: Pick<ReplacementTarget, 'item'>,
                          row: SearchResultItem, code: string): boolean {
  const { product, prices } = row;
  const offer = prices[code];
  const { item } = target;
  return (!item.preferredStore || item.preferredStore === code) && Number.isSafeInteger(product.id) && !!product.id &&
    product.id !== item.product_id && product.active && product.unit === item.unit &&
    !!offer?.in_stock && offer.store_code === code && usableStoreSku(code, offer.sku, ws.isDemo) &&
    usablePrice(ws, offer) && !!searchPrice(offer) && !!linePrice(product, item.qty, offer, code);
}

/** У результата поиска может быть временный отрицательный номер.
 * При сохранении меняется номер, но не артикул выбранного товара. */
export function checkedChoice(ws: WorkspaceSnapshot, target: ReplacementTarget,
                              selected: SearchResultItem, confirmed: SearchResultItem, code: string): boolean {
  const id = confirmed.product.id;
  const known = ws.products.find(p => p.id === id);
  const current = ws.prices[String(id)]?.[code];
  const received = confirmed.prices[code];
  if (current && received && Date.parse(current.fetched_at) > Date.parse(received.fetched_at) &&
      (current.sku !== received.sku || !current.in_stock || !usablePrice(ws, current))) return false;
  return id > 0 && (!known || (known.active && known.unit === target.item.unit)) &&
    (selected.product.id < 0 || selected.product.id === id) &&
    canChoose(ws, target, selected, code) && canChoose(ws, target, confirmed, code) &&
    selected.prices[code].sku === confirmed.prices[code].sku;
}

export function assignFallback(ws: WorkspaceSnapshot, target: ReplacementTarget,
                               choice: SearchResultItem | null, code?: string): WorkspaceSnapshot {
  if (!targetMatches(ws, target)) return ws;
  if (choice && (!code || !checkedChoice(ws, target, choice, choice, code))) return ws;
  const key = String(target.basketId);
  const id = choice?.product.id ?? null;
  const rows = ws.basketItems[key].map(row => row.product_id === target.item.product_id
    ? { ...row, fallback_product_id: id } : row);
  const products = !choice || ws.products.some(p => p.id === id) ? ws.products : [...ws.products, choice.product];
  const current = code && ws.prices[String(id)]?.[code];
  const prices = choice && code && (!current || !(Date.parse(current.fetched_at) > Date.parse(choice.prices[code].fetched_at))) ? {
    ...ws.prices, [String(id)]: { ...ws.prices[String(id)], [code]: choice.prices[code] },
  } : ws.prices;
  return { ...ws, products, prices, basketItems: { ...ws.basketItems, [key]: rows }, fallbacks: null };
}
