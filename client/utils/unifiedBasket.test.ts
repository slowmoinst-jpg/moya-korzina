import test from 'node:test';
import assert from 'node:assert/strict';
import {
  buildVariantOptions,
  getStoreThresholdInfo,
  pluralGoods,
  pluralGoodsGenitive,
  pluralOrders,
} from './unifiedBasket';
import type { ClientBoard } from '../types';
import type { Store, StoreBreakdown, Variant } from '../../src/types';

test('Russian pluralization uses товар/товара/товаров cleanly', () => {
  assert.equal(pluralGoods(1), '1 товар');
  assert.equal(pluralGoods(2), '2 товара');
  assert.equal(pluralGoods(5), '5 товаров');
  assert.equal(pluralGoods(11), '11 товаров');
  assert.equal(pluralGoods(21), '21 товар');

  assert.equal(pluralGoodsGenitive(1), '1 товара');
  assert.equal(pluralGoodsGenitive(2), '2 товаров');
  assert.equal(pluralGoodsGenitive(11), '11 товаров');
  assert.equal(pluralGoodsGenitive(21), '21 товара');

  assert.equal(pluralOrders(1), '1 заказ');
  assert.equal(pluralOrders(2), '2 заказа');
  assert.equal(pluralOrders(5), '5 заказов');
});

test('buildVariantOptions aggregates delivery, discounts, cashback, segments, and min-order shortfalls', () => {
  const stores = new Map<string, Store>([
    [
      'magnit',
      { id: 1, code: 'magnit', name: 'Магнит', delivery_fee: 0, free_delivery_from: 1000, min_order: 500, connector_type: 'phone' },
    ],
    [
      'pyaterochka',
      { id: 2, code: 'pyaterochka', name: 'Пятёрочка', delivery_fee: 99, free_delivery_from: 1500, min_order: 500, connector_type: 'phone' },
    ],
  ]);

  const sbMagnit: StoreBreakdown = {
    store_code: 'magnit',
    store_name: 'Магнит',
    subtotal: 1000,
    delivery: 0,
    service_fee: 0,
    promo_discount: 50,
    promo_label: 'Акция',
    bonus_applied: 30,
    bonus_available: 30,
    discount: 45,
    total: 875,
    card_id: 1,
    card_name: 'Тинькофф',
    offer_id: 1,
    lines: [],
    below_min_order: false,
    address_checked: 'Москва',
    live_verified: true,
  };

  const sbPyat: StoreBreakdown = {
    store_code: 'pyaterochka',
    store_name: 'Пятёрочка',
    subtotal: 600,
    delivery: 99,
    service_fee: 19,
    promo_discount: 0,
    promo_label: null,
    bonus_applied: 0,
    bonus_available: 0,
    discount: 10,
    total: 708,
    card_id: null,
    card_name: null,
    offer_id: null,
    lines: [],
    below_min_order: false,
    address_checked: null,
    live_verified: false,
  };

  const vSplit: Variant = {
    stores: [sbMagnit, sbPyat],
    total: 1583,
    baseline: 1700,
    penalty: 0,
    handover: 0,
    pack_extra: 0,
    missing_products: [],
    savings_rub: 117,
    savings_pct: 6.9,
    title: 'Магнит + Пятёрочка',
    effort_total: 1583,
  };

  const vSingleMissing: Variant = {
    stores: [{ ...sbPyat, subtotal: 400, total: 499, below_min_order: true }],
    total: 499,
    baseline: 1700,
    penalty: 0,
    handover: 0,
    pack_extra: 0,
    missing_products: ['Сыр', 'Масло'],
    savings_rub: 0,
    savings_pct: 0,
    title: 'Пятёрочка',
    effort_total: 900,
  };

  const board: ClientBoard = {
    places: [
      { n: 0, title: vSplit.title, total: 1583, codes: ['magnit', 'pyaterochka'], counts: [['magnit', 3], ['pyaterochka', 2]], lack: 0, of: 5, full: true, best: true, on: true, rank: 1, diff: 0, minOrderShortfall: 0 },
      { n: 1, title: vSingleMissing.title, total: 499, codes: ['pyaterochka'], counts: [['pyaterochka', 3]], lack: 2, of: 5, full: false, best: false, on: false, rank: 2, diff: -1084, minOrderShortfall: 100 },
    ],
    morePlaces: [],
    allVariants: [vSplit, vSingleMissing],
    chosenVariant: vSplit,
    bestIndex: 0,
    onIndex: 0,
    baseline: 1700,
    positions: 5,
    pricesByPid: {},
    when: '12:00',
  };

  const opts = buildVariantOptions(board, 5, stores);
  assert.equal(opts.length, 2);

  assert.equal(opts[0].isBest, true);
  assert.equal(opts[0].have, 5);
  assert.equal(opts[0].delivery, 118); // 99 + 19 service_fee
  assert.equal(opts[0].savingsTotal, 80); // 50 promo + 30 bonus
  assert.equal(opts[0].cashback, 55); // 45 + 10
  assert.equal(opts[0].segments.length, 2);

  assert.equal(opts[1].have, 3);
  assert.equal(opts[1].lack, 2);
  assert.equal(opts[1].minOrderShortfall, 100);
});

test('getStoreThresholdInfo prioritizes min_order over free_delivery_from', () => {
  const store: Store = {
    id: 1,
    code: 'pyaterochka',
    name: 'Пятёрочка',
    delivery_fee: 99,
    free_delivery_from: 1500,
    min_order: 600,
    connector_type: 'phone',
  };

  const belowMin = getStoreThresholdInfo(
    {
      store_code: 'pyaterochka',
      store_name: 'Пятёрочка',
      subtotal: 450,
      delivery: 99,
      service_fee: 0,
      promo_discount: 0,
      promo_label: null,
      bonus_applied: 0,
      bonus_available: 0,
      discount: 0,
      total: 549,
      card_id: null,
      card_name: null,
      offer_id: null,
      lines: [],
      below_min_order: true,
      address_checked: null,
      live_verified: false,
    },
    store
  );
  assert.equal(belowMin?.type, 'min');
  assert.equal(belowMin?.shortfall, 150);

  const belowFree = getStoreThresholdInfo(
    {
      store_code: 'pyaterochka',
      store_name: 'Пятёрочка',
      subtotal: 1000,
      delivery: 99,
      service_fee: 0,
      promo_discount: 0,
      promo_label: null,
      bonus_applied: 0,
      bonus_available: 0,
      discount: 0,
      total: 1099,
      card_id: null,
      card_name: null,
      offer_id: null,
      lines: [],
      below_min_order: false,
      address_checked: null,
      live_verified: false,
    },
    store
  );
  assert.equal(belowFree?.type, 'free');
  assert.equal(belowFree?.shortfall, 500);
});
