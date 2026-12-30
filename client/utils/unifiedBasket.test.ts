import test from 'node:test';
import assert from 'node:assert/strict';
import { nameWithPack } from '../../src/shared/packSize';
import {
  buildVariantOptions,
  chargedQuantity,
  addTopupToBasket,
  getStoreThresholdInfo,
  getStoreTopupSuggestions,
  pluralGoods,
  pluralGoodsGenitive,
  pluralOrders,
} from './unifiedBasket';
import type { ClientBoard, WorkspaceSnapshot } from '../types';
import type { Store, StoreBreakdown, Variant } from '../../src/types';

test('price cards and the shopping list show the pack once, using the evidence for this product', () => {
  assert.equal(nameWithPack('Сок', 'pcs', 1400, 'Сок яблочный 1,4 л'), 'Сок 1,4 л');
  assert.equal(nameWithPack('Майонез 200мл', 'pcs', 200), 'Майонез 200мл');
  assert.equal(nameWithPack('Майонез', 'pcs', 200, 'Майонез 200 г', 'Майонез 200 мл'), 'Майонез');
  assert.equal(nameWithPack('Напиток', 'pcs', 200, 'Напиток 2 × 200 мл'), 'Напиток');
  assert.equal(nameWithPack('Яблоки', 'kg', 400), 'Яблоки');
  assert.equal(nameWithPack('Сыр', 'pcs', 400), 'Сыр 400 г');
});

test('Russian pluralization uses товар/товара/товаров cleanly', () => {
  assert.equal(pluralGoods(1), '1 товар');
  assert.equal(pluralGoods(2), '2 товара');
  assert.equal(pluralGoods(5), '5 товаров');
  assert.equal(pluralGoods(11), '11 товаров');
  assert.equal(pluralGoods(21), '21 товар');

  assert.equal(pluralGoodsGenitive(1), '1 товара');
  assert.equal(pluralGoodsGenitive(2), '2 товаров');
  assert.equal(pluralGoodsGenitive(11), '11 товаров');
  assert.equal(pluralGoodsGenitive(21), '21 товара');

  assert.equal(pluralOrders(1), '1 заказ');
  assert.equal(pluralOrders(2), '2 заказа');
  assert.equal(pluralOrders(5), '5 заказов');
});

test('buildVariantOptions aggregates delivery, discounts, cashback, segments, and min-order shortfalls', () => {
  const stores = new Map<string, Store>([
    [
      'magnit',
      { id: 1, code: 'magnit', name: 'Магнит', delivery_fee: 0, free_delivery_from: 1000, min_order: 500, connector_type: 'phone' },
    ],
    [
      'pyaterochka',
      { id: 2, code: 'pyaterochka', name: 'Пятёрочка', delivery_fee: 99, free_delivery_from: 1500, min_order: 500, connector_type: 'phone' },
    ],
  ]);

  const sbMagnit: StoreBreakdown = {
    store_code: 'magnit',
    store_name: 'Магнит',
    subtotal: 1000,
    delivery: 0,
    service_fee: 0,
    promo_discount: 50,
    promo_label: 'Акция',
    bonus_applied: 30,
    bonus_available: 30,
    discount: 45,
    total: 875,
    card_id: 1,
    card_name: 'Тинькофф',
    offer_id: 1,
    lines: [],
    below_min_order: false,
    address_checked: 'Москва',
    live_verified: true,
  };

  const sbPyat: StoreBreakdown = {
    store_code: 'pyaterochka',
    store_name: 'Пятёрочка',
    subtotal: 600,
    delivery: 99,
    service_fee: 19,
    promo_discount: 0,
    promo_label: null,
    bonus_applied: 0,
    bonus_available: 0,
    discount: 10,
    total: 708,
    card_id: null,
    card_name: null,
    offer_id: null,
    lines: [],
    below_min_order: false,
    address_checked: null,
    live_verified: false,
  };

  const vSplit: Variant = {
    stores: [sbMagnit, sbPyat],
    total: 1583,
    baseline: 1700,
    penalty: 0,
    handover: 0,
    pack_extra: 0,
    missing_products: [],
    savings_rub: 117,
    savings_pct: 6.9,
    title: 'Магнит + Пятёрочка',
    effort_total: 1583,
  };

  const vSingleMissing: Variant = {
    stores: [{ ...sbPyat, subtotal: 400, total: 499, below_min_order: true }],
    total: 499,
    baseline: 1700,
    penalty: 0,
    handover: 0,
    pack_extra: 0,
    missing_products: ['Сыр', 'Масло'],
    savings_rub: 0,
    savings_pct: 0,
    title: 'Пятёрочка',
    effort_total: 900,
  };

  const board: ClientBoard = {
    places: [
      { n: 0, title: vSplit.title, total: 1583, codes: ['magnit', 'pyaterochka'], counts: [['magnit', 3], ['pyaterochka', 2]], lack: 0, of: 5, full: true, best: true, on: true, rank: 1, diff: 0, minOrderShortfall: 0 },
      { n: 1, title: vSingleMissing.title, total: 499, codes: ['pyaterochka'], counts: [['pyaterochka', 3]], lack: 2, of: 5, full: false, best: false, on: false, rank: 2, diff: -1084, minOrderShortfall: 100 },
    ],
    morePlaces: [],
    allVariants: [vSplit, vSingleMissing],
    chosenVariant: vSplit,
    bestIndex: 0,
    onIndex: 0,
    baseline: 1700,
    positions: 5,
    pricesByPid: {},
    when: '12:00',
  };

  const opts = buildVariantOptions(board, 5, stores);
  assert.equal(opts.length, 2);

  assert.equal(opts[0].isBest, true);
  assert.equal(opts[0].title, 'Магнит + Пятёрочка');
  assert.equal(opts[0].shortBarTitle, '2 заказа · Магнит + Пятёрочка');
  assert.equal(opts[1].title, 'Пятёрочка');
  assert.equal(opts[1].shortBarTitle, 'Пятёрочка');
  assert.equal(opts[0].why, 'Все товары в нескольких заказах');
  assert.equal(opts[0].have, 5);
  assert.equal(opts[0].delivery, 118); // 99 + 19 service_fee
  assert.equal(opts[0].savingsTotal, 80); // 50 promo + 30 bonus
  assert.equal(opts[0].cashback, 55); // 45 + 10
  assert.equal(opts[0].segments.length, 2);

  assert.equal(opts[1].have, 3);
  assert.equal(opts[1].lack, 2);
  assert.equal(opts[1].minOrderShortfall, 100);
});

test('getStoreThresholdInfo prioritizes min_order over free_delivery_from', () => {
  const store: Store = {
    id: 1,
    code: 'pyaterochka',
    name: 'Пятёрочка',
    delivery_fee: 99,
    free_delivery_from: 1500,
    min_order: 600,
    connector_type: 'phone',
  };

  const belowMin = getStoreThresholdInfo(
    {
      store_code: 'pyaterochka',
      store_name: 'Пятёрочка',
      subtotal: 450,
      delivery: 99,
      service_fee: 0,
      promo_discount: 0,
      promo_label: null,
      bonus_applied: 0,
      bonus_available: 0,
      discount: 0,
      total: 549,
      card_id: null,
      card_name: null,
      offer_id: null,
      lines: [],
      below_min_order: true,
      address_checked: null,
      live_verified: false,
    },
    store
  );
  assert.equal(belowMin?.type, 'min');
  assert.equal(belowMin?.shortfall, 150);

  const belowFree = getStoreThresholdInfo(
    {
      store_code: 'pyaterochka',
      store_name: 'Пятёрочка',
      subtotal: 1000,
      delivery: 99,
      service_fee: 0,
      promo_discount: 0,
      promo_label: null,
      bonus_applied: 0,
      bonus_available: 0,
      discount: 0,
      total: 1099,
      card_id: null,
      card_name: null,
      offer_id: null,
      lines: [],
      below_min_order: false,
      address_checked: null,
      live_verified: false,
    },
    store
  );
  assert.equal(belowFree?.type, 'free');
  assert.equal(belowFree?.shortfall, 500);
});

test('минимальный заказ из живой корзины важнее настройки магазина', () => {
  const store = { id: 1, code: 'magnit', name: 'Магнит', delivery_fee: 0,
    free_delivery_from: 0, min_order: 1000, connector_type: 'phone' } as Store;
  const part = { store_code: 'magnit', subtotal: 800, below_min_order: true,
    min_order_effective: 1200, delivery: 0 } as StoreBreakdown;
  const threshold = getStoreThresholdInfo(part, store);
  assert.equal(threshold?.type, 'min');
  assert.equal(threshold?.target, 1200);
  assert.equal(threshold?.shortfall, 400);
  assert.equal(getStoreThresholdInfo({...part, min_order_effective: undefined}, store)?.shortfall, 200);
  assert.equal(getStoreThresholdInfo({...part, below_min_order: false}, store), null);
});

test('добор предлагает действительную цену одной упаковки или килограмма', () => {
  const snap = {store_code: 'magnit', sku: '1', raw_name: 'Товар', price: 300, unit: 'pcs',
    weight_g: 400, price_per_kg: null, in_stock: true, source: 'live',
    fetched_at: new Date().toISOString(), expires_at_ms: Date.now() + 60_000};
  const product = (id: number, name: string, unit = 'kg') =>
    ({id, name, unit, weight_g: null, active: true});
  const ws = {
    isDemo: false,
    products: [product(1, 'Сыр'), product(2, 'Весовой'), product(3, 'Нет в наличии'),
      product(4, 'Устаревший'), product(5, 'Справочный'), product(6, 'Неизвестная фасовка'),
      product(7, 'Цена за кг'), product(8, 'Порция Ленты'), product(9, 'Дробный вес упаковки')],
    history: [],
    prices: {
      '1': {magnit: {...snap}},
      '2': {magnit: {...snap, unit: 'kg', weight_g: null, price: 750}},
      '3': {magnit: {...snap, in_stock: false}},
      '4': {magnit: {...snap, expires_at_ms: Date.now() - 1}},
      '5': {magnit: {...snap, source: 'fallback'}},
      '6': {magnit: {...snap, unit: 'pcs', weight_g: null}},
      '7': {magnit: {...snap, unit: 'kg', weight_g: null, price: 0, price_per_kg: 800}},
      '8': {lenta: {...snap, store_code: 'lenta', unit: 'kg', weight_g: 300,
        price: 225, price_per_kg: 750}},
      '9': {magnit: {...snap, weight_g: 400.5}},
    },
  } as unknown as WorkspaceSnapshot;
  const suggestions = getStoreTopupSuggestions('magnit', 200, ws, new Set(), 20);
  assert.deepEqual(suggestions.map(x => x.id).sort(), [1, 2, 7]);
  const pack = suggestions.find(x => x.id === 1)!;
  assert.deepEqual([pack.qty, pack.quantityLabel, pack.price], [0.4, '1 уп. (400 г)', 300]);
  const bulk = suggestions.find(x => x.id === 2)!;
  assert.deepEqual([bulk.qty, bulk.quantityLabel, bulk.price], [1, '1 кг', 750]);
  assert.equal(suggestions.find(x => x.id === 7)?.price, 800);
  const portion = getStoreTopupSuggestions('lenta', 200, ws, new Set())[0];
  assert.deepEqual([portion.qty, portion.quantityLabel, portion.price], [0.3, '0,3 кг', 225]);
  assert.equal(getStoreTopupSuggestions('magnit', 200, ws, new Set([1]), 20).some(x => x.id === 1), false);

  const added = addTopupToBasket([], 5, pack, 'magnit');
  assert.deepEqual(added, [{basket_id: 5, product_id: 1, qty: 0.4, preferred_store: 'magnit'}]);
  assert.equal(addTopupToBasket(added, 5, pack, 'magnit')[0].qty, 0.8);
});


test('подпись к сумме строки отражает оплачиваемое количество и точную фасовку', () => {
  assert.equal(chargedQuantity({ unit: 'pcs', qty: 2, weight_g: null }), '2 шт');
  assert.equal(chargedQuantity({ unit: 'pcs', qty: 1.3, weight_g: 250 }), '2 × 250 г');
  assert.equal(chargedQuantity({ unit: 'pcs', qty: 1, weight_g: 1250 }), '1,25 кг');
  assert.equal(chargedQuantity({ unit: 'kg', qty: 0.9, weight_g: 300 }), '0,9 кг');
});

test('в подписи к цене указан объём с упаковки', () => {
  const mayo = { unit: 'pcs' as const, qty: 1, name: 'Майонез СЛОБОДА Провансаль Оливковый 67%, 200мл', weight_g: 200 };
  assert.equal(chargedQuantity(mayo), '200 мл');
  assert.equal(chargedQuantity({ ...mayo, name: 'Майонез', sourceName: mayo.name }), '200 мл');
  assert.equal(chargedQuantity({ ...mayo, name: 'Майонез' }, 'Майонез 200 мл'), '200 мл');
  assert.equal(chargedQuantity({ ...mayo, name: 'Майонез 200 г' }, 'Майонез 200 мл'), '1 шт');
  assert.equal(chargedQuantity({ ...mayo, name: 'Напиток 2 шт. x 200 мл' }), '1 шт');
  assert.equal(chargedQuantity({ ...mayo, name: 'Масло рафинированное, 1л', weight_g: 1000 }), '1 л');
  assert.equal(chargedQuantity({ ...mayo, name: 'Молоко 2,5%, 1,4 Л', weight_g: 1400, qty: 2 }), '2 × 1,4 л');
  assert.equal(chargedQuantity({ ...mayo, name: 'Кефир 3,2%, 930г', weight_g: 930 }), '930 г');
});

test('подпись проверяет размер, для неоднозначных упаковок показывает только число штук', () => {
  const item = { unit: 'pcs' as const, qty: 2, weight_g: 500 };
  for (const name of ['Вода 2×500мл', 'Вода 500 мл х 6', 'Набор 6x0,5 L', 'Сок 0,7 л',
    'Гель 500 г/500 мл', 'Коктейль 0,5 л + 100 мл']) {
    assert.equal(chargedQuantity({ ...item, name }), '2 шт', name);
  }
  for (const name of ['Вода 0.5\u00a0L', 'Сок 500\u202fML', 'Напиток 0,5 литра', 'Сок 500 мл (0,5 л)']) {
    assert.equal(chargedQuantity({ ...item, name }), '2 × 500 мл', name);
  }
  assert.equal(chargedQuantity({ ...item, name: 'Крупа 500 г, 12 лет бренду' }), '2 × 500 г');
  assert.equal(chargedQuantity({ ...item, name: 'Сок 1 000 мл', weight_g: 1000 }), '2 × 1 л');
});
