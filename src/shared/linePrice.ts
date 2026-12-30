import type { Product, StoreProductPrice, UnitType } from '../types.js';
import { comparisonSize, volumeOnly } from './packSize.js';

type Item = Pick<Product, 'unit' | 'weight_g'> & Partial<Pick<Product, 'name' | 'title'>> & {sourceName?: string};
type Price = Pick<StoreProductPrice, 'price' | 'weight_g' | 'price_per_kg' | 'raw_name'> & {
  unit: UnitType | null;
};

export interface LinePrice {
  value: number;
  adjust: number;
  note: string | null;
}

const grams = (value: number | null): number | null =>
  value != null && Number.isFinite(value) && value > 0 ? value : null;

// Python service.line_price uses round(value, 2), including ties-to-even when
// an exact half-kopeck is representable as a binary float (e.g. 2.625).
function serverRound(value: number): number {
  const magnitude = Math.abs(value);
  const eighths = magnitude * 8;
  if (Number.isSafeInteger(eighths) && eighths % 2 === 1) {
    const lower = Math.floor(magnitude * 100);
    const rounded = (lower + (lower % 2)) / 100;
    return value < 0 ? -rounded : rounded;
  }
  const result = Number(value.toFixed(2));
  return result === 0 ? 0 : result;
}

function soldByWeight(name: string): boolean {
  const raw = name.toLowerCase().replace(/ё/g, 'е')
    .replace(/\d+(?:[.,]\d+)?\s*(?:кг|kg|гр|мл|ml|г|g|л|l)(?![а-яa-z])/giu, ' ');
  return /(?:^|[^а-яa-z0-9_])(?:весов[а-яa-z0-9_]*|развес[а-яa-z0-9_]*|на\s+вес(?=$|[^а-яa-z0-9_])|вес(?=$|[^а-яa-z0-9_])|кг(?=$|[^а-яa-z]))/iu.test(raw);
}

const qtyText = (value: number) => String(value).replace('.', ',');

function weightText(grams: number): string {
  const g = Math.round(grams * 1000) / 1000;
  return g < 1000 ? `${qtyText(g)} г` : `${qtyText(g / 1000)} кг`;
}

function saleTerms(snap: Price, storeCode: string) {
  const rawUnit = (snap.unit || '').toLowerCase();
  const unit = rawUnit === 'кг' ? 'kg' : rawUnit;
  const size = grams(snap.weight_g);
  const pack = unit !== 'kg' ? size : null;
  const perKg = grams(snap.price_per_kg);
  const byWeight = pack === null && (perKg !== null || unit === 'kg' || soldByWeight(snap.raw_name || ''));
  const portion = byWeight && storeCode === 'lenta' ? size : null;
  return {unit, pack, perKg, byWeight, portion};
}

function incompatible(item: Item, snap: Price, terms: ReturnType<typeof saleTerms>): boolean {
  const {pack, portion, byWeight} = terms;
  const mass = portion ?? (item.unit === 'kg' ? pack : null);
  if (mass !== null && volumeOnly(mass, snap.raw_name)) return true;
  return item.unit !== 'kg' && byWeight &&
    volumeOnly(grams(item.weight_g) ?? portion, item.name, item.title, item.sourceName);
}

export function volumeWeightConflict(item: Item, snap: Price, storeCode: string): boolean {
  return incompatible(item, snap, saleTerms(snap, storeCode));
}

/** Та же стоимость строки, что app/service.line_price: сумма оплаты и поправка для сравнения. */
export function linePrice(item: Item, qty: number, snap: Price, storeCode: string): LinePrice | null {
  const price = Number(snap.price);
  if (!Number.isFinite(price) || price < 0 || !Number.isFinite(qty) || qty <= 0) return null;
  const terms = saleTerms(snap, storeCode);
  if (incompatible(item, snap, terms)) return null;
  const {unit, pack, perKg, byWeight, portion} = terms;
  const reference = grams(item.weight_g);
  const rate = perKg ?? price;
  let value: number;
  let adjust = 0;
  let note: string | null = null;

  if (item.unit === 'kg') {
    if (pack !== null) {
      const count = Math.max(1, Math.ceil(qty * 1000 / pack - 1e-9));
      value = count * price;
      const total = count * pack;
      const packs = `${count} уп. по ${qtyText(pack)} г`;
      if (Math.abs(total - qty * 1000) > 1e-6) {
        const label = count === 1 ? '1 уп. ' : `${packs} — `;
        note = `${label}${weightText(total)} вместо ${weightText(qty * 1000)}`;
      } else {
        note = `${qtyText(qty)} кг — ${packs}`;
      }
    } else if (portion !== null) {
      const count = Math.max(1, Math.ceil(qty * 1000 / portion - 1e-9));
      value = count * rate * portion / 1000;
      if (Math.abs(count * portion - qty * 1000) > 1e-6) {
        note = `Порции по ${qtyText(portion)} г: ${count} шт. (${qtyText(Math.round(count * portion) / 1000)} кг)`;
      }
    } else if (byWeight) {
      value = rate * qty;
    } else if (unit === 'pcs') {
      return null;
    } else {
      value = price * qty;
    }
  } else {
    const count = Math.max(1, Math.ceil(qty - 1e-9));
    if (byWeight) {
      const amount = portion ?? reference;
      if (amount === null) return null;
      value = rate * amount / 1000 * count;
      note = `На вес: ${qtyText(rate)} ₽/кг, по ${qtyText(amount)} г`;
    } else {
      value = price * count;
      if (reference !== null && pack !== null && Math.abs(pack - reference) / reference > 0.03) {
        adjust = price * (reference / pack - 1) * count;
        const offered = comparisonSize(pack, snap.raw_name);
        const requested = comparisonSize(reference, item.name, item.title, item.sourceName);
        note = offered && requested ? `Фасовка ${offered} вместо ${requested}` : 'Проверьте фасовку в магазине';
      }
    }
  }
  // Ноль в снимке означает, что денежной цены нет, а не бесплатный товар.
  // При этом у развеса бывает заполнена только положительная цена за кг.
  if (!Number.isFinite(value) || value <= 0) return null;
  const roundedValue = serverRound(value);
  return roundedValue > 0 ? {value: roundedValue, adjust: serverRound(adjust), note} : null;
}
