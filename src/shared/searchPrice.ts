import type { StoreProductPrice } from '../types.js';

type Price = Pick<StoreProductPrice, 'price' | 'unit' | 'weight_g' | 'price_per_kg' | 'raw_name'>;

/** Price displayed in search, with its unit; an unknown pack price is not a free pack. */
export function searchPrice(snap: Price | null | undefined): { value: number; perKg: boolean } | null {
  if (!snap || !Number.isFinite(snap.price) || snap.price < 0) return null;
  const pack = snap.weight_g != null && Number.isFinite(snap.weight_g) && snap.weight_g > 0;
  const rawUnit = (snap.unit || '').toLowerCase();
  const unit = rawUnit === 'кг' ? 'kg' : rawUnit;
  const perKg = snap.price_per_kg != null && Number.isFinite(snap.price_per_kg) && snap.price_per_kg > 0
    ? snap.price_per_kg : null;
  // A package must be paid for in full even when the shop also publishes a kg price.
  if (pack && unit !== 'kg') return snap.price > 0 ? { value: snap.price, perKg: false } : null;
  const name = (snap.raw_name || '').toLowerCase().replace(/ё/g, 'е')
    .replace(/\d+(?:[.,]\d+)?\s*(?:кг|kg|гр|мл|ml|г|g|л|l)(?![а-яa-z])/giu, ' ');
  const weighed = perKg !== null || unit === 'kg' ||
    /(?:^|[^а-яa-z0-9_])(?:весов[а-яa-z0-9_]*|развес[а-яa-z0-9_]*|на\s+вес(?=$|[^а-яa-z0-9_])|вес(?=$|[^а-яa-z0-9_])|кг(?=$|[^а-яa-z]))/iu.test(name);
  const value = weighed ? perKg ?? snap.price : snap.price;
  return value > 0 ? { value, perKg: weighed } : null;
}
