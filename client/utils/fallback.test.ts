import test from 'node:test';
import assert from 'node:assert/strict';
import { buildBoardClient, computeBasketStamp, computeSingleStoreTotals, getActiveBasketItems } from '../engine';
import { orderLines } from './checkout';
import type { WorkspaceSnapshot } from '../types';
import type { StoreProductPrice } from '../../src/types';
import { assignFallback, canChoose, checkedChoice, replacementTarget, targetMatches } from './replacement';
import { movedWorkspace } from '../engine';

function shopping(): WorkspaceSnapshot {
  function offer(code: string, sku: string, price: number, in_stock = true): StoreProductPrice {
    return {
      store_code: code, sku, raw_name: 'Сок 1,4 л', unit: 'pcs', weight_g: 1400,
      price, price_per_kg: null, in_stock, source: 'live', fetched_at: new Date().toISOString(),
      expires_at_ms: Date.now() + 60000,
    };
  }
  const stores = ['magnit', 'dixy'].map((code, i) => ({
    code, id: i + 1, name: code, connector_type: 'phone', delivery_fee: 0, free_delivery_from: 0, min_order: 0,
  }));
  const products = ['Сок яблочный', 'Сок зелёное яблоко'].map((title, i) => ({
    id: i + 1, name: title + ' 1,4 л', title, unit: 'pcs', active: true, weight_g: 1400, brand: null, category: null,
  }));
  return {
    phone: 'test', isDemo: false, address: 'Тестовый адрес', point: null,
    stores, products, prices: {
      1: { magnit: offer('magnit', '10', 125, false), dixy: offer('dixy', '11', 140) },
      2: { magnit: offer('magnit', '20', 110), dixy: offer('dixy', '21', 90) },
    },
    baskets: [{id: 1, name: 'Покупки'}], lastBasketId: 1, basketStamp: 'abc',
    basketItems: {'1': [{basket_id: 1, product_id: 1, qty: 3, fallback_product_id: 2}]},
    fallbacks: {basketId: 1, items: {'1': {magnit: {productId: 2, sku: '20'}, dixy: null}}},
    offers: [], cards: [], receipts: [], history: [], storePerks: {}, storeQuotes: {},
    connections: Object.fromEntries(stores.map(s => [s.code, {connected: true, store_code: s.code, mode: 'session'}])),
  } as unknown as WorkspaceSnapshot;
}

test('есть исходный товар — не берём более дешёвую замену, нет — берём все три упаковки', () => {
  const ws = shopping();
  assert.deepEqual(computeSingleStoreTotals(ws, 1), {magnit: 330, dixy: 420});
  for (const [code, expected, total, title] of [
    ['magnit', 2, 330, 'Сок зелёное яблоко'], ['dixy', 1, 420, 'Сок яблочный']
  ] as const) {
    const variant = buildBoardClient(ws, 1, code).chosenVariant!;
    assert.equal(variant.total, total);
    const part = variant.stores[0];
    assert.equal(part.store_code, code);
    assert.equal(part.lines[0].product_id, 1);
    assert.equal(part.lines[0].product_name, title);
    assert.equal(orderLines(variant)[code][0].expected_product_id, expected);
    assert.equal(orderLines(variant)[code][0].expected_sku, code === 'magnit' ? '20' : '11');
    assert.equal(orderLines(variant)[code][0].qty, 3);
  }
  assert.deepEqual(ws.basketItems['1'], [{basket_id: 1, product_id: 1, qty: 3, fallback_product_id: 2}]);
});

test('аналог в отдельной строке сохраняет собственное количество и артикул', () => {
  const ws = shopping();
  ws.basketItems['1'].push({basket_id: 1, product_id: 2, qty: 2});
  const board = buildBoardClient(ws, 1, 'magnit');
  assert.equal(board.chosenVariant?.total, 550);
  assert.equal(board.positions, 2);
  const lines = orderLines(board.chosenVariant!).magnit;
  assert.deepEqual(lines.map(l => [l.product_id, l.expected_product_id ?? l.product_id, l.qty]).sort(), [[1, 2, 3], [2, 2, 2]]);
  assert.deepEqual(computeSingleStoreTotals(ws, 1), {magnit: 550, dixy: 600});
});

test('для неподтверждённой замены нет расчёта по устаревшей или чужой цене', () => {
  for (const mutate of [
    (ws: WorkspaceSnapshot) => { ws.prices['2'].magnit.sku = 'other'; },
    (ws: WorkspaceSnapshot) => { ws.prices['2'].magnit.in_stock = false; },
    (ws: WorkspaceSnapshot) => { ws.prices['2'].magnit.expires_at_ms = Date.now() - 100; },
    (ws: WorkspaceSnapshot) => { ws.products[1].unit = 'kg'; },
    (ws: WorkspaceSnapshot) => { ws.fallbacks!.items['1'].magnit = null; },
    (ws: WorkspaceSnapshot) => { ws.fallbacks!.items['1'].magnit!.sku = null; },
    (ws: WorkspaceSnapshot) => { ws.fallbacks!.items['1'].magnit!.productId = 999; },
  ]) {
    const ws = shopping();
    mutate(ws);
    assert.deepEqual(computeSingleStoreTotals(ws, 1), {dixy: 420});
  }
});

test('при изменении выбора меняется локальный отпечаток корзины, даже если количество прежнее', () => {
  const ws = shopping();
  function stamp() { return computeBasketStamp(1, getActiveBasketItems(ws, 1), ws.address); }
  const withReplacement = stamp();
  ws.basketItems['1'][0].fallback_product_id = null;
  assert.notEqual(stamp(), withReplacement);
  assert.deepEqual(computeSingleStoreTotals(ws, 1), {dixy: 420});
  assert.equal(stamp(), computeBasketStamp(1, [{product_id: 1, qty: 3}], ws.address));
});

test('демо и свежая правка используют тот же выбор и не заменяют товар с неизвестным остатком', () => {
  const ws = shopping();
  ws.fallbacks = null;
  ws.basketStamp = null;
  assert.deepEqual(computeSingleStoreTotals(ws, 1), {magnit: 330, dixy: 420});
  ws.prices['1'].magnit.expires_at_ms = Date.now() - 100;
  assert.deepEqual(computeSingleStoreTotals(ws, 1), {dixy: 420});
  delete ws.prices['1'].magnit; // App скрывает просроченную цену до расчёта
  assert.deepEqual(computeSingleStoreTotals(ws, 1), {dixy: 420});
  ws.isDemo = true;
  assert.deepEqual(computeSingleStoreTotals(ws, 1), {magnit: 330, dixy: 420});
});

test('выбор аналога и отмена сохраняют исходную сеть, количество и отдельную строку аналога', () => {
  const ws = shopping();
  const rows = ws.basketItems['1'];
  rows[0].preferred_store = 'magnit';
  rows[0].fallback_product_id = null;
  rows.push({basket_id: 1, product_id: 2, qty: 2});
  const target = replacementTarget(ws, getActiveBasketItems(ws, 1)[0]);
  const choice = {product: ws.products[1], prices: ws.prices['2'], chainsCount: 2, small: ''};
  const added = assignFallback(ws, target, choice, 'magnit');
  assert.deepEqual(added.basketItems['1'], [{...rows[0], fallback_product_id: 2}, rows[1]]);
  assert.equal(rows[0].fallback_product_id, null);
  assert.equal(added.fallbacks, null);
  const undo = replacementTarget(added, getActiveBasketItems(added, 1)[0]);
  assert.deepEqual(assignFallback(added, undo, null).basketItems, ws.basketItems);
  assert.equal(assignFallback(added, target, null), added);
});

test('поздний ответ не меняет другой профиль, адрес, активную корзину или изменённую строку', () => {
  for (const change of [
    (ws: WorkspaceSnapshot) => { ws.phone = 'another'; },
    (ws: WorkspaceSnapshot) => { ws.isDemo = true; },
    (ws: WorkspaceSnapshot) => { ws.address = 'другой'; },
    (ws: WorkspaceSnapshot) => { ws.point = [1, 2]; },
    (ws: WorkspaceSnapshot) => { ws.baskets.push({...ws.baskets[0], id: 5}); ws.lastBasketId = 5; },
    (ws: WorkspaceSnapshot) => { ws.basketItems['1'][0].qty++; },
    (ws: WorkspaceSnapshot) => { ws.basketItems['1'][0].fallback_product_id = 3; },
    (ws: WorkspaceSnapshot) => { ws.basketItems['1'].pop(); },
  ]) {
    const ws = shopping();
    const target = replacementTarget(ws, getActiveBasketItems(ws, 1)[0]);
    assert.equal(targetMatches(ws, target), true);
    change(ws);
    assert.equal(targetMatches(ws, target), false);
    assert.equal(assignFallback(ws, target, null), ws);
  }
});

test('можно подтвердить временный номер по артикулу, подмену магазина или товара отклоняем', () => {
  const ws = shopping();
  const target = replacementTarget(ws, getActiveBasketItems(ws, 1)[0]);
  const item = {product: ws.products[1], prices: ws.prices['2'], chainsCount: 2, small: ''};
  const search = {...item, product: {...item.product, id: -2}};
  assert.ok(canChoose(ws, target, search, 'magnit'));
  assert.ok(checkedChoice(ws, target, search, item, 'magnit'));
  assert.equal(checkedChoice(ws, target, search, search, 'magnit'), false);
  assert.equal(checkedChoice(ws, target, item, {...item, product: {...item.product, id: 3}}, 'magnit'), false);
  for (const product of [{...item.product, id: 1}, {...item.product, unit: 'kg' as const}, {...item.product, active: false}]) {
    assert.equal(canChoose(ws, target, {...item, product}, 'magnit'), false);
  }
  for (const change of [{in_stock:false}, {sku:'999'}, {store_code:'dixy'}, {sku:''}, {expires_at_ms:1}]) {
    const altered = {...item, prices:{magnit:{...item.prices.magnit, ...change}}};
    assert.equal(checkedChoice(ws, target, search, altered, 'magnit'), false);
  }
});

test('при расхождении старой цены исходной строки и свежего выбора сети берём артикул сети', () => {
  const ws = shopping();
  ws.prices['1'].magnit.in_stock = true;
  assert.deepEqual(computeSingleStoreTotals(ws, 1), {magnit: 330, dixy: 420});
  ws.fallbacks!.items['1'].magnit!.sku = null;
  assert.deepEqual(computeSingleStoreTotals(ws, 1), {dixy: 420});
  ws.fallbacks!.items['1'].magnit = null;
  assert.deepEqual(computeSingleStoreTotals(ws, 1), {magnit: 375, dixy: 420});
});

test('артикул из чека или предварительного списка не подходит для выбора либо отправки', () => {
  for (const sku of ['HiSt-0002','list-3','PREVIEW-magnit-4','Magnit-66','unknown-preview-1']) {
    const ws = shopping();
    const target = replacementTarget(ws, getActiveBasketItems(ws, 1)[0]);
    ws.prices['2'].magnit.sku = sku;
    const row = {product: ws.products[1], prices: ws.prices['2'], chainsCount: 2, small: ''};
    assert.equal(canChoose(ws, target, row, 'magnit'), false);
    ws.basketStamp = null;
    assert.deepEqual(computeSingleStoreTotals(ws, 1), {dixy: 420});
    ws.prices['1'].dixy.sku = 'HiSt-2';
    assert.deepEqual(computeSingleStoreTotals(ws, 1), {});
  }
});

test('для позиции из конкретной сети нельзя назначить аналог другой сети', () => {
  const ws = shopping();
  ws.basketItems['1'][0].preferred_store = 'dixy';
  const target = replacementTarget(ws, getActiveBasketItems(ws, 1)[0]);
  const row = {product: ws.products[1], prices: ws.prices['2'], chainsCount: 2, small: ''};
  assert.equal(canChoose(ws, target, row, 'magnit'), false);
  assert.equal(canChoose(ws, target, row, 'dixy'), true);
  assert.equal(assignFallback(ws, target, row, 'magnit'), ws);
  const stamp = () => computeBasketStamp(1, getActiveBasketItems(ws, 1), ws.address);
  const pinned = stamp();
  ws.basketItems['1'][0].preferred_store = null;
  assert.notEqual(stamp(), pinned);
  const unpinned = stamp();
  ws.basketItems['1'][0].preferred_store = 'vprok';
  assert.equal(stamp(), unpinned);
});

test('сохранённая строка поиска не затирает цену и наличие, которые уже обновила сеть', () => {
  const ws = shopping();
  ws.basketItems['1'][0].fallback_product_id = null;
  const target = replacementTarget(ws, getActiveBasketItems(ws, 1)[0]);
  const old = {product: ws.products[1], prices: {magnit: {...ws.prices['2'].magnit, price: 90,
    fetched_at: new Date(Date.now() - 50000).toISOString()}}, chainsCount: 1, small: ''};
  const updated = assignFallback(ws, target, old, 'magnit');
  assert.equal(updated.prices['2'].magnit.price, 110);
  ws.prices['2'].magnit.in_stock = false;
  assert.equal(assignFallback(ws, target, old, 'magnit'), ws);
});

test('нет подтверждённого адреса для новых цен — прежние цены и замены не переезжают', () => {
  const ws = shopping();
  const other = movedWorkspace(ws, 'Изменённый адрес', [55, 36]);
  assert.equal(other.fallbacks, null);
  assert.equal(other.prices['2']?.magnit, undefined);
  assert.equal(other.prices['1']?.magnit, undefined);
  assert.equal(other.prices['2']?.dixy, ws.prices['2'].dixy);
  assert.equal(movedWorkspace(ws, ws.address, ws.point).prices, ws.prices);
  assert.equal(movedWorkspace(ws, ws.address, [55,37]).prices['1']?.magnit, undefined);
  assert.equal(movedWorkspace({...ws, isDemo: true},'Новый адрес',null).prices, ws.prices);
});
