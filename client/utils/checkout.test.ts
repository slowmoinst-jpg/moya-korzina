import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { ReceiptBottomSheet } from '../components/BasketSheets';
import type { StoreCartQuote, StoreConnection, Variant } from '../../src/types';
import type { WorkspaceSnapshot } from '../types';
import { minimumsAfterEdit, connected, confirmedCart, currentLink, orderLines, shoppingLine, storeKey, storeLink, transferWarnings } from './checkout';

const stamp = '010203040506';
const url = 'https://lenta.com/basket/?share_id=test';
const quote = {
  store_code: 'lenta', stamp, status: 'ready', available_count: 2, total_count: 2,
  missing_names: [], items_confirmed: true, totals_usable: false, cart_link: url,
} as unknown as StoreCartQuote;

test('a saved preference does not prove a usable login', () => {
  const account: StoreConnection = { store_code: 'lenta', connected: true, again: false, last: null, mode: 'session' };
  assert.equal(connected(account), true);
  assert.equal(connected({ ...account, again: true }), false);
  assert.equal(connected({ ...account, mode: 'manual' }), false);
  assert.equal(connected({ ...account, connected: false }), false);
  assert.equal(connected(undefined), false);
});

test('a link must match the shop, the current list and the selected items', () => {
  assert.equal(currentLink('lenta', quote, stamp, false, 2), url);
  assert.equal(currentLink('lenta', quote, stamp, true, 2), null);
  assert.equal(currentLink('lenta', quote, stamp, false, 1), null);
  assert.equal(currentLink('lenta', quote, 'old', false), null);
  assert.equal(currentLink('lenta', { ...quote, store_code: 'magnit' }, stamp, false), null);
  assert.equal(currentLink('lenta', { ...quote, missing_names: ['Рис'] }, stamp, false, 2), null);
  assert.equal(currentLink('vkusvill', { ...quote, store_code: 'vkusvill', total_count: 21,
    cart_link: 'https://vkusvill.ru/cart/' }, stamp, false, 21), null);
  assert.equal(currentLink('lenta', { ...quote, total_count: 101 }, stamp, false, 101), null);
});

test('shop links only navigate to the corresponding HTTPS domain', () => {
  for (const unsafe of ['http://lenta.com/cart', 'https://lenta.com.example.org/', 'https://lenta.com@other.test/',
                        'https://other.test@lenta.com/', 'https://lenta.com:4444/cart', '/cart', 'file:///cart']) {
    assert.equal(storeLink('lenta', unsafe), null);
  }
  assert.equal(storeLink('lenta', 'https://www.lenta.com/cart'), 'https://www.lenta.com/cart');
  assert.equal(storeLink('unknown', url), null);
});

test('the shop can confirm the contents without confirming the total, and vice versa', () => {
  assert.equal(confirmedCart(quote, stamp, 2), true);
  assert.equal(confirmedCart({ ...quote, items_confirmed: false, totals_usable: true }, stamp, 2), false);
  assert.equal(confirmedCart(quote, 'old', 2), false);
  assert.equal(confirmedCart(quote, stamp, 1), false);
  assert.equal(confirmedCart({ ...quote, status: 'error' }, stamp, 2), false);
  assert.equal(confirmedCart({ ...quote, missing_names: ['Рис'] }, stamp, 2), false);
});

test('changing the ranking preserves the store choice and each basket receives its own lines', () => {
  const v = { stores: [
    { store_code: 'vkusvill', lines: [{ product_id: 3, product_name: 'Яблоки', qty: 0.7, unit: 'kg' }] },
    { store_code: 'lenta', lines: [{ product_id: 17, product_name: 'Сок', qty: 2, unit: 'pcs' }] },
  ] } as Variant;
  assert.equal(storeKey(v), 'lenta+vkusvill');
  assert.equal(storeKey(v), storeKey({ ...v, stores: v.stores.slice().reverse() }));
  assert.deepEqual(orderLines(v), {
    lenta: [{ product_id: 17, name: 'Сок', qty: 2, unit: 'pcs' }],
    vkusvill: [{ product_id: 3, name: 'Яблоки', qty: 0.7, unit: 'kg' }],
  });
});

test('checkout distinguishes pack sizes and always includes the quantity', () => {
  const item = { product_name: 'Творог', qty: 2, unit: 'pcs' };
  assert.equal(shoppingLine(item, 200), 'Творог 200 г — 2 шт');
  assert.equal(shoppingLine(item, 400), 'Творог 400 г — 2 шт');
  assert.equal(shoppingLine({ ...item, product_name: 'Творог 400 г' }, 400), 'Творог 400 г — 2 шт');
  assert.equal(shoppingLine({ ...item, product_name: 'Сок 1 л' }, 1000), 'Сок 1 л — 2 шт');
  assert.equal(shoppingLine({ ...item, product_name: 'Сыр', unit: 'kg' }, 200), 'Сыр — 2 кг');
});

test('добор сохраняет только свежий минимум этого магазина по текущему адресу', () => {
  const ws = { phone: 'demo', address: 'Москва', point: [55.7, 37.6], lastBasketId: 1, basketStamp: stamp,
    storeQuotes: { lenta: { ...quote, source: 'network', totals_usable: true,
      min_order: 1200, store_total: 800, expires_at_ms: 3000 } } } as unknown as WorkspaceSnapshot;
  const limits = { lenta: { amount: 1200, until: 3000 } };
  assert.deepEqual(minimumsAfterEdit(ws, ws, 2000), limits);
  const next = { ...ws, storeQuotes: {}, basketMinimums: limits, basketStamp: null };
  assert.deepEqual(minimumsAfterEdit(next, next, 2001), limits);
  assert.deepEqual(minimumsAfterEdit(next, next, 3000), {});
  for (const change of [{lastBasketId: 2}, {address: 'Казань'}, {point: null}, {phone: 'other'}]) {
    assert.deepEqual(minimumsAfterEdit(ws, { ...ws, ...change }, 2000), {});
  }
  assert.deepEqual(minimumsAfterEdit({...ws, basketStamp: 'old'}, ws, 2000), {});
});


test('checkout distinguishes loose weight, known packs and phone quantity limits', () => {
  const produce = { product_name: 'Слива', product_id: 7, unit: 'kg', qty: 0.7 };
  const part = (lines: typeof produce[]) => ({ store_code: 'magnit', lines } as Variant['stores'][number]);
  const prices = { '7': { magnit: { sku: '90007', unit: 'pcs', weight_g: 400 } } } as WorkspaceSnapshot['prices'];
  assert.match(transferWarnings(part([produce]), {}, true)[0], /Слива.*0,7 кг.*Проверьте вес/);
  assert.deepEqual(transferWarnings(part([produce]), prices, true), []);
  assert.match(transferWarnings(part([{ ...produce, qty: 12.1 }]), prices, true)[0], /до 30 штук/);
  const items = Array.from({ length: 61 }, (_, id) => ({ ...produce, unit: 'pcs', product_id: id, qty: 1 }));
  assert.match(transferWarnings(part(items), {}, true)[0], /до 60 позиций/);
  assert.deepEqual(transferWarnings(part(items), {}, false), []);
  const duplicate = { ...items[5], product_id: 7 };
  assert.deepEqual(transferWarnings(part([...items.slice(0, 60), duplicate]), prices, true), []);
  const pair = { ...prices, '8': prices['7'] };
  const sharedSku = [{...items[7], qty: 18}, {...items[8], qty: 17}];
  assert.match(transferWarnings(part(sharedSku), pair as WorkspaceSnapshot['prices'], true)[0], /до 30 штук/);
});

test('в раскрытом расчёте итог к оплате совпадает с суммой товаров до копейки', () => {
  const variant = { title: 'Магнит', total: 118.50, stores: [{
    store_code: 'magnit', store_name: 'Магнит', subtotal: 118.50, lines: [],
  }] } as unknown as Variant;
  const content = renderToStaticMarkup(React.createElement(ReceiptBottomSheet, {
    open: true, variant, when: 'сейчас', address: null, hasAnyBonuses: false,
    applyBonuses: false, onClose: () => {},
  }));
  assert.match(content, /ub-rc-total[^]*К оплате[^]*118,50/);
  assert.doesNotMatch(content, /119/);
});
