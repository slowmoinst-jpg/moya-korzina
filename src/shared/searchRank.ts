import type { Product, PurchaseRow, StoreProductPrice } from '../types.js';
import { searchPrice } from './searchPrice.js';

type SearchRow = {
  product: Product;
  prices: Record<string, StoreProductPrice>;
  available?: boolean;
};

export function matchesProductQuery(product: Product, tokens: string[], query: string): boolean {
  const normalize = (value: string) => value.toLowerCase().replace(/яйц[ао](?![а-яё])/gu, 'яйца');
  const name = normalize(`${product.name} ${product.brand || ''}`);
  return tokens.every(token => name.includes(normalize(token))) || normalize(product.category || '') === normalize(query);
}

export function purchasedProducts(history: PurchaseRow[]): Set<number> {
  return new Set(history.flatMap(row =>
    row.product_id !== null && row.qty > 0 && row.total >= 0 && !row.is_service ? [row.product_id] : []));
}

const MILK_DERIVATIVE_RE = /сгущен|кокосов|соев|овсян|миндал|рисов|гречнев|фундуч|бананов|коктейл|сухое|какао|кофейн|\bкофе\b|хлопь|батончик|сырок|творож|печень|вафл|конфет|шоколад|морожен|крем|гель|мыло|лосьон|шампун|стирк|молочк/iu;
const EGG_DERIVATIVE_RE = /декорат|шоколад|сюрприз|пасхальн|мармелад|сладк|подар|короб|глазур|игруш|подставк|краск|наклейк|конфет|желе|киндер|kinder|термоэтикетк|окраш/iu;

function relevanceTier(query: string, name: string): number {
  const qLow = query.toLowerCase().replace(/ё/g, 'е');
  const nLow = (name || '').toLowerCase().replace(/ё/g, 'е');
  const qWords = qLow.match(/[0-9a-zа-я]+/gu) || [];
  const nWords = nLow.match(/[0-9a-zа-я]+/gu) || [];
  const first = qWords[0] || '';
  const w0 = nWords[0] || '';
  const w1 = nWords[1] || '';
  if (!first || !w0) return 0;
  const isMilk = qWords.some(w => w.startsWith('молок'));
  const isEgg = qWords.some(w => w === 'яйцо' || w === 'яйца' || w.startsWith('яйц'));
  if (isEgg && !EGG_DERIVATIVE_RE.test(qLow) && EGG_DERIVATIVE_RE.test(nLow)) return 3;
  if (isMilk && !MILK_DERIVATIVE_RE.test(qLow) && MILK_DERIVATIVE_RE.test(nLow)) return 2;
  if (isEgg) {
    if (w0 === 'яйцо' || w0 === 'яйца' || (w0.startsWith('курин') && (w1 === 'яйцо' || w1 === 'яйца'))) return 0;
    if (nWords.slice(0, 3).some(w => w === 'яйцо' || w === 'яйца')) return 1;
    return 2;
  }
  if (w0 === first || w0.startsWith(first)) return 0;
  if (nWords.slice(0, 2).some(w => w === first || w.startsWith(first))) return 1;
  return 2;
}

export function rankProducts<T extends SearchRow>(rows: T[], purchased: Set<number>, store?: string, query = ''): T[] {
  const ranked = rows.map(row => {
    const offers = store ? [row.prices[store]].filter(Boolean) : Object.values(row.prices);
    const available = row.available ?? offers.some(offer => offer.in_stock);
    const prices = offers.filter(offer => searchPrice(offer) && (!available || offer.in_stock));
    return {
      row,
      available,
      bought: row.product.previouslyBought || purchased.has(row.product.id),
      rel: query ? relevanceTier(query, row.product.name) : 0,
      price: Math.min(...prices.map(offer => searchPrice(offer)!.value)),
    };
  });
  ranked.sort((a, b) =>
    Number(b.bought) - Number(a.bought)
    || Number(b.available) - Number(a.available)
    || (a.rel - b.rel)
    || (a.price === b.price ? 0 : a.price - b.price));
  return ranked.map(item => item.row);
}
