import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { searchPrice } from '../../src/shared/searchPrice';
import { buildBoardClient, localSearchProducts } from '../engine';
import { PricesScreen } from '../screens/PricesScreen';
import { StoreProductPicker } from '../components/StoreProductPicker';
import { SearchOverlaySheet } from '../components/BasketSheets';
import { availableSearchResult } from './availableStores';
import type { WorkspaceSnapshot } from '../types';
import type { StoreProductPrice } from '../../src/types';

const base: StoreProductPrice = {
  store_code: 'magnit', sku: '101', raw_name: 'Сыр весовой', price: 0,
  unit: 'kg', weight_g: null, price_per_kg: 750, in_stock: true,
  fetched_at: new Date().toISOString(), expires_at_ms: Date.now() + 60000, source: 'live',
};

function workspace(): WorkspaceSnapshot {
  return {
    phone: '79990000000', isDemo: false, address: 'Москва', point: null,
    products: [{id: 1, name: 'Сыр весовой', unit: 'kg', weight_g: null, active: true}],
    prices: {'1': {magnit: base}}, stores: [{id: 1, code: 'magnit', name: 'Магнит',
      delivery_fee: 0, free_delivery_from: 0, min_order: 0}],
    connections: {magnit: {store_code: 'magnit', connected: true, mode: 'session'}},
    basketItems: {'1': [{basket_id: 1, product_id: 1, qty: 0.7, preferred_store: 'magnit'}]},
    baskets: [{id: 1, name: 'Покупки'}], lastBasketId: 1, history: [], receipts: [],
    offers: [], cards: [], storePerks: {}, applyBonuses: false,
  } as unknown as WorkspaceSnapshot;
}

test('поиск различает цену за килограмм и цену упаковки', () => {
  assert.deepEqual(searchPrice(base), {value: 750, perKg: true});
  const packed = {...base, unit: 'pcs' as const, weight_g: 400, price: 300};
  assert.deepEqual(searchPrice(packed), {value: 300, perKg: false});
  assert.equal(searchPrice({...packed, price: 0}), null);
  assert.equal(searchPrice({...base, price_per_kg: null}), null);
});

test('весовой товар находится в подключённой сети и рассчитывается с выбранным количеством', () => {
  const ws = workspace();
  const results = localSearchProducts(ws, 'сыр');
  assert.equal(results.length, 1);
  assert.equal(results[0].chainsCount, 1);
  const board = buildBoardClient(ws, 1, null);
  assert.equal(board.chosenVariant?.total, 525);
  assert.equal(board.chosenVariant?.stores[0].store_code, 'magnit');
  assert.equal(board.chosenVariant?.stores[0].lines[0].qty, 0.7);
  const legacy = availableSearchResult({...results[0], prices: {...results[0].prices,
    vprok: {...base, store_code: 'vprok'}}, chainsCount: 2, small: 'в 2 сетях'});
  assert.equal(legacy.chainsCount, 1);
  assert.deepEqual(Object.keys(legacy.prices), ['magnit']);
});

test('оба поиска явно показывают цену за кг, а не бесплатный товар', () => {
  const ws = workspace();
  const result = localSearchProducts(ws, 'сыр')[0];
  const picker = renderToStaticMarkup(React.createElement(StoreProductPicker, {
    ws, code: 'magnit', name: 'Магнит', quantities: new Map(), choose: () => {}, close: () => {},
    replacing: { product_id: 2, name: 'Сыр', qty: 0.7, unit: 'kg', photo: null, weight_g: null },
    confirmingId: null, error: '', changeQuery: () => {},
  }));
  assert.match(picker, /750/);
  assert.match(picker, /\/кг/);
  const overlay = renderToStaticMarkup(React.createElement(SearchOverlaySheet, {
    open: true, ws, query: 'сыр', searching: false, searchError: '', results: [result], habits: [],
    replacing: null, targetStoreCode: 'magnit', targetStoreName: 'Магнит', scopeStoreCodes: ['magnit'],
    replacementEmpty: '', inBasketMap: new Map(), confirmingId: null,
    storeNameByCode: new Map([['magnit', 'Магнит']]), onQueryChange: () => {}, onRetry: () => {},
    onClose: () => {}, onAddProduct: () => {}, onAddHabit: () => {}, onStepQty: () => {},
    onChooseReplacement: () => {},
  }));
  assert.match(overlay, /750/);
  assert.match(overlay, /\/кг/);
});

test('фасованный товар показывает цену упаковки и её вес', () => {
  const ws = workspace();
  ws.prices['1'].magnit = {...base, unit: 'pcs', weight_g: 400, price: 300};
  const picker = renderToStaticMarkup(React.createElement(StoreProductPicker, {
    ws, code: 'magnit', name: 'Магнит', quantities: new Map(), choose: () => {}, close: () => {},
    replacing: { product_id: 2, name: 'Сыр', qty: 0.7, unit: 'kg', photo: null, weight_g: null },
    confirmingId: null, error: '', changeQuery: () => {},
  }));
  assert.match(picker, /300/);
  assert.match(picker, /\/уп\. 400 г/);
  assert.doesNotMatch(picker, /\/кг/);
  const result = localSearchProducts(ws, 'сыр')[0];
  const overlay = renderToStaticMarkup(React.createElement(SearchOverlaySheet, {
    open: true, ws, query: 'сыр', searching: false, searchError: '', results: [result], habits: [],
    replacing: null, targetStoreCode: 'magnit', targetStoreName: 'Магнит', scopeStoreCodes: ['magnit'],
    replacementEmpty: '', inBasketMap: new Map(), confirmingId: null,
    storeNameByCode: new Map([['magnit', 'Магнит']]), onQueryChange: () => {}, onRetry: () => {},
    onClose: () => {}, onAddProduct: () => {}, onAddHabit: () => {}, onStepQty: () => {},
    onChooseReplacement: () => {},
  }));
  assert.match(overlay, /300/);
  assert.match(overlay, /\/уп\. 400 г/);
  assert.doesNotMatch(overlay, /\/кг/);
});

test('таблица цен различает килограмм, упаковку и недоступную цену', () => {
  const ws = workspace();
  const view = (isDesktop: boolean) => renderToStaticMarkup(React.createElement(PricesScreen, {
    ws, isDesktop, items: [], onUpdateQty: () => {}, onOpenBasket: () => {}, onOpenSettings: () => {},
  }));
  for (const isDesktop of [true, false]) {
    const html = view(isDesktop);
    assert.match(html, /750/);
    assert.match(html, /\/кг/);
    assert.match(html, / best/);
  }
  ws.stores.push({...ws.stores[0], code: 'lenta', name: 'Лента', id: 2});
  ws.prices['1'].lenta = {...base, store_code: 'lenta', unit: 'pcs', price: 300, weight_g: 400};
  for (const isDesktop of [true, false]) {
    const html = view(isDesktop);
    assert.match(html, /750/);
    assert.match(html, /300/);
    assert.match(html, /\/уп\. 400 г/);
    assert.doesNotMatch(html, / best/);
  }
  ws.prices['1'].magnit = {...base, expires_at_ms: Date.now() - 10};
  ws.prices['1'].lenta.price = 0;
  assert.match(view(false), /Нет свежих цен/);
  for (const isDesktop of [true, false]) {
    assert.doesNotMatch(view(isDesktop), /750| best/);
  }
});
