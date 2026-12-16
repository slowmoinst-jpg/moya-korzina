import test from 'node:test';
import assert from 'node:assert/strict';
import { buildVariantOptions } from './unifiedBasket';
import type { ClientBoard } from '../types';
import type { Store, Variant } from '../../src/types';

function makeVariant(codes: string[], names: string[], total: number, missing: string[]): Variant {
  return {
    title: names.join(' + '),
    stores: codes.map((code, i) => ({
      store_id: i + 1,
      store_code: code,
      store_name: names[i],
      lines: [],
      subtotal: total / codes.length,
      delivery: 0,
      service_fee: 0,
      promo_discount: 0,
      promo_label: null,
      bonus_applied: 0,
      bonus_available: 0,
      card_name: null,
      discount: 0,
      total: total / codes.length,
      below_min_order: false,
      live_verified: false,
      address_checked: null,
    })),
    total,
    delivery: 0,
    service_fee: 0,
    promo_discount: 0,
    bonus_applied: 0,
    discount: 0,
    savings: 0,
    missing_products: missing,
    score: total,
  };
}

test('buildVariantOptions keeps multi-store titles clean and avoids misleading completeness claim', () => {
  const storesByCode = new Map<string, Store>([
    ['lenta', { id: 1, code: 'lenta', name: 'Лента', delivery_fee: 0, free_delivery_from: 0, min_order: 500, connector_type: 'lenta' }],
    ['magnit', { id: 2, code: 'magnit', name: 'Магнит', delivery_fee: 0, free_delivery_from: 0, min_order: 500, connector_type: 'magnit' }],
    ['vkusvill', { id: 3, code: 'vkusvill', name: 'ВкусВилл', delivery_fee: 0, free_delivery_from: 0, min_order: 500, connector_type: 'vkusvill' }],
  ]);

  const vSingle = makeVariant(['lenta'], ['Лента'], 3234, ['Масло']);
  const vSplit = makeVariant(['magnit', 'vkusvill'], ['Магнит', 'ВкусВилл'], 3009, ['Масло']);
  const vLess = makeVariant(['vkusvill'], ['ВкусВилл'], 3411, ['Масло', 'Сыр']);

  const board = {
    places: [
      { n: 0, title: 'Лента', total: 3234, codes: ['lenta'], counts: [['lenta', 15]], lack: 1, of: 16, full: false, best: true, on: true, rank: 1, diff: 0, minOrderShortfall: 0 },
      { n: 1, title: 'Магнит + ВкусВилл', total: 3009, codes: ['magnit', 'vkusvill'], counts: [['magnit', 8], ['vkusvill', 7]], lack: 1, of: 16, full: false, best: false, on: false, rank: 2, diff: -225, minOrderShortfall: 0 },
      { n: 2, title: 'ВкусВилл', total: 3411, codes: ['vkusvill'], counts: [['vkusvill', 14]], lack: 2, of: 16, full: false, best: false, on: false, rank: 3, diff: 177, minOrderShortfall: 0 },
    ],
    morePlaces: [],
    allVariants: [vSingle, vSplit, vLess],
    chosenVariant: vSingle,
    bestIndex: 0,
    onIndex: 0,
    baseline: 3691,
    positions: 16,
    pricesByPid: {},
    when: '12:00',
  } as ClientBoard;

  const opts = buildVariantOptions(board, 16, storesByCode);
  assert.equal(opts.length, 3);
  // Multi-store title must NOT carry a redundant "2 заказа · " prefix
  assert.equal(opts[1].title, 'Магнит + ВкусВилл');
  // Best single-store variant should explain "Один заказ без деления", not "Наиболее полная корзина"
  assert.ok(opts[0].why.includes('Один заказ без деления'), `Unexpected why: ${opts[0].why}`);
  // bestLack is exposed so UI can distinguish equal-coverage cheaper split vs strictly fewer items
  assert.equal(opts[1].bestLack, 1);
  assert.equal(opts[1].lack, 1);
  assert.equal(opts[1].diffFromBest, -225);
  assert.equal(opts[2].lack, 2);
});
