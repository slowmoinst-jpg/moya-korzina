import type { WorkspaceSnapshot } from '../types';
import type { StoreCartQuote, StoreConnection, Variant } from '../../src/types';
import { qtyLabel, STORE_HOME_URLS } from '../../src/shared/format';

export function connected(c?: StoreConnection) {
  return !!c?.connected && !c.again && c.mode !== 'manual';
}

export function storeKey(variant: Variant) {
  return variant.stores.map(s => s.store_code).sort().join('+');
}

// Each network receives only its own lines. Never reuse a link to the
// entire basket for one part of a split order.
export function orderLines(variant: Variant) {
  return Object.fromEntries(variant.stores.map(s => [s.store_code, s.lines.map(line => ({
    product_id: line.product_id, name: line.product_name, qty: line.qty, unit: line.unit,
  }))]));
}

export function currentLink(code: string, quote: StoreCartQuote | undefined,
                            stamp: string | null | undefined, split: boolean, count?: number) {
  if (split || !stamp || quote?.stamp !== stamp || quote.store_code !== code || !quote.cart_link) return null;
  if (count != null && (count !== quote.total_count || !!quote.missing_names?.length ||
      (code === 'vkusvill' && count > 20) || (code === 'lenta' && count > 100))) return null;
  return storeLink(code, quote.cart_link);
}

export function storeLink(code: string, url: string) {
  if (!STORE_HOME_URLS[code]) return null;
  try {
    const link = new URL(url);
    const host = new URL(STORE_HOME_URLS[code]).hostname.replace(/^www\./, '');
    if (link.protocol !== 'https:' || link.port || link.username || link.password ||
        (link.hostname !== host && !link.hostname.endsWith('.' + host))) return null;
    return link.href;
  } catch {
    return null;
  }
}

export function confirmedCart(quote: StoreCartQuote | undefined, stamp: string | null | undefined, count: number) {
  return !!stamp && quote?.stamp === stamp && quote.status === 'ready' && quote.items_confirmed === true && count > 0 &&
    quote.available_count === count && quote.total_count === count && !quote.missing_names.length;
}

/** Include both the quantity and the pack size in the review and the copied list. */
export function shoppingLine(
  line: {product_name: string; qty: number; unit: string},
  weight?: number | null,
) {
  const title = line.product_name.trim();
  const hasSize = /\d\s*(?:г|гр|кг|мл|л|л[.]|g|kg|ml|l)(?![a-zа-я])/iu.test(title);
  const size = line.unit === 'pcs' && weight && weight > 0 && !hasSize
    ? ' ' + weight.toLocaleString('ru-RU') + ' г' : '';
  return title + size + ' — ' + qtyLabel(line.qty, line.unit);
}

// A changed basket needs a new total. Keep a fresh minimum for this address
// so adding one pack cannot make an outstanding shortfall disappear.
export function minimumsAfterEdit(prev: WorkspaceSnapshot, next: WorkspaceSnapshot, now = Date.now()) {
  if (next.phone !== prev.phone || prev.lastBasketId !== next.lastBasketId ||
      prev.address !== next.address || String(prev.point) !== String(next.point)) return {};
  const kept: NonNullable<WorkspaceSnapshot['basketMinimums']> = {};
  for (const [code, floor] of Object.entries(prev.basketMinimums ?? {})) {
    if (floor.until > now) kept[code] = floor;
  }
  for (const [code, q] of Object.entries(prev.storeQuotes ?? {})) {
    if (!prev.basketStamp || q.stamp !== prev.basketStamp || q.store_code !== code ||
        q.status !== 'ready' || !q.totals_usable || q.source !== 'network' ||
        !q.expires_at_ms || q.expires_at_ms <= now || !Number.isFinite(q.expires_at_ms)) continue;
    if (q.min_order != null && q.min_order > 0 && Number.isFinite(q.min_order)) {
      kept[code] = { amount: q.min_order, until: q.expires_at_ms };
    } else if (q.min_order === 0) {
      delete kept[code];
    }
  }
  return kept;
}
