import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { CheckoutDialog } from './CheckoutDialog';
import { openCartForReview } from '../utils/checkout';
import { KorzinaBridge } from '../device';
import type { WorkspaceSnapshot } from '../types';
import type { StoreCartQuote, Variant } from '../../src/types';

const stamp = 'basket-stamp';
const quote = {
  store_code: 'pyaterochka', stamp, basket_id: 1, status: 'ready', available_count: 1, total_count: 1,
  missing_names: [], items_confirmed: false, totals_usable: false, has_extra_items: true,
  expires_at_ms: Date.now() + 60000, cart_link: null,
} as StoreCartQuote;
const line = { product_id: 1, product_name: 'Молоко', qty: 1, unit: 'pcs', price: 100 };
const part = { store_code: 'pyaterochka', store_name: 'Пятёрочка', lines: [line],
  subtotal: 100, total: 100, discount: 0, delivery: 0 };
const variant = { stores: [part], missing_products: [] } as unknown as Variant;
const ws = {
  phone: 'fixture', isDemo: false, address: 'Тестовый адрес', basketStamp: stamp,
  products: [{ id: 1, name: 'Молоко', unit: 'pcs' }], prices: {},
  stores: [{ id: 1, code: 'pyaterochka', name: 'Пятёрочка', min_order: 0, free_delivery_from: 0 }],
  connections: { pyaterochka: { connected: true, again: false, mode: 'session' } },
  storeQuotes: { pyaterochka: quote },
} as unknown as WorkspaceSnapshot;

test('a blocked shop shows only its own list, with no transfer or checkout action', () => {
  const choice = { ...variant, stores: [
    { ...part, lines: [{ ...line, qty: 2, note: 'Две упаковки' }] },
    { ...part, store_code: 'lenta', store_name: 'Лента', lines: [{ ...line, product_id: 2, product_name: 'Рис' }] },
  ] } as unknown as Variant;
  const render = (listOnly: string) => renderToStaticMarkup(React.createElement(CheckoutDialog, {
    ws, variant: choice, basket: 1, listOnly,
    close: () => {}, login: () => {}, settings: () => {}, refresh: async () => 'read',
  }));
  const html = render('pyaterochka');
  assert.match(html, /Список покупок/);
  assert.match(html, /Пятёрочка/);
  assert.match(html, /Молоко — 2\s*шт.*Две упаковки/);
  assert.match(html, /Скопировать список/);
  assert.doesNotMatch(html, /Рис|Лента|Тестовый адрес|Собрать|Открыть корзину|Распределить|Войти в магазин/);
  assert.match(render('lenta'), /Рис/);
  const changed = render('dixy');
  assert.match(changed, /Список изменился/);
  assert.doesNotMatch(changed, /Скопировать список|Молоко|Рис/);
});

test('a current extra-item report offers cart review without ordering', () => {
  const calls: unknown[][] = [];
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'window');
  Object.defineProperty(globalThis, 'window', { configurable: true, value: {
    Korzina: {
      openStore: (...args: unknown[]) => { calls.push(['openStore', ...args]); return true; },
      ordered: (...args: unknown[]) => { calls.push(['ordered', ...args]); return true; },
      loginForCheckout: () => true,
    },
  } });
  try {
    const render = (snapshot: WorkspaceSnapshot, choice: Variant) => renderToStaticMarkup(
      React.createElement(CheckoutDialog, { ws: snapshot, variant: choice, basket: 1,
        close: () => {}, login: () => {}, settings: () => {}, refresh: async () => 'read' }),
    );
    const html = render(ws, variant);
    assert.match(html, /В корзине магазина есть товары сверх списка/);
    assert.match(html, /Проверить в магазине/);
    assert.doesNotMatch(html, /В отчёте есть все позиции/);
    assert.equal(openCartForReview('pyaterochka', [{ product_id: 1, qty: 1 }], 1), true);
    assert.deepEqual(calls, [['openStore', 'pyaterochka', JSON.stringify({
      lines: [{ product_id: 1, qty: 1 }], link: null, ready: true, basket: 1,
    })]]);

    const stale = { ...ws, storeQuotes: { pyaterochka: { ...quote, stamp: 'old' } } };
    assert.doesNotMatch(render(stale, variant), /товары сверх списка/);
    const demo = { ...ws, isDemo: true };
    assert.doesNotMatch(render(demo, variant), /товары сверх списка/);
    const second = { ...part, store_code: 'magnit', store_name: 'Магнит' };
    const split = { ...variant, stores: [part, second] } as Variant;
    const splitWs = { ...ws, connections: { ...ws.connections,
      magnit: { connected: true, again: false, mode: 'session' as const } } };
    const splitHtml = render(splitWs, split);
    assert.match(splitHtml, /Распределить по магазинам/);
    assert.match(splitHtml, /Проверить в магазине/);
    const confirmed = { ...quote, has_extra_items: false, items_confirmed: true };
    for (const other of [
      { ...confirmed, basket_id: 2 },
      { ...confirmed, store_code: 'magnit' },
      { ...confirmed, expires_at_ms: Date.now() - 1 },
    ]) {
      assert.doesNotMatch(render({ ...ws, storeQuotes: { pyaterochka: other } }, variant),
        /В отчёте есть все позиции/);
    }
  } finally {
    if (previous) Object.defineProperty(globalThis, 'window', previous);
    else Reflect.deleteProperty(globalThis, 'window');
  }
});

test('Дикси separates the cart amount from paid delivery only for a complete network price', () => {
  const dixy = { ...part, store_code: 'dixy', store_name: 'Дикси', subtotal: 169.99,
    total: 297.99, network_total: 297.99, cart_subtotal: 198.99, delivery_known: true, delivery: 99, service_fee: 29 };
  const render = (overrides: Partial<Variant['stores'][number]>) => renderToStaticMarkup(
    React.createElement(CheckoutDialog, { ws, basket: 1,
      variant: { ...variant, stores: [{ ...dixy, ...overrides }] } as Variant,
      close: () => {}, login: () => {}, settings: () => {}, refresh: async () => 'read' }),
  ).replaceAll('\u00a0', ' ');
  const html = render({});
  assert.match(html, /С доставкой 297,99 ₽/);
  assert.match(html, /В корзине 198,99 ₽ · Доставка 99,00 ₽/);
  for (const patch of [{ cart_subtotal: null }, { cart_subtotal: 199.99 },
    { delivery_known: false }, { delivery: 0 }, { delivery: 350 },
    { network_total: null }, { store_code: 'magnit' }]) {
    assert.doesNotMatch(render(patch), /С доставкой|В корзине 198,99/);
  }
});

test('order warnings ignore missing bridge, malformed data and retired stores', () => {
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const bridge: {orderWarnings?: (selection: string) => string} = {};
  Object.defineProperty(globalThis, 'window', { configurable: true, value: {Korzina: bridge} });
  try {
    assert.deepEqual(KorzinaBridge.orderWarnings('current'), []);
    bridge.orderWarnings = selection => selection === 'current'
      ? JSON.stringify(['pyaterochka', 'vprok', 5]) : '[]';
    assert.deepEqual(KorzinaBridge.orderWarnings('current'), ['pyaterochka']);
    assert.deepEqual(KorzinaBridge.orderWarnings('old'), []);
    bridge.orderWarnings = () => '{';
    assert.deepEqual(KorzinaBridge.orderWarnings('current'), []);
    bridge.orderWarnings = () => '{"pyaterochka":true}';
    assert.deepEqual(KorzinaBridge.orderWarnings('current'), []);
    bridge.orderWarnings = () => { throw new Error('bridge unavailable'); };
    assert.deepEqual(KorzinaBridge.orderWarnings('current'), []);
  } finally {
    if (previous) Object.defineProperty(globalThis, 'window', previous);
    else Reflect.deleteProperty(globalThis, 'window');
  }
});
