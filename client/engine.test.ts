import test from 'node:test';
import assert from 'node:assert/strict';
import { buildBoardClient, computeSingleStoreTotals, localSearchProducts } from './engine';
import type { WorkspaceSnapshot } from './types';

test('поиск показывает подтверждённый объём, даже если название на экране сокращено', () => {
  const ws = { products: [
    { id: 1, name: 'Сок 1L', title: 'Сок', unit: 'pcs', weight_g: 1000, active: true },
    { id: 2, name: 'Сок', title: 'Сок 750 мл', unit: 'pcs', weight_g: 750, active: true },
    { id: 3, name: 'Сок 200 г', title: 'Сок 200 мл', unit: 'pcs', weight_g: 200, active: true },
    { id: 4, name: 'Сок 2 × 330 мл', unit: 'pcs', weight_g: 330, active: true },
  ], prices: {}, history: [], connections: {} } as unknown as WorkspaceSnapshot;
  const shown = localSearchProducts(ws, 'сок').sort((a, b) => a.product.id - b.product.id);
  assert.deepEqual(shown.map(row => row.small), ['1 л', '750 мл', 'шт', 'шт']);
});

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

test('весовой сыр из упаковок учитывается в сумме, доставке и минимальном заказе', () => {
  const ws = {
    phone: 'demo', isDemo: true, address: null, point: null,
    stores: [{id: 1, code: 'magnit', name: 'Магнит', delivery_fee: 100,
      free_delivery_from: 500, min_order: 500, connector_type: 'magnit'}],
    products: [{id: 1, name: 'Сыр тест', title: 'Сыр тест', unit: 'kg', weight_g: null, active: true}],
    prices: {'1': {magnit: {store_code: 'magnit', sku: '101', raw_name: 'Сыр 400 г', price: 300,
      unit: 'pcs', weight_g: 400, price_per_kg: 750, in_stock: true, source: 'live', fetched_at: '2026-12-20'}}},
    baskets: [{id: 1, name: 'Корзина', created_at: '2026-12-20', source: 'manual'}],
    basketItems: {'1': [{basket_id: 1, product_id: 1, qty: 0.7}]},
    lastBasketId: 1, history: [], offers: [], cards: [], connections: {}, storePerks: {}, storeQuotes: {},
  } as unknown as WorkspaceSnapshot;
  const board = buildBoardClient(ws, 1, null);
  const part = board.chosenVariant!.stores[0];
  assert.equal(part.lines[0].price, 600);
  assert.equal(part.subtotal, 600);
  assert.equal(part.below_min_order, false);
  assert.equal(part.delivery, 0);
  assert.equal(part.total, 600);
  assert.equal(computeSingleStoreTotals(ws, 1).magnit, 600);
});

test('StoreCartSnapshot live min_order, service_fee, delivery=0, anti-double-discount, and source=ours', () => {
  const ws = {
    phone: '+79000000000',
    phoneLabel: '+7 900',
    isDemo: false,
    basketStamp: 'abc123',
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
        magnit: { store_code: 'magnit', sku: '1', raw_name: 'Молоко', price: 800, unit: 'pcs', weight_g: 1000, price_per_kg: null, in_stock: true, fetched_at: '2026-12-15T10:00:00Z', expires_at_ms: Date.now() + 60_000, source: 'live', from_cart: true },
        vkusvill: { store_code: 'vkusvill', sku: '2', raw_name: 'Молоко', price: 850, unit: 'pcs', weight_g: 1000, price_per_kg: null, in_stock: true, fetched_at: '2026-12-15T10:00:00Z', expires_at_ms: Date.now() + 60_000, source: 'live' },
      },
    },
    storeQuotes: {
      magnit: {
        store_code: 'magnit',
        basket_id: 1,
        expires_at_ms: Date.now() + 60_000,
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
        totals_usable: true,
        source: 'network',
        note: null,
      },
      vkusvill: {
        store_code: 'vkusvill',
        basket_id: 1,
        expires_at_ms: Date.now() + 60_000,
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
        totals_usable: false,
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
  // У двух списков с одинаковыми товарами и адресом может совпасть stamp.
  const other = { ...ws, lastBasketId: 2,
    baskets: [...ws.baskets, { ...ws.baskets[0], id: 2 }],
    basketItems: { ...ws.basketItems, '2': [{ ...ws.basketItems['1'][0], basket_id: 2 }] } };
  const compared = (copy: WorkspaceSnapshot) => buildBoardClient(copy, 2, null).allVariants
    .find(v => v.stores.length === 1 && v.stores[0].store_code === 'magnit')!.stores[0];
  const q = ws.storeQuotes!.magnit;
  for (const wrong of [q, { ...q, basket_id: null }, { ...q, basket_id: 2, store_code: 'lenta' },
    { ...q, basket_id: 2, expires_at_ms: Date.now() - 1 }]) {
    const part = compared({ ...other, storeQuotes: { magnit: wrong } });
    assert.equal(part.live_verified, false);
    assert.equal(part.network_total, null);
    assert.equal(part.min_order_effective, 500);
    assert.equal(part.total, 949);
  }
  assert.equal(compared({ ...other, storeQuotes: { magnit: { ...q, basket_id: 2 } } }).total, 839);
  // ВкусВилл со статусом source='ours' (MCP-оценка) не помечается live_verified
  assert.equal(vvVar.stores[0].live_verified, false);
});

test('расчёт и итог магазина не берут ноль, справочную и истёкшую цену из кэша', () => {
  const snapshot = {
    store_code: 'magnit', sku: '1', raw_name: 'Молоко', price: 100, unit: 'pcs',
    weight_g: null, price_per_kg: null, in_stock: true, source: 'live',
    fetched_at: new Date().toISOString(), expires_at_ms: Date.now() + 60_000,
  };
  const make = (price: Record<string, unknown>, isDemo = false) => ({
    phone: isDemo ? 'demo' : '79990000000', isDemo, address: null, point: null,
    stores: [{id: 1, code: 'magnit', name: 'Магнит', delivery_fee: 0,
      free_delivery_from: 0, min_order: 0, connector_type: 'magnit'}],
    products: [{id: 1, name: 'Молоко', unit: 'pcs', weight_g: null, active: true}],
    prices: {'1': {magnit: {...snapshot, ...price}}},
    baskets: [{id: 1, name: 'Корзина', source: 'manual'}],
    basketItems: {'1': [{basket_id: 1, product_id: 1, qty: 1}]},
    lastBasketId: 1, history: [{product_id: 1, unit_price: 130, date: '2020-01-01'}],
    offers: [], cards: [], connections: {}, storeQuotes: {},
  } as unknown as WorkspaceSnapshot);
  for (const changed of [
    {price: 0}, {source: 'fallback'}, {expires_at_ms: Date.now() - 1}, {expires_at_ms: null},
  ]) {
    const ws = make(changed);
    const board = buildBoardClient(ws, 1, null);
    assert.equal(board.chosenVariant, null);
    assert.deepEqual(computeSingleStoreTotals(ws, 1), {});
    // Старая покупка — историческая база сравнения, а не цена предложения.
    assert.equal(board.baseline, 130);
  }
  const live = make({});
  live.offers = [{id: 1, card_id: 1, store_id: 1, percent: 10, cap_rub: 100, cap_used: 0, min_check_rub: 0,
    valid_from: null, valid_to: null, requires_activation: false, activated: false}];
  assert.equal(buildBoardClient(live, 1, null).chosenVariant?.total, 100);
  live.offers[0].activated = true;
  assert.equal(buildBoardClient(live, 1, null).chosenVariant?.total, 90);
  live.offers = [];
  assert.equal(computeSingleStoreTotals(live, 1).magnit, 100);
  const demo = make({source: 'fallback', expires_at_ms: 0}, true);
  assert.equal(buildBoardClient(demo, 1, null).chosenVariant?.total, 100);
  assert.equal(buildBoardClient(make({price: 0}, true), 1, null).chosenVariant, null);
});
