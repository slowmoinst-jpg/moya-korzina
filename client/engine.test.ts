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
