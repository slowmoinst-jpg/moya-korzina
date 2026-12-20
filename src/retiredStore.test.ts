import test from 'node:test';
import assert from 'node:assert/strict';
import express from 'express';
import { getWorkspace, buildBasketLines, buildOrdersList, buildStoreLink, PHONE_CHAINS, SEED_STORES } from './data/store.js';
import { apiRouter, serializeWorkspace } from './routes/api.js';
import { buildStoreSearchUrl } from './shared/format.js';
import type { StoreProductPrice } from './types.js';

test('Node fallback keeps old receipts and items but never offers the retired store', async () => {
  const ws = getWorkspace('79991111234');
  const pid = 987654;
  ws.products.set(pid, { id: pid, name: 'Молоко тест', brand: null, weight_g: null, unit: 'pcs', category: null, active: true });
  const price = (code: string, value: number): StoreProductPrice => ({ store_code: code, sku: code,
    raw_name: 'Молоко тест', price: value, unit: 'pcs', weight_g: null, price_per_kg: null,
    in_stock: true, source: 'fallback', fetched_at: '2026-12-20' });
  ws.prices.set(pid, new Map([['vprok', price('vprok', 1)], ['magnit', price('magnit', 100)]]));
  ws.baskets = [{ id: 11, name: 'Корзина', created_at: '2026-12-20', source: 'manual' }];
  ws.lastBasketId = 11;
  ws.basketItems.set(11, [{ basket_id: 11, product_id: pid, qty: 2, preferred_store: 'vprok' }]);
  ws.history = [{ id: 1, date: '2026-12-01', store_id: 10, store_code: 'vprok', store_name: 'Впрок',
    product_id: pid, raw_name: 'Молоко тест', qty: 2, unit_price: 50, total: 100, receipt_key: 'old', recommendable: true }];
  ws.receipts = [{ key: 'old', date: '2026-12-01', store: 'Впрок', total: 100, rows: 1, source: 'fns' }];
  assert.equal(PHONE_CHAINS.includes('vprok'), false);
  assert.equal(SEED_STORES.some((s) => s.code === 'vprok'), false);
  assert.equal(buildStoreSearchUrl('vprok', []), '');
  assert.equal(buildStoreLink('vprok', []), '');
  assert.equal(buildOrdersList(ws)[0].store_code, 'vprok');
  assert.deepEqual(Object.keys(buildBasketLines(ws, 11).lines[0].prices), ['magnit']);
  const snap = serializeWorkspace(ws);
  assert.equal(snap.basketItems['11'][0].preferred_store, null);
  assert.equal(snap.basketItems['11'][0].qty, 2);
  assert.equal(snap.history[0].store_code, 'vprok');
  assert.equal(snap.receipts[0].key, 'old');
  assert.deepEqual(Object.keys(snap.prices[String(pid)]), ['magnit']);

  const app = express();
  app.use(express.json());
  app.use((_req, res, next) => {
    res.locals.auth = { phone: ws.phone, workspace: ws, isDemo: false };
    next();
  });
  app.use('/api', apiRouter);
  const server = await new Promise<ReturnType<typeof app.listen>>((resolve) => {
    const instance = app.listen(0, '127.0.0.1', () => resolve(instance));
  });
  try {
    const address = server.address();
    assert.ok(address && typeof address === 'object');
    const root = `http://127.0.0.1:${address.port}/api`;
    for (const endpoint of ['connected', 'cartplan', 'cartprogress', 'cartreport']) {
      const response = await fetch(`${root}/device/${endpoint}`, { method: 'POST',
        headers: { 'content-type': 'application/json' }, body: JSON.stringify({ store: 'vprok', basket: 11 }) });
      assert.equal(response.status, 410, endpoint);
    }
    const search = await (await fetch(`${root}/search?q=${encodeURIComponent('Молоко тест')}`)).json() as {
      results: Array<{ product: { id: number }; prices: Record<string, unknown> }> };
    const item = search.results.find((result) => result.product.id === pid);
    assert.ok(item);
    assert.deepEqual(Object.keys(item.prices), ['magnit']);
    const retiredSearch = await (await fetch(`${root}/search?q=milk&store=vprok`)).json() as { results: unknown[] };
    assert.deepEqual(retiredSearch.results, []);
    const sync = await fetch(`${root}/sync`, { method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ workspacePhone: ws.phone, basketItems: { '11': [{ product_id: pid, qty: 2, preferred_store: 'vprok' }] } }) });
    assert.equal(sync.status, 200);
    assert.equal(ws.basketItems.get(11)?.[0].preferred_store, 'vprok');
    assert.equal(serializeWorkspace(ws).basketItems['11'][0].preferred_store, null);
    assert.equal(ws.basketItems.get(11)?.[0].product_id, pid);
    const select = await fetch(`${root}/sync`, { method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ workspacePhone: ws.phone, basketItems: { '11': [{ product_id: pid, qty: 2, preferred_store: 'magnit' }] } }) });
    assert.equal(select.status, 200);
    assert.equal(ws.basketItems.get(11)?.[0].preferred_store, 'magnit');
  } finally {
    await new Promise<void>((resolve, reject) => server.close((error) => error ? reject(error) : resolve()));
  }
});
