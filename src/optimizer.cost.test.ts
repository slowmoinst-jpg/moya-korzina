import test from 'node:test';
import assert from 'node:assert/strict';
import { optimize, storeTotal } from './optimizer.js';
import type { BasketLine, Store, StoreCartQuote, StorePerk } from './types.js';

const stores: Store[] = [
  { id: 1, code: 'a', name: 'A', delivery_fee: 200, free_delivery_from: 1000, min_order: 0, connector_type: 'test' },
  { id: 2, code: 'b', name: 'B', delivery_fee: 0, free_delivery_from: 0, min_order: 0, connector_type: 'test' },
];
const line = (id: number, prices: Record<string, number>): BasketLine => ({
  product_id: id, name: String(id), title: String(id), unit: 'pcs', qty: 1,
  prices, in_stock: {}, notes: {}, adjust: {},
});
const perk: StorePerk = { store_code: 'a', promo_label: 'Купон', promo_percent: 0,
  promo_rub: 200, bonus_balance: 0, bonus_max_pct: 0 };
const quote: StoreCartQuote = { store_code: 'a', status: 'ready', stamp: 'current', updated_at: null,
  address: 'Москва', available_count: 2, total_count: 2, missing_names: [], goods_total: 1000,
  delivery_fee: 0, service_fee: 30, promo_discount: 100, promo_label: null,
  bonus_balance: 0, bonus_max_use: 0, store_total: 930, totals_usable: true, source: 'network', note: null };

test('порог доставки одинаков в переборе и в итоговом чеке', () => {
  const result = optimize({ lines: [line(1, {a: 600}), line(2, {a: 400, b: 400}), line(3, {b: 300})],
    stores, offers: new Map(), cards: [], baseline: 0, handover: {}, penalty: 0,
    storePerks: {a: perk}, topN: 10 });
  const split = result.find(v => v.stores.length === 2)!;
  assert.deepEqual(split.stores.map(s => [s.store_code, s.subtotal, s.delivery, s.total]),
    [['a', 1000, 0, 800], ['b', 300, 0, 300]]);
  assert.equal(split.total, 1100);
});

test('смета целой корзины не переносится на часть заказа и на другую корзину', () => {
  const common = { lines: [line(1, {a: 600, b: 400}), line(2, {a: 400, b: 600})],
    stores, offers: new Map(), cards: [], baseline: 0, handover: {}, penalty: 0,
    storeQuotes: {a: quote}, topN: 10 };
  const current = optimize({...common, basketStamp: 'current'});
  const single = current.find(v => v.stores.length === 1 && v.stores[0].store_code === 'a')!;
  assert.equal(single.total, 930);
  assert.equal(single.stores[0].live_verified, true);
  const split = current.find(v => v.stores.length === 2)!;
  assert.equal(split.total, 1000); // A 400 + 200 доставка + B 400
  assert.equal(split.stores[0].live_verified, false);
  const stale = optimize({...common, basketStamp: 'different'});
  assert.equal(stale.find(v => v.stores.length === 1 && v.stores[0].store_code === 'a')!.total, 1000);
  assert.equal(stale.find(v => v.stores.length === 1 && v.stores[0].store_code === 'a')!.stores[0].live_verified, false);
  const partial = optimize({...common, storeQuotes: {a: {...quote, available_count: 1, missing_names: ['2']}}, basketStamp: 'current'});
  assert.equal(partial.find(v => v.stores.length === 1 && v.stores[0].store_code === 'a')!.total, 1000);
  const unsafe = optimize({...common, storeQuotes: {a: {...quote, totals_usable: false}}, basketStamp: 'current'});
  assert.equal(unsafe.find(v => v.stores.length === 1 && v.stores[0].store_code === 'a')!.total, 1000);
});

test('купон, ограничение бонусов и лимит кэшбэка считаются по копейкам', () => {
  const offers = new Map([[1, [
    { id: 1, card_id: 1, store_id: 1, percent: 10, cap_rub: 100, cap_used: 49.99,
      min_check_rub: 0, valid_from: null, valid_to: null, requires_activation: false, activated: true },
    { id: 2, card_id: 2, store_id: 1, percent: 50, cap_rub: 1000, cap_used: 0,
      min_check_rub: 0, valid_from: null, valid_to: null, requires_activation: true, activated: false },
  ]]]);
  const input = { lines: [line(1, {a: 500.01}), line(2, {a: 500})], stores: [stores[0]], offers,
    cards: [{id: 1, bank: 'Банк', name: 'Карта'}], baseline: 0, handover: {},
    storePerks: {a: {...perk, promo_percent: 5, promo_rub: 20, bonus_balance: 400, bonus_max_pct: 30}} };
  const withBonus = optimize(input)[0].stores[0];
  assert.deepEqual([withBonus.subtotal, withBonus.delivery, withBonus.promo_discount,
    withBonus.bonus_applied, withBonus.discount, withBonus.total], [1000.01, 0, 70, 279, 50.01, 601]);
  assert.equal(Math.round(withBonus.lines.reduce((a, l) => a + l.discount, 0) * 100), 5001);
  const withoutBonus = optimize({...input, applyBonuses: false})[0].stores[0];
  assert.equal(withoutBonus.total, 880);
  assert.equal(withoutBonus.bonus_applied, 0);
});

test('промежуточный итог магазина передаётся только вместе с проверенной суммой', () => {
  const q = { ...quote, store_total: 1029, delivery_fee: 99, cart_subtotal: 930 };
  const part = (report: StoreCartQuote) => optimize({ lines: [line(1, {a: 600}), line(2, {a: 400})],
    stores: [stores[0]], offers: new Map(), cards: [], baseline: 0, handover: {},
    storeQuotes: {a: report}, basketStamp: 'current' })[0].stores[0];
  assert.equal(part(q).cart_subtotal, 930);
  assert.equal(part({ ...q, stamp: 'old' }).cart_subtotal, null);
  assert.equal(part({ ...q, totals_usable: false }).cart_subtotal, null);
  assert.equal(part({ ...q, cart_subtotal: undefined }).cart_subtotal, null);
});

test('проверенный итог сети не реконструируется и отделён от будущего кэшбэка', () => {
  const q = {...quote, goods_total: null, delivery_fee: null, service_fee: 0, promo_discount: 0,
    store_total: 900, bonus_balance: 100};
  const offers = new Map([[1, [{id: 1, card_id: 1, store_id: 1, percent: 5.5, cap_rub: 30,
    cap_used: 0, min_check_rub: 0, valid_from: null, valid_to: null,
    requires_activation: false, activated: true}]]]);
  const result = optimize({lines: [line(1, {a: 600}), line(2, {a: 400})], stores: [stores[0]],
    offers, cards: [{id: 1, bank: 'Банк', name: 'Карта'}], baseline: 0, handover: {},
    storeQuotes: {a: q}, basketStamp: 'current'})[0].stores[0];
  assert.equal(result.network_total, 900);
  assert.equal(result.delivery_known, false);
  assert.equal(result.discount, 30);
  assert.equal(result.total, 870);
  assert.equal(result.total + result.discount, 900);
  assert.equal(result.bonus_applied, 0);
  assert.match(result.card_name!, /5,5%/);
});

test('кэшбэк и минимальный чек учитывают реальную стоимость товаров из итога сети', () => {
  const offers = new Map([[1, [
    {id: 1, card_id: 1, store_id: 1, percent: 50, cap_rub: 1000, cap_used: 0,
      min_check_rub: 901, valid_from: null, valid_to: null, requires_activation: false, activated: true},
    {id: 2, card_id: 2, store_id: 1, percent: 10, cap_rub: 1000, cap_used: 0,
      min_check_rub: 900, valid_from: null, valid_to: null, requires_activation: false, activated: true},
    {id: 3, card_id: 3, store_id: 1, percent: 7, cap_rub: 1000, cap_used: 0,
      min_check_rub: 0, valid_from: null, valid_to: null, requires_activation: false, activated: true},
  ]]]);
  const input = {lines: [line(1, {a: 600}), line(2, {a: 400})], stores: [stores[0]], offers,
    cards: [{id: 1, bank: 'Банк', name: '50%'}, {id: 2, bank: 'Банк', name: '10%'},
      {id: 3, bank: 'Банк', name: '7%'}], baseline: 0, handover: {}, basketStamp: 'current'};
  const exact = optimize({...input, storeQuotes: {a: quote}})[0].stores[0];
  assert.deepEqual([exact.network_total, exact.discount, exact.total, exact.card_id], [930, 90, 840, 2]);
  assert.equal(exact.promo_discount, 0); // 100 ₽ уже учтены сетью в 930 ₽
  const below = optimize({...input, storeQuotes: {a: {...quote, store_total: 929.99}}})[0].stores[0];
  assert.deepEqual([below.discount, below.total, below.card_id], [63, 866.99, 3]);
  const withDelivery = optimize({...input, storeQuotes: {a: {...quote, store_total: 1030, delivery_fee: 100}}})[0].stores[0];
  assert.deepEqual([withDelivery.discount, withDelivery.total, withDelivery.card_id], [90, 940, 2]);
  const highTotal = optimize({...input, storeQuotes: {a: {...quote, store_total: 1200}}})[0].stores[0];
  assert.deepEqual([highTotal.discount, highTotal.total, highTotal.card_id], [500, 700, 1]);
  const withoutQuote = optimize(input)[0].stores[0];
  assert.deepEqual([withoutQuote.discount, withoutQuote.total, withoutQuote.card_id], [500, 500, 1]);
});

test('половина копейки кэшбэка округляется вверх', () => {
  const o = { id: 1, card_id: 1, store_id: 1, percent: 5, cap_rub: 100, cap_used: 0,
    min_check_rub: 0, valid_from: null, valid_to: null, requires_activation: false, activated: true };
  const free = {...stores[0], delivery_fee: 0, free_delivery_from: 0};
  assert.deepEqual(storeTotal(53.5, free, o), [0, 2.68, 50.82]);
  assert.deepEqual(storeTotal(201.5, free, o), [0, 10.08, 191.42]);
});

test('нулевой лимит списания бонусов не подменяется половиной суммы', () => {
  const result = optimize({ lines: [line(1, {b: 300})], stores, offers: new Map(), cards: [],
    baseline: 0, handover: {}, penalty: 0, applyBonuses: true, storePerks: {
      b: { ...perk, store_code: 'b', promo_rub: 0, bonus_balance: 100, bonus_max_pct: 0 }
    } });
  assert.equal(result[0].total, 300);
  assert.equal(result[0].stores[0].bonus_applied, 0);
});
