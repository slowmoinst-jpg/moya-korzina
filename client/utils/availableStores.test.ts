import test from 'node:test';
import assert from 'node:assert/strict';
import { availableSearchResult, availableWorkspace } from './availableStores';
import { buildBoardClient, buildOrdersClient, computeSingleStoreTotals, getActiveBasketItems, localSearchProducts } from '../engine';
import { snapshotSyncBody } from '../api';
import { KorzinaBridge } from '../device';
import { loadCachedSnapshot, saveCachedSnapshot } from '../storage';
import type { WorkspaceSnapshot } from '../types';

function legacySnapshot(): WorkspaceSnapshot {
  return {
    phone: 'demo', isDemo: true, address: null, point: null,
    stores: [
      { id: 1, code: 'magnit', name: 'Магнит', delivery_fee: 0, free_delivery_from: 0, min_order: 0, connector_type: 'magnit' },
      { id: 10, code: 'vprok', name: 'Впрок', delivery_fee: 0, free_delivery_from: 0, min_order: 0, connector_type: 'vprok' },
      { id: 11, code: 'monetka', name: 'Монетка', delivery_fee: 0, free_delivery_from: 0, min_order: 0, connector_type: 'monetka' },
    ],
    products: [{ id: 1, name: 'Молоко', unit: 'pcs', weight_g: null, active: true }],
    prices: { '1': {
      vprok: { store_code: 'vprok', sku: 'old', raw_name: 'Молоко', price: 1, in_stock: true, source: 'fallback' },
      magnit: { store_code: 'magnit', sku: 'new', raw_name: 'Молоко', price: 100, in_stock: true, source: 'fallback' },
    } },
    baskets: [{ id: 1, name: 'Корзина', created_at: '2026-12-20', source: 'manual' }],
    basketItems: { '1': [{ basket_id: 1, product_id: 1, qty: 2, preferred_store: 'vprok', fallback_product_id: 22 }] },
    history: [{ id: 1, date: '2026-12-01', store_id: 10, store_code: 'vprok', store_name: 'Впрок', product_id: 1,
      raw_name: 'Молоко', qty: 2, unit_price: 50, total: 100, receipt_key: 'old', recommendable: true }],
    receipts: [{ key: 'old', date: '2026-12-01', store: 'Впрок', total: 100, rows: 1, source: 'fns' }],
    connections: { vprok: { store_code: 'vprok', connected: true }, magnit: { store_code: 'magnit', connected: true } },
    storeQuotes: { vprok: { store_code: 'vprok' } }, storePerks: { vprok: { store_code: 'vprok' } },
    basketMinimums: { vprok: { amount: 800, until: Date.now() + 10000 } },
    offers: [{ id: 1, store_id: 10 }], cards: [], lastBasketId: 1, repeated: null,
  } as unknown as WorkspaceSnapshot;
}

test('old snapshot drops retired store state but retains basket items, history and receipts', () => {
  const original = legacySnapshot();
  const next = availableWorkspace(original);
  assert.deepEqual(next.stores.map((s) => [s.code, s.id]), [['magnit', 1], ['monetka', 11]]);
  assert.deepEqual(Object.keys(next.prices['1']), ['magnit']);
  assert.equal(next.basketItems['1'][0].preferred_store, null);
  assert.equal(next.basketItems['1'][0].fallback_product_id, 22);
  assert.equal(next.basketItems['1'][0].qty, 2);
  assert.deepEqual(next.history, original.history);
  assert.deepEqual(next.receipts, original.receipts);
  assert.deepEqual(next.offers, original.offers);
  assert.equal(original.basketItems['1'][0].preferred_store, 'vprok');
  assert.equal(next.connections.vprok, undefined);
  assert.equal(next.storeQuotes?.vprok, undefined);
  assert.equal(next.storePerks?.vprok, undefined);
  assert.equal(next.basketMinimums?.vprok, undefined);
  const sent = JSON.parse(snapshotSyncBody(original));
  assert.equal(sent.basketItems['1'][0].preferred_store, null);
  assert.equal(sent.connections.vprok, undefined);
  assert.deepEqual(sent.offers, original.offers);
});

test('stale preferred store and prices do not affect calculations or search', () => {
  const ws = legacySnapshot();
  assert.equal(getActiveBasketItems(ws, 1)[0].preferredStore, null);
  const board = buildBoardClient(ws, 1, null);
  assert.equal(board.positions, 1);
  assert.deepEqual(board.chosenVariant?.stores.map((s) => s.store_code), ['magnit']);
  assert.equal(board.chosenVariant?.total, 200);
  assert.deepEqual(computeSingleStoreTotals(ws, 1), { magnit: 200 });
  assert.deepEqual(Object.keys(localSearchProducts(ws, 'Молоко')[0].prices), ['magnit']);
  const order = buildOrdersClient(ws)[0];
  assert.equal(order.store_code, 'vprok');
  assert.equal(order.lines[0].product_id, 1);
  assert.equal(order.lines[0].repeatable, true);
});

test('reading and saving an old cached profile preserves its purchases and items', () => {
  const originalStorage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  const values = new Map<string, string>([['korzina.spa.ws.v1.demo', JSON.stringify(legacySnapshot())]]);
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value),
  } });
  try {
    const restored = loadCachedSnapshot('demo');
    assert.ok(restored);
    assert.equal(restored.basketItems['1'][0].product_id, 1);
    assert.equal(restored.basketItems['1'][0].preferred_store, null);
    assert.equal(restored.history[0].store_code, 'vprok');
    assert.equal(restored.receipts[0].key, 'old');
    saveCachedSnapshot(legacySnapshot());
    const saved = JSON.parse(values.get('korzina.spa.ws.v1.demo')!);
    assert.equal(saved.stores.some((store: { code: string }) => store.code === 'vprok'), false);
    assert.equal(saved.basketItems['1'][0].preferred_store, null);
    assert.equal(saved.receipts[0].key, 'old');
  } finally {
    if (originalStorage) Object.defineProperty(globalThis, 'localStorage', originalStorage);
    else Reflect.deleteProperty(globalThis, 'localStorage');
  }
});

test('retired-store offers returned by an older search server are removed', () => {
  const ws = legacySnapshot();
  const row = availableSearchResult({ product: ws.products[0], prices: ws.prices['1'], chainsCount: 2, small: 'шт · в 2 сетях' });
  assert.deepEqual(Object.keys(row.prices), ['magnit']);
  assert.equal(row.chainsCount, 1);
  assert.equal(row.small, 'шт · в 1 сети');
});

test('current server captions and unpriced availability stay intact', () => {
  const ws = legacySnapshot();
  const active = { product: ws.products[0], prices: { magnit: ws.prices['1'].magnit },
    chainsCount: 1, small: '1 л · каталог · 1 сет.', available: true };
  assert.deepEqual(availableSearchResult(active), active);
  const pending = { ...active, prices: {}, chainsCount: 0, small: 'есть в наличии · цена не указана' };
  assert.deepEqual(availableSearchResult(pending), pending);
  const old = { ...active, prices: ws.prices['1'], chainsCount: 2, small: '1 л · каталог · 2 сет.' };
  assert.equal(availableSearchResult(old).small, '1 л · каталог · в 1 сети');
  assert.equal(availableSearchResult({ ...old, small: '1 л · в 2 сет.' }).small, '1 л · в 1 сети');
  const gone = availableSearchResult({ ...old, prices: { vprok: ws.prices['1'].vprok } });
  assert.equal(gone.small, '1 л · каталог · нет подтверждённого предложения');
  assert.equal(gone.available, false);
});

test('a different active store may use the former store id in a new profile', () => {
  const ws = legacySnapshot();
  ws.stores = [{ ...ws.stores[2], id: 10 }];
  const active = availableWorkspace(ws);
  assert.equal(active.stores[0].code, 'monetka');
  assert.equal(active.stores[0].id, 10);
  assert.equal(active.offers[0].store_id, 10);
});

test('native bridge refuses to reopen or log into the retired store', () => {
  const originalWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const calls: string[] = [];
  Object.defineProperty(globalThis, 'window', { configurable: true, value: { Korzina: {
    openStore: (code: string) => { calls.push(code); return true; },
    login: (code: string) => { calls.push(code); return true; },
    loginForCheckout: (code: string) => { calls.push(code); return true; },
    busy: () => JSON.stringify({ going: ['vprok', 'magnit'], soon: ['vprok'] }),
  } } });
  try {
    assert.equal(KorzinaBridge.openStore('vprok'), false);
    assert.equal(KorzinaBridge.openCart('vprok', [], 'https://www.vprok.ru', true, 1), false);
    assert.equal(KorzinaBridge.login('vprok'), false);
    assert.equal(KorzinaBridge.loginForCheckout('vprok'), false);
    assert.deepEqual(KorzinaBridge.busy(), { going: ['magnit'], soon: [] });
    assert.deepEqual(calls, []);
    assert.equal(KorzinaBridge.login('magnit'), true);
    assert.deepEqual(calls, ['magnit']);
  } finally {
    if (originalWindow) Object.defineProperty(globalThis, 'window', originalWindow);
    else Reflect.deleteProperty(globalThis, 'window');
  }
});
