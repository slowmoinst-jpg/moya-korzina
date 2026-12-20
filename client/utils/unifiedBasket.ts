import { NBSP, num, plural, qtyLabel, where, wholeText } from '../../src/shared/format';
import type { BasketItem, Store, StoreBreakdown, Variant } from '../../src/types';
import type { ClientBoard, WorkspaceSnapshot } from '../types';
import { usablePrice, type BasketItemView } from '../engine';
import { linePrice } from './linePrice';

/** В строке товара «900 г» и «1,5 л» переносятся целиком. */
export function productLineName(name: string): string {
  return name.replace(/(\d) +(?=(?:кг|г|мг|л|мл|шт|уп)(?:$|[\s.,)\/]))/gi, '$1' + NBSP);
}

// Сумма строки относится ко всему количеству. Развес в целых упаковках
// показывается отдельно в примечании расчёта linePrice.
export function chargedQuantity(item: Pick<BasketItemView, 'unit' | 'qty' | 'weight_g'>): string {
  if (item.unit === 'kg') return qtyLabel(item.qty, item.unit);
  const count = Math.max(1, Math.ceil(item.qty - 1e-9));
  if (!item.weight_g || item.weight_g <= 0) return qtyLabel(count, item.unit);
  const pack = item.weight_g >= 1000 ? `${num(item.weight_g / 1000)} кг` : `${num(item.weight_g)} г`;
  return count > 1 ? `${num(count)} × ${pack}` : pack;
}

export const STORE_COLOR: Record<string, string> = {
  magnit: '#D8452B',
  vkusvill: '#2E9E5B',
  pyaterochka: '#E2A32B',
  lenta: '#3B6FD4',
  dixy: '#C8562F',
  samokat: '#7A5CD0',
  metro: '#1F3A93',
  perekrestok: '#0E7C66',
  fixprice: '#5B6573',
  vprok: '#0E7C66',
  monetka: '#D8452B',
};

export function pluralGoods(n: number): string {
  return `${n} ${plural(n, 'товар', 'товара', 'товаров')}`;
}

export function pluralGoodsGenitive(n: number): string {
  const abs = Math.abs(Math.trunc(n));
  const mod100 = abs % 100;
  const mod10 = abs % 10;
  if (mod10 === 1 && mod100 !== 11) return `${abs} товара`;
  return `${abs} товаров`;
}

export function pluralOrders(n: number): string {
  return `${n} ${plural(n, 'заказ', 'заказа', 'заказов')}`;
}

export interface VariantSegment {
  code: string;
  name: string;
  pct: number;
}

export interface VariantOptionModel {
  index: number;
  key: string;
  title: string;
  shortBarTitle: string;
  why: string;
  codes: string[];
  storeCount: number;
  have: number;
  of: number;
  lack: number;
  total: number;
  diffFromBest: number;
  isBest: boolean;
  isSelected: boolean;
  delivery: number;
  deliveryKnown: boolean;
  includesService: boolean;
  savingsTotal: number;
  cashback: number;
  minOrderShortfall: number;
  liveVerified: boolean;
  segments: VariantSegment[];
}

/** Нулевая ставка в предварительном расчёте не обещает бесплатную доставку. */
export function deliveryLabel(
  opt: Pick<VariantOptionModel, 'delivery' | 'deliveryKnown' | 'liveVerified'>,
  compact = false,
): string {
  if (!opt.deliveryKnown && opt.liveVerified) return compact ? 'в итоге' : 'в итоге сети';
  if (!opt.deliveryKnown || (!opt.liveVerified && opt.delivery === 0)) return 'уточнить';
  return wholeText(opt.delivery);
}

export interface StoreThresholdInfo {
  type: 'min' | 'free';
  target: number;
  shortfall: number;
  pct: number;
}

export interface TopupSuggestion {
  id: number;
  name: string;
  price: number;
  qty: number;
  quantityLabel: string;
}

function buildSegments(stores: StoreBreakdown[]): VariantSegment[] {
  const raw = stores.map((s) => ({
    code: s.store_code,
    name: s.store_name,
    val: Math.max(1, s.total > 0 ? s.total : s.subtotal),
  }));
  const sum = raw.reduce((acc, r) => acc + r.val, 0) || 1;
  return raw.map((r) => ({
    code: r.code,
    name: r.name,
    pct: Math.max(8, Math.round((r.val / sum) * 100)),
  }));
}

function buildShortTitle(variant: Variant): string {
  if (variant.stores.length === 1) {
    return variant.stores[0].store_name;
  }
  const names = variant.stores.map((s) => s.store_name).join(' + ');
  return `${pluralOrders(variant.stores.length)} · ${names}`;
}

function buildWhyLine(
  variant: Variant,
  isBest: boolean,
  lack: number,
  minOrderShortfall: number,
  bestHasMultiple: boolean
): string {
  if (minOrderShortfall > 0) {
    return 'Нужно добавить товары до минимального заказа';
  }
  if (isBest) {
    if (lack === 0 && variant.stores.length === 1) return 'Все товары в одном заказе';
    if (lack === 0) return 'Все товары в нескольких заказах';
    return `Наиболее полная корзина · нет ${pluralGoodsGenitive(lack)}`;
  }
  if (lack > 0) {
    return variant.stores.length === 1
      ? `Один заказ · нет ${pluralGoodsGenitive(lack)} ${where(variant.stores[0].store_code, variant.stores[0].store_name)}`
      : `Нет ${pluralGoodsGenitive(lack)} — можно подобрать замену`;
  }
  if (variant.stores.length === 1 && bestHasMultiple) {
    return 'Один курьер и один пакет без деления';
  }
  if (variant.stores.length === 1) {
    return 'Один заказ · все товары в наличии';
  }
  return `${pluralOrders(variant.stores.length)} · все товары в наличии`;
}

export function buildVariantOptions(
  board: ClientBoard,
  totalItems: number,
  storesByCode: Map<string, Store>
): VariantOptionModel[] {
  if (!board.allVariants.length || totalItems <= 0) return [];

  const bestVariant = board.allVariants[board.bestIndex] || board.allVariants[0];
  const bestTotal = bestVariant ? bestVariant.total : 0;
  const bestHasMultiple = Boolean(bestVariant && bestVariant.stores.length > 1);

  const orderedIndices: number[] = [];
  const seen = new Set<number>();
  for (const p of [...board.places, ...board.morePlaces]) {
    if (!seen.has(p.n) && board.allVariants[p.n]) {
      seen.add(p.n);
      orderedIndices.push(p.n);
    }
  }
  for (let i = 0; i < board.allVariants.length; i++) {
    if (!seen.has(i)) {
      seen.add(i);
      orderedIndices.push(i);
    }
  }

  return orderedIndices.map((idx) => {
    const v = board.allVariants[idx];
    const lack = v.missing_products.length;
    const have = Math.max(0, totalItems - lack);
    const delivery = Math.round(
      v.stores.reduce((acc, s) => acc + (s.delivery || 0) + (s.service_fee || 0), 0) * 100
    ) / 100;
    const savingsTotal = Math.round(
      v.stores.reduce((acc, s) => acc + (s.promo_discount || 0) + (s.bonus_applied || 0), 0) * 100
    ) / 100;
    const cashback = Math.round(
      v.stores.reduce((acc, s) => acc + (s.discount || 0), 0) * 100
    ) / 100;
    const minOrderShortfall = Math.round(
      v.stores.reduce((acc, s) => {
        if (!s.below_min_order) return acc;
        const minOrder = s.min_order_effective ?? storesByCode.get(s.store_code)?.min_order ?? 0;
        return acc + Math.max(0, minOrder - s.subtotal);
      }, 0) * 100
    ) / 100;

    const isBest = idx === board.bestIndex;
    const isSelected = idx === board.onIndex;
    const title =
      v.stores.length === 1
        ? v.stores[0].store_name
        : `${pluralOrders(v.stores.length)} · ${v.stores.map((s) => s.store_name).join(' + ')}`;

    return {
      index: idx,
      key: v.stores.map((s) => s.store_code).join('+'),
      title,
      shortBarTitle: buildShortTitle(v),
      why: buildWhyLine(v, isBest, lack, minOrderShortfall, bestHasMultiple),
      codes: v.stores.map((s) => s.store_code),
      storeCount: v.stores.length,
      have,
      of: totalItems,
      lack,
      total: v.total,
      diffFromBest: isBest ? 0 : Math.round(v.total - bestTotal),
      isBest,
      isSelected,
      delivery,
      deliveryKnown: v.stores.every((s) => s.delivery_known !== false),
      includesService: v.stores.some(s => (s.service_fee ?? 0) > 0),
      savingsTotal,
      cashback,
      minOrderShortfall,
      liveVerified: v.stores.every((s) => s.live_verified),
      segments: buildSegments(v.stores),
    };
  });
}

export function getStoreThresholdInfo(
  breakdown: StoreBreakdown,
  store?: Store
): StoreThresholdInfo | null {
  if (!store) return null;
  const minOrder = breakdown.min_order_effective ?? store.min_order;
  const freeFrom = breakdown.free_delivery_from_effective ?? store.free_delivery_from;
  if (breakdown.below_min_order && minOrder > 0) {
    const shortfall = Math.round((minOrder - breakdown.subtotal) * 100) / 100;
    if (shortfall > 0) {
      return {
        type: 'min',
        target: minOrder,
        shortfall,
        pct: Math.min(100, Math.max(4, Math.round((breakdown.subtotal / minOrder) * 100))),
      };
    }
  }
  if (breakdown.delivery > 0 && freeFrom > 0) {
    const shortfall = Math.round((freeFrom - breakdown.subtotal) * 100) / 100;
    if (shortfall > 0) {
      return {
        type: 'free',
        target: freeFrom,
        shortfall,
        pct: Math.min(
          100,
          Math.max(4, Math.round((breakdown.subtotal / freeFrom) * 100))
        ),
      };
    }
  }
  return null;
}

export function getStoreTopupSuggestions(
  storeCode: string,
  shortfall: number,
  ws: WorkspaceSnapshot,
  inBasketIds: Set<number>,
  limit = 3
): TopupSuggestion[] {
  const historyCounts = new Map<number, number>();
  for (const row of ws.history) {
    if (row.product_id != null) {
      historyCounts.set(row.product_id, (historyCounts.get(row.product_id) || 0) + 1);
    }
  }

  const candidates: Array<TopupSuggestion & { score: number }> = [];
  for (const prod of ws.products) {
    if (!prod.active || inBasketIds.has(prod.id)) continue;
    const sp = ws.prices[String(prod.id)]?.[storeCode];
    if (!sp || sp.in_stock !== true || !usablePrice(ws, sp)) continue;
    const pack = sp.weight_g != null && Number.isFinite(sp.weight_g) && sp.weight_g > 0
      ? sp.weight_g : null;
    const qty = prod.unit === 'kg' && pack !== null ? Math.round(pack) / 1000 : 1;
    // В корзине вес хранится с точностью до грамма. Если вес упаковки не
    // представим точно, не обещаем одну упаковку с другим количеством.
    if (prod.unit === 'kg' && pack !== null && Math.abs(qty * 1000 - pack) > 1e-6) continue;
    const calculated = linePrice(prod, qty, sp, storeCode);
    if (!calculated) continue;
    const price = calculated.value;
    const quantityLabel = prod.unit === 'kg' && pack !== null && sp.unit !== 'kg'
      ? `1 уп. (${num(pack)} г)` : qtyLabel(qty, prod.unit);
    const times = historyCounts.get(prod.id) || 0;
    const ratio = price / Math.max(shortfall, 1);
    const coversBonus = price >= shortfall && price <= shortfall * 1.65 ? 30 : 0;
    const nearBonus = Math.max(0, 20 - Math.abs(ratio - 1) * 18);
    const habitBonus = times > 0 ? 50 + Math.min(times, 10) * 5 : 0;
    const overspendPenalty = price > shortfall * 2.5 ? 25 : 0;
    candidates.push({
      id: prod.id,
      name: prod.title || prod.name,
      price,
      qty,
      quantityLabel,
      score: habitBonus + coversBonus + nearBonus - overspendPenalty,
    });
  }
  candidates.sort((a, b) => b.score - a.score || a.price - b.price);
  return candidates.slice(0, limit).map(({ id, name, price, qty, quantityLabel }) =>
    ({ id, name, price, qty, quantityLabel }));
}

/** Добавляем именно предложенное количество и закрепляем его за выбранной сетью. */
export function addTopupToBasket(items: BasketItem[], basketId: number, item: TopupSuggestion,
                                storeCode: string): BasketItem[] {
  const next = [...items];
  const index = next.findIndex(line => line.product_id === item.id);
  if (index >= 0) {
    next[index] = {...next[index], qty: Math.round((next[index].qty + item.qty) * 1000) / 1000,
      preferred_store: storeCode};
  } else {
    next.push({basket_id: basketId, product_id: item.id, qty: item.qty, preferred_store: storeCode});
  }
  return next;
}
