// Считает те же корзины, что и tests/test_optimizer_parity.py, но оптимизатором
// клиента (src/optimizer.ts), и печатает результат в JSON. Нужен, чтобы две
// реализации одного экономического расчёта сверялись на общем наборе кейсов.
//
// Использование: node --import tsx tools/optimizer_parity.ts tests/fixtures/optimizer_parity_cases.json
import { readFileSync } from 'node:fs';

import { optimize } from '../src/optimizer.ts';
import type { BasketLine, Card, Offer, Store } from '../src/types.js';

interface CaseStore {
  id: number;
  code: string;
  name: string;
  delivery_fee: number;
  free_delivery_from: number;
  min_order: number;
}

interface CaseOffer {
  id: number;
  card_id: number;
  store_id: number;
  percent: number;
  cap_rub: number;
  min_check_rub: number;
}

interface CaseLine {
  product_id: number;
  name: string;
  title: string;
  unit: 'pcs' | 'kg';
  qty: number;
  prices: Record<string, number>;
  in_stock?: Record<string, boolean>;
  adjust?: Record<string, number>;
}

interface Case {
  name: string;
  baseline: number;
  penalty: number;
  top_n: number;
  max_stores: number;
  handover: Record<string, number>;
  stores: CaseStore[];
  offers: CaseOffer[];
  lines: CaseLine[];
}

const path = process.argv[2];
if (!path) {
  console.error('usage: node --import tsx tools/optimizer_parity.ts <cases.json>');
  process.exit(2);
}

const parsed = JSON.parse(readFileSync(path, 'utf8')) as { cases: Case[] };

const result = parsed.cases.map((item) => {
  const stores: Store[] = item.stores.map((s) => ({ ...s, connector_type: 'stub' }));
  const lines: BasketLine[] = item.lines.map((l) => ({
    product_id: l.product_id,
    name: l.name,
    title: l.title,
    unit: l.unit,
    qty: l.qty,
    prices: l.prices,
    in_stock: l.in_stock ?? {},
    notes: {},
    adjust: l.adjust ?? {},
  }));
  const offers = new Map<number, Offer[]>();
  for (const o of item.offers) {
    const list = offers.get(o.store_id) ?? [];
    list.push({
      id: o.id,
      card_id: o.card_id,
      store_id: o.store_id,
      percent: o.percent,
      cap_rub: o.cap_rub,
      min_check_rub: o.min_check_rub,
      valid_from: null,
      valid_to: null,
      requires_activation: false,
      activated: true,
      cap_used: 0,
    });
    offers.set(o.store_id, list);
  }
  const cards: Card[] = item.offers.map((o) => ({ id: o.card_id, bank: 'Банк', name: 'Карта' }));

  const variants = optimize({
    lines,
    stores,
    offers,
    cards,
    baseline: item.baseline,
    penalty: item.penalty,
    topN: item.top_n,
    maxStores: item.max_stores,
    handover: item.handover,
    baselineLines: null,
  });

  return {
    name: item.name,
    variants: variants.map((v) => ({
      stores: v.stores.map((b) => b.store_code),
      total: v.total,
      baseline: v.baseline,
      effort_total: v.effort_total,
      penalty: v.penalty,
      handover: v.handover,
      pack_extra: v.pack_extra,
      missing: v.missing_products,
      subtotals: v.stores.map((b) => b.subtotal),
      deliveries: v.stores.map((b) => b.delivery),
      discounts: v.stores.map((b) => b.discount),
      below_min_order: v.stores.map((b) => b.below_min_order),
    })),
  };
});

console.log(JSON.stringify(result));
