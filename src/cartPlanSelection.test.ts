import test from 'node:test';
import assert from 'node:assert/strict';
import express from 'express';
import { getWorkspace } from './data/store.js';
import { apiRouter, serializeWorkspace } from './routes/api.js';
import type { Product, StoreProductPrice } from './types.js';

test('Node cartplan отдаёт только выбранную долю и отклоняет устаревшие данные', async () => {
  const ws = getWorkspace('79991112026');
  const product = (id: number, name: string, unit: 'kg' | 'pcs'): Product =>
    ({id, name, unit, brand: null, weight_g: null, category: null, active: true});
  const now = new Date().toISOString();
  const price = (sku: string, raw_name: string, extra: Partial<StoreProductPrice>): StoreProductPrice => ({
    store_code: 'magnit', sku, raw_name, price: 100, unit: 'pcs', weight_g: null, price_per_kg: null,
    in_stock: true, source: 'live', fetched_at: now, expires_at_ms: Date.now() + 60000, ...extra,
  });
  ws.products.clear();
  ws.prices.clear();
  ws.basketItems.clear();
  ws.products.set(301, product(301, 'Сыр весовой', 'kg'));
  ws.products.set(302, product(302, 'Молоко', 'pcs'));
  ws.prices.set(301, new Map([['magnit', price('101', 'Сыр весовой', {price: 0, unit: 'kg', price_per_kg: 750})]]));
  ws.prices.set(302, new Map([['magnit', price('102', 'Молоко', {price: 100})]]));
  ws.baskets = [{id: 11, name: 'Покупки', source: 'manual', created_at: '2026-12-20'}];
  ws.lastBasketId = 11;
  ws.address = 'Москва';
  ws.basketItems.set(11, [
    {basket_id: 11, product_id: 301, qty: 0.7}, {basket_id: 11, product_id: 302, qty: 2},
  ]);
  const stamp = serializeWorkspace(ws).basketStamp;
  assert.ok(stamp);
  const app = express();
  app.use(express.json());
  app.use((_req, res, next) => { res.locals.auth = {phone: ws.phone, workspace: ws, isDemo: false}; next(); });
  app.use('/api', apiRouter);
  const server = await new Promise<ReturnType<typeof app.listen>>((resolve) => {
    const instance = app.listen(0, '127.0.0.1', () => resolve(instance));
  });
  try {
    const address = server.address();
    assert.ok(address && typeof address === 'object');
    const root = `http://127.0.0.1:${address.port}/api`;
    const post = (body: object) => fetch(`${root}/device/cartplan`, {method: 'POST',
      headers: {'content-type': 'application/json'}, body: JSON.stringify(body)});
    const base = {store: 'magnit', basket: 11, basket_stamp: stamp};
    const selected = {product_id: 301, name: 'Сыр весовой', qty: 0.7, unit: 'kg'};
    const response = await post({...base, lines: [selected], drop: ['102']});
    assert.equal(response.status, 200);
    const result = await response.json() as {search: Array<{product_id: number; clicks: number}>;
      total: number; stamp: string; basket_complete?: boolean; drop: Array<{sku: string; name: string}>};
    assert.deepEqual(result.search.map(item => item.product_id), [301]);
    assert.equal(result.search[0].clicks, 1);
    assert.equal(result.total, 525);
    assert.notEqual(result.stamp, stamp);
    assert.equal(result.basket_complete, undefined);
    assert.deepEqual(result.drop, [{sku: '102', name: 'Молоко'}]);

    const savedPrice = ws.prices.get(301)!.get('magnit')!;
    ws.prices.get(301)!.set('magnit', {...savedPrice, unit: 'pcs', weight_g: 400, price: 300});
    const packed = await (await post({...base, lines: [selected]})).json() as {
      total: number; search: Array<{clicks: number}>};
    assert.equal(packed.total, 600);
    assert.equal(packed.search[0].clicks, 2);
    ws.prices.get(301)!.set('magnit', savedPrice);

    const empty = await (await post({...base, lines: [], drop: ['101']})).json() as {
      search: unknown[]; lines: unknown[]; total: number; drop: Array<{sku: string}>};
    assert.deepEqual(empty.search, []);
    assert.deepEqual(empty.lines, []);
    assert.equal(empty.total, 0);
    assert.equal(empty.drop[0].sku, '101');

    const quoteBefore = ws.storeQuotes.get('magnit');
    for (const invalid of [
      {...base, basket_stamp: 'old', lines: [selected]},
      {...base, lines: [{...selected, product_id: 999}]},
      {...base, lines: [{...selected, qty: 1}]},
      {...base, lines: [{...selected, unit: 'pcs'}]},
      {...base, lines: [selected, selected]},
    ]) {
      assert.equal((await post(invalid)).status, 409);
      assert.equal(ws.storeQuotes.get('magnit'), quoteBefore);
    }
    const full = await (await post({...base, lines: [selected, {product_id: 302, qty: 2, unit: 'pcs'}]})).json() as {
      stamp: string; total: number; basket_complete: boolean};
    assert.equal(full.stamp, stamp);
    assert.equal(full.basket_complete, true);
    assert.equal(full.total, 725);

    const search = await (await fetch(`${root}/search?store=magnit&q=${encodeURIComponent('сыр')}`)).json() as {
      results: Array<{product: {id: number}; chainsCount: number}>};
    assert.equal(search.results.find(row => row.product.id === 301)?.chainsCount, 1);

    ws.products.set(303, product(303, 'Молоко другой марки', 'pcs'));
    ws.prices.set(303, new Map([['magnit', price('103', 'Молоко другой марки', {price: 90})]]));
    ws.prices.get(302)!.get('magnit')!.in_stock = false;
    const edit = await fetch(root + '/sync', {method: 'POST', headers: {'content-type': 'application/json'},
      body: JSON.stringify({basketItems: {11: ws.basketItems.get(11)!.map(r =>
        r.product_id === 302 ? {...r, fallback_product_id: 303} : r)}})});
    assert.equal(edit.status, 200);
    const after = serializeWorkspace(ws);
    assert.notEqual(after.basketStamp, stamp);
    assert.equal(after.basketItems['11'][1].fallback_product_id, 303);
    const live = await (await fetch(root + '/runs?basket=11&pv=3')).json();
    assert.equal(live.prices['303'].magnit.price, 90);
    assert.equal(live.fallbacks.items['302'].magnit.productId, 303);
    const choice = {...base, basket_stamp: after.basketStamp,
      lines: [{product_id: 302, expected_product_id: 303, expected_sku: '103', unit: 'pcs', qty: 2}]};
    assert.equal((await post({...choice, lines: [{...choice.lines[0], expected_sku: '104'}]})).status, 409);
    const proposed = await (await post(choice)).json();
    assert.equal(proposed.total, 180);
    assert.equal(proposed.search[0].product_id, 303);
    assert.equal(proposed.has_fallbacks, true);
    ws.prices.get(302)!.get('magnit')!.in_stock = true;
    assert.equal((await post(choice)).status, 409);
    const original = await (await post({...choice, lines: [{...choice.lines[0], expected_product_id: 302, expected_sku: '102'}]})).json();
    assert.equal(original.total, 200);
    assert.equal(original.search[0].product_id, 302);
    assert.equal(original.has_fallbacks, true);
    ws.basketItems.get(11)![1].preferred_store = 'dixy';
    const moved = serializeWorkspace(ws).basketStamp;
    assert.notEqual(moved, after.basketStamp);
    assert.equal((await post({...choice, basket_stamp: moved,
      lines: [{...choice.lines[0], expected_product_id: 302, expected_sku: '102'}]})).status, 409);
    ws.basketItems.get(11)![1].preferred_store = 'vprok';
    assert.equal(serializeWorkspace(ws).basketStamp, after.basketStamp);
  } finally {
    await new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve()));
  }
});
