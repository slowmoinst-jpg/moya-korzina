import test from 'node:test';
import assert from 'node:assert/strict';
import { buildBoardClient } from './engine';
import type { WorkspaceSnapshot } from './types';

test('buildBoardClient demotes below-min-order variants out of Top-3 when deliverable options exist', () => {
  const ws = {
    phone: '+79000000000',
    phoneLabel: '+7 900',
    isDemo: true,
    address: 'Москва',
    point: [55.75, 37.61],
    stores: [
      { id: 1, code: 'magnit', name: 'Магнит', delivery_fee: 0, free_delivery_from: 0, min_order: 500, connector_type: 'phone' },
      { id: 2, code: 'dixy', name: 'Дикси', delivery_fee: 0, free_delivery_from: 0, min_order: 300, connector_type: 'phone' },
      { id: 3, code: 'metro', name: 'METRO', delivery_fee: 0, free_delivery_from: 0, min_order: 1500, connector_type: 'phone' },
      { id: 4, code: 'perekrestok', name: 'Перекрёсток', delivery_fee: 0, free_delivery_from: 0, min_order: 500, connector_type: 'phone' },
    ],
    products: [
      { id: 1, name: 'Молоко 1л', brand: null, weight_g: 1000, unit: 'pcs', category: 'Молоко', active: true },
      { id: 2, name: 'Сыр 200г', brand: null, weight_g: 200, unit: 'pcs', category: 'Сыр', active: true },
    ],
    nextProductId: 3,
    prices: {
      '1': {
        magnit: { store_code: 'magnit', sku: '1', raw_name: 'Молоко', price: 600, unit: 'pcs', weight_g: 1000, price_per_kg: null, in_stock: true, fetched_at: '2026-11-27T10:00:00Z', source: 'live' },
        perekrestok: { store_code: 'perekrestok', sku: '1', raw_name: 'Молоко', price: 650, unit: 'pcs', weight_g: 1000, price_per_kg: null, in_stock: true, fetched_at: '2026-11-27T10:00:00Z', source: 'live' },
      },
      '2': {
        dixy: { store_code: 'dixy', sku: '2', raw_name: 'Сыр', price: 450, unit: 'pcs', weight_g: 200, price_per_kg: null, in_stock: true, fetched_at: '2026-11-27T10:00:00Z', source: 'live' },
        metro: { store_code: 'metro', sku: '2', raw_name: 'Сыр', price: 350, unit: 'pcs', weight_g: 200, price_per_kg: null, in_stock: true, fetched_at: '2026-11-27T10:00:00Z', source: 'live' },
        perekrestok: { store_code: 'perekrestok', sku: '2', raw_name: 'Сыр', price: 500, unit: 'pcs', weight_g: 200, price_per_kg: null, in_stock: true, fetched_at: '2026-11-27T10:00:00Z', source: 'live' },
      },
    },
    cards: [],
    offers: [],
    baskets: [{ id: 1, name: 'Корзина', created_at: '2026-11-27', source: 'manual' }],
    nextBasketId: 2,
    basketItems: {
      '1': [
        { basket_id: 1, product_id: 1, qty: 1 },
        { basket_id: 1, product_id: 2, qty: 1 },
      ],
    },
    history: [],
    receipts: [],
    connections: {},
    lastBasketId: 1,
    repeated: null,
    fnsConnected: false,
    fnsPhone: null,
    fnsSyncedAt: null,
    syncedAt: '2026-11-27T10:00:00Z',
  } as unknown as WorkspaceSnapshot;

  const board = buildBoardClient(ws, 1, null);
  assert.ok(board.places.length >= 2);
  // Top-3 must not include the unorderable METRO combo (shortfall 1150 ₽) when deliverable options exist
  assert.equal(board.places.some((p) => p.codes.includes('metro')), false);
  const metroVariant = board.morePlaces.find((p) => p.codes.includes('metro'));
  assert.ok(metroVariant, 'METRO combo should still be accessible under morePlaces');
  assert.equal(metroVariant.minOrderShortfall, 1150);
});

test('StoreCartSnapshot live min_order, service_fee, delivery=0, anti-double-discount, and source=ours', () => {
  const ws = {
    phone: '+79000000000',
    phoneLabel: '+7 900',
    isDemo: false,
    address: 'Москва',
    point: [55.75, 37.61],
    stores: [
      { id: 1, code: 'magnit', name: 'Магнит', delivery_fee: 149, free_delivery_from: 2000, min_order: 500, connector_type: 'magnit' },
      { id: 2, code: 'vkusvill', name: 'ВкусВилл', delivery_fee: 99, free_delivery_from: 1500, min_order: 400, connector_type: 'vkusvill' },
    ],
    products: [
      { id: 1, name: 'Молоко 1л', brand: null, weight_g: 1000, unit: 'pcs', category: 'Молоко', active: true },
    ],
    nextProductId: 2,
    prices: {
      '1': {
        // Уже со скидкой из корзины (800 ₽ вместо 1000 ₽)
        magnit: { store_code: 'magnit', sku: '1', raw_name: 'Молоко', price: 800, unit: 'pcs', weight_g: 1000, price_per_kg: null, in_stock: true, fetched_at: '2026-12-15T10:00:00Z', source: 'live', from_cart: true },
        vkusvill: { store_code: 'vkusvill', sku: '2', raw_name: 'Молоко', price: 850, unit: 'pcs', weight_g: 1000, price_per_kg: null, in_stock: true, fetched_at: '2026-12-15T10:00:00Z', source: 'live' },
      },
    },
    storeQuotes: {
      magnit: {
        store_code: 'magnit',
        status: 'ready',
        stamp: 'abc123',
        updated_at: '2026-12-15T10:00:00Z',
        address: 'Москва',
        available_count: 1,
        total_count: 1,
        missing_names: [],
        goods_total: 1000,
        delivery_fee: 0,
        service_fee: 39,
        min_order: 1200,
        free_delivery_from: 2500,
        promo_discount: 200,
        promo_label: null,
        bonus_balance: 0,
        bonus_max_use: 0,
        store_total: 839,
        source: 'network',
        note: null,
      },
      vkusvill: {
        store_code: 'vkusvill',
        status: 'ready',
        stamp: 'abc123',
        updated_at: '2026-12-15T10:00:00Z',
        address: 'Москва',
        available_count: 1,
        total_count: 1,
        missing_names: [],
        goods_total: null,
        delivery_fee: null,
        service_fee: 0,
        promo_discount: 0,
        promo_label: null,
        bonus_balance: 0,
        bonus_max_use: 0,
        store_total: null,
        source: 'ours',
        note: null,
        cart_link: 'https://vkusvill.ru/mobile?basket&share=1',
      },
    },
    cards: [],
    offers: [],
    baskets: [{ id: 1, name: 'Корзина', created_at: '2026-12-15', source: 'manual' }],
    nextBasketId: 2,
    basketItems: { '1': [{ basket_id: 1, product_id: 1, qty: 1 }] },
    history: [],
    receipts: [],
    connections: {},
    lastBasketId: 1,
    repeated: null,
    fnsConnected: false,
    fnsPhone: null,
    fnsSyncedAt: null,
    syncedAt: '2026-12-15T10:00:00Z',
  } as unknown as WorkspaceSnapshot;

  const board = buildBoardClient(ws, 1, null);
  const magVar = board.allVariants.find((v) => v.stores.length === 1 && v.stores[0].store_code === 'magnit');
  const vvVar = board.allVariants.find((v) => v.stores.length === 1 && v.stores[0].store_code === 'vkusvill');
  assert.ok(magVar && vvVar);
  const mag = magVar.stores[0];
  // Бесплатная доставка 0 + сборка 39, без повторного вычета 200 ₽ скидки -> ровно 839 ₽!
  assert.equal(mag.delivery, 0);
  assert.equal(mag.service_fee, 39);
  assert.equal(mag.promo_discount, 0);
  assert.equal(mag.total, 839);
  // Живая минималка 1200 ₽ (выросла с 500 ₽) -> below_min_order=true, shortfall=400 ₽
  assert.equal(mag.below_min_order, true);
  assert.equal(mag.min_order_effective, 1200);
  assert.equal(mag.live_verified, true);
  // ВкусВилл со статусом source='ours' (MCP-оценка) не помечается live_verified
  assert.equal(vvVar.stores[0].live_verified, false);
});

test('computeLinePrice rounds weighed item in packs, Lenta portions, and computes shrinkflation adjust', async () => {
  const { computeLinePrice } = await import('./engine');
  const { formatMeasure } = await import('../src/shared/format');

  // 0.7 kg of cheese sold in 400g packs at 300 ₽ -> 2 packs = 600 ₽
  const packed = computeLinePrice(
    { unit: 'kg', weight_g: null, qty: 0.7 },
    {
      store_code: 'magnit',
      sku: '1',
      raw_name: 'Сыр 400 г',
      price: 300,
      unit: 'pcs',
      weight_g: 400,
      price_per_kg: 750,
      in_stock: true,
      fetched_at: '2026-12-16T10:00:00Z',
      source: 'live',
    },
    'magnit'
  );
  assert.ok(packed);
  assert.equal(packed.value, 600);
  assert.equal(packed.adjust, 0);

  // Lenta portion rounding: 0.6 kg in 500g portions at 400 ₽/kg -> 2 portions = 1 kg = 400 ₽
  const portion = computeLinePrice(
    { unit: 'kg', weight_g: null, qty: 0.6 },
    {
      store_code: 'lenta',
      sku: '2',
      raw_name: 'Яблоки весовые',
      price: 400,
      unit: 'kg',
      weight_g: 500,
      price_per_kg: 400,
      in_stock: true,
      fetched_at: '2026-12-16T10:00:00Z',
      source: 'live',
    },
    'lenta'
  );
  assert.ok(portion);
  assert.equal(portion.value, 400);

  // Piece item shrinkflation: ref 1000g vs pack 800g at 100 ₽ -> value=100, adjust=+25
  const shrink = computeLinePrice(
    { unit: 'pcs', weight_g: 1000, qty: 1 },
    {
      store_code: 'dixy',
      sku: '3',
      raw_name: 'Крупа 800г',
      price: 100,
      unit: 'pcs',
      weight_g: 800,
      price_per_kg: null,
      in_stock: true,
      fetched_at: '2026-12-16T10:00:00Z',
      source: 'live',
    },
    'dixy'
  );
  assert.ok(shrink);
  assert.equal(shrink.value, 100);
  assert.equal(shrink.adjust, 25);

  // formatMeasure detects liquid ml/l from name vs solid g/kg
  assert.equal(formatMeasure(50, 'pcs', 'Сырное пюре 50 мл'), '50 мл');
  assert.equal(formatMeasure(1000, 'pcs', 'Молоко 3,2% 1 л'), '1 л');
  assert.equal(formatMeasure(450, 'pcs', 'Творог 9%'), '450 г');
  assert.equal(formatMeasure(1500, 'pcs', 'Картофель мытый'), '1,5 кг');
});
