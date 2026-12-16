import { plural, where } from '../../src/shared/format';
import type { Store, StoreBreakdown, Variant } from '../../src/types';
import type { ClientBoard, WorkspaceSnapshot } from '../types';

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
  vprok: '#2E8B57',
  monetka: '#D9232E',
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
  bestLack: number;
  total: number;
  diffFromBest: number;
  isBest: boolean;
  isSelected: boolean;
  delivery: number;
  savingsTotal: number;
  cashback: number;
  minOrderShortfall: number;
  liveVerified: boolean;
  segments: VariantSegment[];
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
  return variant.stores.map((s) => s.store_name).join(' + ');
}

function buildWhyLine(
  variant: Variant,
  isBest: boolean,
  lack: number,
  bestLack: number,
  minOrderShortfall: number,
  bestHasMultiple: boolean,
  sameCoveragePeers: number,
  cheaperSameCoverageExists: boolean
): string {
  if (minOrderShortfall > 0) {
    return 'Нужно добавить товары до минимального заказа';
  }
  if (isBest) {
    if (lack === 0 && variant.stores.length === 1) return 'Все товары в одном заказе по лучшей цене';
    if (lack === 0) return 'Самый выгодный вариант за все товары';
    if (cheaperSameCoverageExists && variant.stores.length === 1) {
      return `Один заказ без деления · нет ${pluralGoodsGenitive(lack)}`;
    }
    if (sameCoveragePeers > 0) {
      return `Лучшая цена за этот состав · нет ${pluralGoodsGenitive(lack)}`;
    }
    return `Наиболее полная корзина · нет ${pluralGoodsGenitive(lack)}`;
  }
  if (lack > bestLack) {
    return variant.stores.length === 1
      ? `Один заказ · нет ${pluralGoodsGenitive(lack)} ${where(variant.stores[0].store_code, variant.stores[0].store_name)}`
      : `${pluralOrders(variant.stores.length)} · можно подобрать замену`;
  }
  if (lack > 0) {
    return variant.stores.length === 1
      ? `Один заказ · нет ${pluralGoodsGenitive(lack)}`
      : `${pluralOrders(variant.stores.length)} · нет ${pluralGoodsGenitive(lack)}`;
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
  const bestLack = bestVariant ? bestVariant.missing_products.length : 0;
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

  const deliverableSameCoverage = orderedIndices.filter((idx) => {
    const v = board.allVariants[idx];
    return v && v.missing_products.length === bestLack && !v.stores.some((s) => s.below_min_order);
  });
  const sameCoveragePeers = Math.max(0, deliverableSameCoverage.length - 1);
  const cheaperSameCoverageExists = deliverableSameCoverage.some(
    (idx) => idx !== board.bestIndex && board.allVariants[idx].total < bestTotal - 1
  );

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
    const title = buildShortTitle(v);

    return {
      index: idx,
      key: v.stores.map((s) => s.store_code).join('+'),
      title,
      shortBarTitle: title,
      why: buildWhyLine(
        v,
        isBest,
        lack,
        bestLack,
        minOrderShortfall,
        bestHasMultiple,
        sameCoveragePeers,
        cheaperSameCoverageExists
      ),
      codes: v.stores.map((s) => s.store_code),
      storeCount: v.stores.length,
      have,
      of: totalItems,
      lack,
      bestLack,
      total: v.total,
      diffFromBest: isBest ? 0 : Math.round(v.total - bestTotal),
      isBest,
      isSelected,
      delivery,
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
    if (!sp || sp.in_stock === false || !(sp.price > 0)) continue;
    const times = historyCounts.get(prod.id) || 0;
    const ratio = sp.price / Math.max(shortfall, 1);
    const coversBonus = sp.price >= shortfall && sp.price <= shortfall * 1.65 ? 30 : 0;
    const nearBonus = Math.max(0, 20 - Math.abs(ratio - 1) * 18);
    const habitBonus = times > 0 ? 50 + Math.min(times, 10) * 5 : 0;
    const overspendPenalty = sp.price > shortfall * 2.5 ? 25 : 0;
    candidates.push({
      id: prod.id,
      name: prod.title || prod.name,
      price: sp.price,
      score: habitBonus + coversBonus + nearBonus - overspendPenalty,
    });
  }
  candidates.sort((a, b) => b.score - a.score || a.price - b.price);
  return candidates.slice(0, limit).map(({ id, name, price }) => ({ id, name, price }));
}
