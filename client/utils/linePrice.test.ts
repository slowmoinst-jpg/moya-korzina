import test from 'node:test';
import assert from 'node:assert/strict';
import { linePrice } from './linePrice';

const weighed = {unit: 'kg' as const, weight_g: null};
const piece = (weight: number | null) => ({unit: 'pcs' as const, weight_g: weight});
const price = (extra: Record<string, unknown> = {}) => ({
  price: 300, unit: 'pcs' as 'pcs' | 'kg' | null, weight_g: null as number | null,
  price_per_kg: null as number | null, raw_name: 'Товар', ...extra,
});

test('вес в целых упаковках, даже если сеть дополнительно даёт цену килограмма', () => {
  assert.equal(linePrice(weighed, 0.7, price({weight_g: 400, price_per_kg: 750}), 'magnit')?.value, 600);
  assert.equal(linePrice(weighed, 2, price({weight_g: 500}), 'magnit')?.value, 1200);
  assert.equal(linePrice(weighed, 0.3, price({weight_g: 1000, price: 700}), 'magnit')?.value, 700);
  assert.equal(linePrice(weighed, 0.7, price(), 'magnit'), null);
});

test('вес после округления до целой упаковки виден рядом с заказанным', () => {
  const cheese = linePrice(weighed, 0.7, price({weight_g: 400, price_per_kg: 750}), 'magnit')!;
  assert.equal(cheese.note, '2 уп. по 400 г — 800 г вместо 700 г');
  assert.equal(cheese.value, 600);
  assert.equal(linePrice(weighed, 0.3, price({weight_g: 1000}), 'magnit')?.note,
    '1 уп. 1 кг вместо 300 г');
  assert.equal(linePrice(weighed, 1.1, price({weight_g: 400}), 'magnit')?.note,
    '3 уп. по 400 г — 1,2 кг вместо 1,1 кг');
  assert.equal(linePrice(weighed, 0.1 + 0.2, price({weight_g: 125}), 'magnit')?.note,
    '3 уп. по 125 г — 375 г вместо 300 г');
  assert.equal(linePrice(weighed, 0.8, price({weight_g: 400}), 'magnit')?.note,
    '0,8 кг — 2 уп. по 400 г');
});

test('весовые цены и фасованные порции Ленты', () => {
  const loose = price({unit: 'kg', price: 225, price_per_kg: 750, weight_g: 300});
  assert.equal(linePrice(weighed, 0.7, loose, 'lenta')?.value, 675);
  assert.equal(linePrice(weighed, 0.7, loose, 'magnit')?.value, 525);
  assert.equal(linePrice(piece(230), 1, loose, 'lenta')?.value, 225);
  assert.equal(linePrice(piece(200), 1, {...loose, weight_g: null}, 'magnit')?.value, 150);
  assert.equal(linePrice(piece(null), 3, {...loose, weight_g: null}, 'magnit'), null);
});

test('штучный товар округляется до целых и разница фасовок влияет лишь на выбор', () => {
  const result = linePrice(piece(1000), 2, price({price: 90, weight_g: 800}), 'magnit')!;
  assert.equal(result.value, 180);
  assert.equal(result.adjust, 45);
  assert.match(result.note!, /800.*1000/);
  assert.equal(linePrice(piece(1000), 1.3, price({price: 90, weight_g: 1000}), 'magnit')?.value, 180);
});

test('неизвестная единица и весовая метка в названии совпадают с серверной логикой', () => {
  assert.equal(linePrice(weighed, 0.7, price({unit: null}), 'magnit')?.value, 210);
  assert.equal(linePrice(weighed, 0.7, price({unit: null, raw_name: 'Сыр весовой', price_per_kg: 700}), 'magnit')?.value, 490);
  assert.equal(linePrice(weighed, 0.7, price({unit: 'pcs', raw_name: 'Сыр 1 кг'}), 'magnit'), null);
});

test('округление копеек совпадает с round(value, 2) сервера', () => {
  assert.equal(linePrice(weighed, 1, price({unit: 'kg', price: 2.675}), 'magnit')?.value, 2.67);
  assert.equal(linePrice(weighed, 1, price({unit: 'kg', price: 2.625}), 'magnit')?.value, 2.62);
  assert.equal(linePrice(weighed, 1, price({unit: 'kg', price: 3.375}), 'magnit')?.value, 3.38);
});

test('ноль без цены не считается бесплатным, но цена за кг развеса работает', () => {
  assert.equal(linePrice(piece(null), 1, price({price: 0}), 'magnit'), null);
  assert.equal(linePrice(weighed, 0.7, price({price: 0, unit: 'kg', price_per_kg: 750}), 'magnit')?.value, 525);
  assert.equal(linePrice(weighed, 0.7, price({price: 0, unit: 'pcs', weight_g: 400, price_per_kg: 750}), 'magnit'), null);
});
