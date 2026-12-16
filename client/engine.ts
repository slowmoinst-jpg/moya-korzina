import { purchasedProducts, rankProducts } from '../src/shared/searchRank';
import {
  chooseBestVariant,
  handoverByStore,
  KIND_BY_STORE,
  optimize,
} from '../src/optimizer';
import {
  formatMeasure,
  humanDay,
  monthTitle,
  ORDERABLE_STORES,
  where,
  whom,
} from '../src/shared/format';
import type {
  Basket,
  BasketLine,
  Offer,
  Product,
  StoreBreakdown,
  StoreProductPrice,
  UnitType,
  Variant,
} from '../src/types';
import type {
  BoardPlace,
  ClientBoard,
  HabitItem,
  OrderEntry,
  SearchResultItem,
  WorkspaceSnapshot,
} from './types';

export function getActiveBasket(ws: WorkspaceSnapshot): Basket | null {
  if (!ws.baskets.length) return null;
  if (ws.lastBasketId !== null) {
    const found = ws.baskets.find((b) => b.id === ws.lastBasketId);
    if (found) return found;
  }
  return ws.baskets[0];
}

export interface BasketItemView {
  product_id: number;
  name: string;
  unit: UnitType;
  weight_g: number | null;
  qty: number;
  photo: string | null;
  preferredStore?: string | null;
}

export function computeBasketStamp(
  basketId: number | null,
  items: Array<{ product_id: number; qty: number }>,
  address: string | null
): string {
  if (basketId === null || !items.length) return '';
  const parts = items
    .map((it) => `${it.product_id}:${it.qty}`)
    .sort()
    .join(',');
  return `${basketId}|${parts}|${(address || '').trim().toLowerCase()}`;
}

export function getActiveBasketItems(ws: WorkspaceSnapshot, basketId: number | null): BasketItemView[] {
  if (basketId === null) return [];
  const raw = ws.basketItems[String(basketId)] || [];
  const byId = new Map(ws.products.map((p) => [p.id, p]));
  return raw.map((it) => {
    const prod = byId.get(it.product_id);
    return {
      product_id: it.product_id,
      name: prod?.title || prod?.name || 'Товар',
      preferredStore: it.preferred_store,
      unit: prod?.unit || 'pcs',
      weight_g: prod?.weight_g ?? null,
      qty: it.qty,
      photo: prod?.photo ?? null,
    };
  });
}

const PACK_SAME_TOLERANCE = 0.08;
const PORTION_CHAINS = new Set(['lenta']);
const SOLD_BY_WEIGHT_RE = /(?:весов|на\s+вес|развес|(?:^|\s)кг(?=$|[\s.,;)/]))/i;

export interface ComputedLinePrice {
  value: number;
  adjust: number;
  in_stock: boolean;
  note: string | null;
}

/**
 * Computes exact money cost (`value`) and comparison-only pack-size adjustment (`adjust`),
 * matching `app/service.py:line_price()` and `app/purchase.py:pieces()`.
 */
export function computeLinePrice(
  item: Pick<BasketItemView, 'unit' | 'weight_g' | 'qty'>,
  snap: StoreProductPrice,
  storeCode: string
): ComputedLinePrice | null {
  const price = Number(snap.price);
  const qty = Number(item.qty);
  if (!Number.isFinite(price) || price < 0 || !Number.isFinite(qty) || qty <= 0) {
    return null;
  }

  const perKg = snap.price_per_kg && Number.isFinite(snap.price_per_kg) ? Number(snap.price_per_kg) : null;
  const rate = perKg && perKg > 0 ? perKg : price;
  const shopUnit = String(snap.unit || '').toLowerCase();
  const packG = snap.weight_g && Number.isFinite(snap.weight_g) && snap.weight_g > 0 ? Number(snap.weight_g) : null;
  const refG = item.weight_g && Number.isFinite(item.weight_g) && item.weight_g > 0 ? Number(item.weight_g) : null;
  const weighed = item.unit === 'kg';

  const packed = Boolean(packG) && shopUnit !== 'kg';
  const shopByWeight = Boolean(perKg) || shopUnit === 'kg' || SOLD_BY_WEIGHT_RE.test(snap.raw_name || '');
  const byWeight = !packed && shopByWeight;
  const portion = byWeight && packG && PORTION_CHAINS.has(storeCode) ? packG : null;

  let value = 0;
  let adjust = 0;
  let note: string | null = null;

  if (weighed) {
    if (packed && packG) {
      const count = Math.max(1, Math.ceil((qty * 1000) / packG - 1e-9));
      value = count * price;
      if (Math.abs(count * packG - qty * 1000) > 1e-6) {
        note = `${count} уп. по ${Math.round(packG)} г (${Math.round(price)} ₽/уп.)`;
      }
    } else if (portion) {
      const count = Math.max(1, Math.ceil((qty * 1000) / portion - 1e-9));
      value = (count * rate * portion) / 1000;
      if (Math.abs(count * portion - qty * 1000) > 1e-6) {
        note = `порциями по ${Math.round(portion)} г: ${count} порц.`;
      }
    } else if (byWeight) {
      value = rate * qty;
    } else if (shopUnit === 'pcs') {
      return null;
    } else {
      value = price * qty;
    }
  } else {
    const count = Math.max(1, Math.ceil(qty - 1e-9));
    if (byWeight) {
      const grams = portion || refG;
      if (!grams) return null;
      value = ((rate * grams) / 1000) * count;
      note = `на вес: ${Math.round(rate)} ₽/кг, по ${Math.round(grams)} г`;
    } else {
      value = price * count;
      if (refG && packG && Math.abs(packG - refG) / refG > PACK_SAME_TOLERANCE) {
        adjust = price * (refG / packG - 1) * count;
        note = `фасовка ${Math.round(packG)} г вместо ${Math.round(refG)} г`;
      }
    }
  }

  return {
    value: Math.round(value * 100) / 100,
    adjust: Math.round(adjust * 100) / 100,
    in_stock: Boolean(snap.in_stock),
    note,
  };
}

export function buildBoardClient(
  ws: WorkspaceSnapshot,
  basketId: number | null,
  pickedIndex: number | null
): ClientBoard {
  const now = new Date();
  const when = `${String(now.getHours()).padStart(2, '0')}:${String(now.getMinutes()).padStart(2, '0')}`;

  if (basketId === null) {
    return {
      places: [],
      morePlaces: [],
      allVariants: [],
      chosenVariant: null,
      bestIndex: 0,
      onIndex: 0,
      baseline: 0,
      positions: 0,
      pricesByPid: {},
      when,
    };
  }

  const items = getActiveBasketItems(ws, basketId);
  if (!items.length) {
    return {
      places: [],
      morePlaces: [],
      allVariants: [],
      chosenVariant: null,
      bestIndex: 0,
      onIndex: 0,
      baseline: 0,
      positions: 0,
      pricesByPid: {},
      when,
    };
  }

  const receiptPriceByProduct = new Map<number, number>();
  for (const row of ws.history) {
    if (row.product_id && row.unit_price > 0 && !receiptPriceByProduct.has(row.product_id)) {
      receiptPriceByProduct.set(row.product_id, row.unit_price);
    }
  }

  const lines: BasketLine[] = [];
  const baselineLines: Record<number, number> = {};
  let baseline = 0;

  for (const item of items) {
    const storePrices = ws.prices[String(item.product_id)] || {};
    const prices: Record<string, number> = {};
    const inStock: Record<string, boolean> = {};
    const notes: Record<string, string | null> = {};
    const adjust: Record<string, number> = {};

    for (const [code, snap] of Object.entries(storePrices)) {
      if (item.preferredStore && item.preferredStore !== code) continue;
      const computed = computeLinePrice(item, snap, code);
      if (!computed) continue;
      prices[code] = computed.value;
      inStock[code] = computed.in_stock;
      notes[code] = computed.note;
      adjust[code] = computed.adjust;
    }

    const rPrice = receiptPriceByProduct.get(item.product_id);
    let baseItem = 0;
    if (rPrice !== undefined) {
      baseItem = Math.round(rPrice * item.qty * 100) / 100;
    } else {
      const vals = Object.values(prices);
      baseItem = vals.length
        ? Math.round((vals.reduce((a, b) => a + b, 0) / vals.length) * 100) / 100
        : 0;
    }
    baselineLines[item.product_id] = baseItem;
    baseline += baseItem;

    lines.push({
      product_id: item.product_id,
      name: item.name,
      title: item.name,
      unit: item.unit,
      qty: item.qty,
      prices,
      in_stock: inStock,
      notes,
      adjust,
    });
  }

  baseline = Math.round(baseline * 100) / 100;
  const positions = lines.length;

  const offersMap = new Map<number, Offer[]>();
  for (const o of ws.offers) {
    const arr = offersMap.get(o.store_id) || [];
    arr.push(o);
    offersMap.set(o.store_id, arr);
  }
  const handover = handoverByStore();

  const applyBonuses = ws.applyBonuses !== false;
  const variants = optimize({
    lines,
    stores: ws.stores,
    offers: offersMap,
    cards: ws.cards,
    baseline,
    topN: Math.max(3, ws.stores.length ** 2),
    maxStores: 2,
    handover,
    baselineLines,
    storeQuotes: ws.storeQuotes ?? null,
    storePerks: ws.storePerks ?? null,
    applyBonuses,
  });

  const singles = optimize({
    lines,
    stores: ws.stores,
    offers: offersMap,
    cards: ws.cards,
    baseline,
    topN: ws.stores.length,
    maxStores: 1,
    handover,
    baselineLines,
    storeQuotes: ws.storeQuotes ?? null,
    storePerks: ws.storePerks ?? null,
    applyBonuses,
  });

  const seen = new Set(variants.map((v) => v.stores.map((s) => s.store_code).sort().join('+')));
  const every: Variant[] = [...variants];
  for (const s of singles) {
    const key = s.stores.map((x) => x.store_code).sort().join('+');
    if (seen.has(key) || s.missing_products.length >= positions) continue;
    seen.add(key);
    every.push(s);
  }
  // Sort variants by completeness (fewest missing items first), then deliverability, then actual total price
  every.sort((a, b) => {
    if (a.missing_products.length !== b.missing_products.length) {
      return a.missing_products.length - b.missing_products.length;
    }
    const aMin = a.stores.filter((s) => s.below_min_order).length;
    const bMin = b.stores.filter((s) => s.below_min_order).length;
    if (aMin !== bMin) return aMin - bMin;
    return a.total - b.total;
  });

  if (!every.length) {
    return {
      places: [],
      morePlaces: [],
      allVariants: [],
      chosenVariant: null,
      bestIndex: 0,
      onIndex: 0,
      baseline,
      positions,
      pricesByPid: {},
      when,
    };
  }

  const { best } = chooseBestVariant(variants.length ? variants : every, null);
  const bestIndex = Math.max(0, every.indexOf(best));
  const onIndex =
    pickedIndex !== null && pickedIndex >= 0 && pickedIndex < every.length
      ? pickedIndex
      : bestIndex;

  const minOrderByCode = new Map(ws.stores.map((s) => [s.code, s.min_order || 0]));

  const rawPlaces: BoardPlace[] = every.map((variant, n) => {
    const lack = variant.missing_products.length;
    const minOrderShortfall = Math.round(
      variant.stores.reduce((acc, s) => {
        if (!s.below_min_order) return acc;
        const minOrder = s.min_order_effective ?? minOrderByCode.get(s.store_code) ?? 0;
        return acc + Math.max(0, minOrder - s.subtotal);
      }, 0) * 100
    ) / 100;
    return {
      n,
      title: variant.title,
      total: variant.total,
      codes: variant.stores.map((s) => s.store_code),
      counts: variant.stores.map((s) => [s.store_code, s.lines.length]),
      lack,
      of: positions,
      full: lack === 0,
      best: n === bestIndex,
      on: n === onIndex,
      rank: 0,
      diff: 0,
      minOrderShortfall,
    };
  });

  const fewest = Math.min(...rawPlaces.map((p) => p.lack));
  const hasDeliverable = rawPlaces.some((p) => p.minOrderShortfall === 0);
  // Only defer strictly inferior *incomplete* variants (fewer items AND more expensive than a fuller option)
  const strictlyInferiorIncomplete = (p: BoardPlace) =>
    p.lack > fewest &&
    rawPlaces.some((q) => q !== p && q.lack < p.lack && q.minOrderShortfall === 0 && q.total <= p.total);

  const primaryRaw = rawPlaces.filter(
    (p) =>
      p.on ||
      p.best ||
      ((!hasDeliverable || p.minOrderShortfall === 0) &&
        p.lack <= fewest + 2 &&
        !strictlyInferiorIncomplete(p))
  );
  const secondaryRaw = rawPlaces.filter((p) => !primaryRaw.includes(p));

  const bestPlace = primaryRaw.find((p) => p.best) || null;
  const onPlace = primaryRaw.find((p) => p.on) || null;
  const orderedShown: BoardPlace[] = [];
  if (bestPlace) orderedShown.push(bestPlace);
  if (onPlace && onPlace !== bestPlace) orderedShown.push(onPlace);
  for (const p of primaryRaw) {
    if (!orderedShown.includes(p)) orderedShown.push(p);
  }

  const places = orderedShown.slice(0, 3);
  const morePlaces = [...orderedShown.slice(3), ...secondaryRaw];
  const bestTotal = bestPlace ? bestPlace.total : 0;

  let rank = 1;
  for (const p of places) {
    p.rank = rank++;
    p.diff = p.best ? 0 : Math.round(p.total - bestTotal);
  }
  for (const p of morePlaces) {
    p.rank = rank++;
    p.diff = Math.round(p.total - bestTotal);
  }

  const pricesByPid: Record<number, number> = {};
  const bestVar = every[bestIndex];
  if (bestVar) {
    for (const s of bestVar.stores) {
      for (const ln of s.lines) {
        pricesByPid[ln.product_id] = ln.price;
      }
    }
  }

  return {
    places,
    morePlaces,
    allVariants: every,
    chosenVariant: every[onIndex] || null,
    bestIndex,
    onIndex,
    baseline,
    positions,
    pricesByPid,
    when,
  };
}

export function getHabitsClient(
  ws: WorkspaceSnapshot,
  basketId: number | null,
  limit = 10
): HabitItem[] {
  const inBasket = new Set(
    basketId !== null ? (ws.basketItems[String(basketId)] || []).map((i) => i.product_id) : []
  );
  const byId = new Map(ws.products.map((p) => [p.id, p]));
  const byProd = new Map<number, { days: Map<string, number>; prod: Product }>();
  for (const row of ws.history) {
    // The server validates the receipt's chain and excludes non-purchase lines.
    if (!row.recommendable || !row.product_id) continue;
    const prod = byId.get(row.product_id);
    if (!prod) continue;
    let entry = byProd.get(row.product_id);
    if (!entry) {
      entry = { days: new Map(), prod };
      byProd.set(row.product_id, entry);
    }
    entry.days.set(row.date, (entry.days.get(row.date) || 0) + row.qty);
  }

  const todayMs = Date.now();
  const due: Array<HabitItem & { overdue: number }> = [];
  const regs: HabitItem[] = [];

  for (const [pid, entry] of byProd.entries()) {
    if (inBasket.has(pid)) continue;
    const dates = [...entry.days.keys()].sort();
    const times = dates.length;
    const lastMs = Date.parse(dates[dates.length - 1]);
    const since = Math.max(0, Math.floor((todayMs - lastMs) / 86400_000));
    const qtys = [...entry.days.values()].sort((a, b) => a - b);
    const qty = qtys[Math.floor(qtys.length / 2)] || 1;
    let cycle = 7;
    if (dates.length >= 2) {
      const firstMs = Date.parse(dates[0]);
      cycle = Math.max(1, Math.round((lastMs - firstMs) / 86400_000 / (dates.length - 1)));
    }
    if (times >= 2 && since >= cycle) {
      due.push({
        pid,
        name: entry.prod.name,
        unit: entry.prod.unit,
        why: 'пора докупить',
        qty,
        photo: entry.prod.photo ?? null,
        times,
        cycle,
        since,
        overdue: since / cycle,
      });
    } else if (times >= 1) {
      regs.push({
        pid,
        name: entry.prod.name,
        unit: entry.prod.unit,
        why: 'часто берёте',
        qty,
        photo: entry.prod.photo ?? null,
        times,
        cycle,
        since,
      });
    }
  }

  due.sort((a, b) => b.overdue - a.overdue);
  regs.sort((a, b) => b.times - a.times);

  return [...due, ...regs].slice(0, Math.max(0, limit));
}

export function buildOrdersClient(ws: WorkspaceSnapshot): OrderEntry[] {
  const sources = new Map(ws.receipts.map((r) => [r.key, r.source]));
  const byId = new Map(ws.products.map((p) => [p.id, p]));
  const map = new Map<string, OrderEntry>();

  for (const row of ws.history) {
    if (!ORDERABLE_STORES.has(row.store_code)) continue;
    const key = row.receipt_key || `${row.date}|${row.store_code}`;
    let order = map.get(key);
    if (!order) {
      const src = sources.get(row.receipt_key) || '';
      order = {
        key,
        date: row.date,
        day: humanDay(row.date),
        store_code: row.store_code,
        store_name: row.store_name,
        source: ['lkdr', 'fns', 'cabinet'].includes(src.toLowerCase())
          ? 'Чек из ФНС'
          : 'Чек добавлен вручную',
        total: 0,
        lines: [],
      };
      map.set(key, order);
    }
    const prod = row.product_id ? byId.get(row.product_id) : undefined;
    order.lines.push({
      product_id: row.product_id,
      repeatable: row.recommendable === true,
      name: prod?.name || row.raw_name,
      qty: row.qty,
      total: row.total,
      photo: prod?.photo ?? null,
    });
    order.total = Math.round((order.total + row.total) * 100) / 100;
  }

  return [...map.values()].sort((a, b) => b.date.localeCompare(a.date));
}

export function groupOrdersByMonth(orders: OrderEntry[]): Array<[string, OrderEntry[]]> {
  const groups: Array<[string, OrderEntry[]]> = [];
  for (const o of orders) {
    const title = monthTitle(o.date);
    if (!groups.length || groups[groups.length - 1][0] !== title) {
      groups.push([title, []]);
    }
    groups[groups.length - 1][1].push(o);
  }
  return groups;
}

export function localSearchProducts(ws: WorkspaceSnapshot, query: string, limit = 25): SearchResultItem[] {
  const normalize = (s: string) => s.toLowerCase().replace(/яйц[ао](?![а-яё])/gu, 'яйца').replace(/(?:с|c)([012])(?!\d)/gu, 'с$1').replace(/(\d+)\s*шт/gu, '$1 шт');
  const q = normalize(query.trim());
  if (q.length < 2) return [];
  const tokens = q.split(/\s+/).filter(Boolean);
  const connected = Object.entries(ws.connections || {})
    .filter(([, conn]) => Boolean(conn?.connected))
    .map(([code]) => code);
  const out: SearchResultItem[] = [];
  for (const p of ws.products) {
    if (!p.active) continue;
    const hay = normalize(`${p.title || ''} ${p.name} ${p.brand || ''}`);
    if (!tokens.every((t) => hay.includes(t)) && normalize(p.category || '') !== q) continue;
    const rawPrices = ws.prices[String(p.id)] || {};
    const prices = connected.length > 0
      ? Object.fromEntries(Object.entries(rawPrices).filter(([code]) => connected.includes(code)))
      : rawPrices;
    const chainsCount = Object.values(prices).filter(p => p.in_stock && p.price > 0).length;
    if (connected.length > 0 && Object.keys(rawPrices).length > 0 && chainsCount === 0) continue;
    const parts: string[] = [formatMeasure(p.weight_g, p.unit, p.name)];
    if (p.brand) parts.push(p.brand);
    if (chainsCount > 0) parts.push(`в ${chainsCount} ${chainsCount === 1 ? 'сети' : 'сетях'}`);
    out.push({
      product: p,
      prices,
      chainsCount,
      small: parts.join(' · '),
    });
  }
  return rankProducts(out, purchasedProducts(ws.history), undefined, query).slice(0, limit);
}

export interface StorePartMeta {
  code: string;
  name: string;
  where: string;
  whom: string;
  total: number;
  count: number;
  byLink: boolean;
  thumbs: Array<{ name: string; photo: string | null }>;
  more: number;
  needsLogin: boolean;
  again: boolean;
  breakdown: StoreBreakdown;
}

export function buildStorePartMeta(
  ws: WorkspaceSnapshot,
  breakdown: StoreBreakdown,
  productsById?: Map<number, Product>
): StorePartMeta {
  const byId = productsById || new Map(ws.products.map((p) => [p.id, p]));
  const code = breakdown.store_code;
  const kind = KIND_BY_STORE[code] || 'list';
  const byLink = kind === 'link';
  const conn = ws.connections[code];
  const needsLogin = byLink ? false : !(conn && conn.connected);
  const again = Boolean(conn && conn.again);
  const thumbs = breakdown.lines.slice(0, 5).map((ln) => ({
    name: ln.product_name,
    photo: byId.get(ln.product_id)?.photo ?? null,
  }));

  return {
    code,
    name: breakdown.store_name,
    where: where(code, breakdown.store_name),
    whom: whom(code, breakdown.store_name),
    total: breakdown.total,
    count: breakdown.lines.length,
    byLink,
    thumbs,
    more: Math.max(0, breakdown.lines.length - 5),
    needsLogin,
    again,
    breakdown,
  };
}

export function computeSingleStoreTotals(
  ws: WorkspaceSnapshot,
  basketId: number | null
): Record<string, number> {
  if (basketId === null) return {};
  const items = getActiveBasketItems(ws, basketId);
  const totals: Record<string, number> = {};
  for (const it of items) {
    const pMap = ws.prices[String(it.product_id)] || {};
    for (const [code, snap] of Object.entries(pMap)) {
      if (!snap.in_stock) continue;
      const computed = computeLinePrice(it, snap, code);
      if (!computed) continue;
      totals[code] = Math.round(((totals[code] || 0) + computed.value) * 100) / 100;
    }
  }
  return totals;
}
