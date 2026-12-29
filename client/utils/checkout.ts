import type { WorkspaceSnapshot } from '../types';
import type { StoreCartQuote, StoreConnection, Variant } from '../../src/types';
import { goods, qtyLabel, STORE_HOME_URLS } from '../../src/shared/format';
import { KorzinaBridge } from '../device';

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
  return !!stamp && quote?.stamp === stamp && quote.status === 'ready' && quote.items_confirmed === true &&
    !quote.has_extra_items && typeof quote.expires_at_ms === 'number' && Number.isFinite(quote.expires_at_ms) &&
    quote.expires_at_ms > Date.now() && count > 0 &&
    quote.available_count === count && quote.total_count === count && !quote.missing_names.length;
}

export function hasCurrentExtraItems(code: string, quote: StoreCartQuote | undefined,
                                     stamp: string | null | undefined, basket: number | null, now = Date.now()) {
  return !!stamp && !!basket && quote?.basket_id === basket && quote.store_code === code &&
    quote.stamp === stamp && (quote.status === 'ready' || (quote.status === 'error' && quote.reason === 'failed')) &&
    quote.has_extra_items === true && typeof quote.expires_at_ms === 'number' &&
    Number.isFinite(quote.expires_at_ms) && quote.expires_at_ms > now;
}

/** Открывает корзину сети для сверки, не запуская распределение товаров. */
export function openCartForReview(code: string, lines: unknown[], basket: number | null, stamp?: string) {
  return !!basket && KorzinaBridge.openCart(code, lines, null, true, basket, stamp);
}

/** The store's step for loose goods is unknown until it returns the filled basket. */
export function transferWarnings(part: Variant['stores'][number], prices: WorkspaceSnapshot['prices'], mobile: boolean) {
  const weighed: string[] = [];
  let capped = false;
  const counts = new Map<string, number>();
  for (const line of part.lines) {
    const snap = prices[String(line.product_id)]?.[part.store_code];
    const unit = String(snap?.unit || '').toLowerCase();
    const pack = snap && unit !== 'kg' && unit !== 'кг' ? snap.weight_g : null;
    const key = snap?.sku ? 'sku:' + snap.sku : 'product:' + line.product_id;
    if (line.unit === 'kg' && !(pack && pack > 0)) {
      weighed.push(shoppingLine(line));
      if (!counts.has(key)) counts.set(key, 0);
      continue;
    }
    const units = line.unit === 'kg' && pack ? line.qty * 1000 / pack : line.qty;
    const count = (counts.get(key) || 0) + Math.max(1, Math.ceil(units - 1e-9));
    counts.set(key, count);
    // Matches purchase.QTY_LIMIT and shopbrowser.cart.LINE_LIMIT in the phone plan.
    if (count > 30) capped = true;
  }
  const warnings: string[] = [];
  if (weighed.length) {
    const label = weighed.length === 1 ? weighed[0] : 'На развес · ' + goods(weighed.length);
    warnings.push(label + '. Проверьте вес в корзине магазина. Шаг взвешивания и итоговая цена могут отличаться.');
  }
  if (mobile && capped) warnings.push('Телефон добавляет до 30 штук одного товара. Проверьте количество и добавьте остаток в магазине.');
  if (mobile && counts.size > 60) warnings.push('За один раз телефон передаёт до 60 позиций. Сверьте список и добавьте остальные товары в магазине.');
  return warnings;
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
