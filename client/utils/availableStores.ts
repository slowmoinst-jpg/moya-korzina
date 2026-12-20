import { isAvailableStore } from '../../src/shared/storeAvailability';
import { searchPrice } from '../../src/shared/searchPrice';
import type { SearchResultItem, WorkspaceSnapshot } from '../types';

function availableEntries<T>(entries: Record<string, T>): Record<string, T> {
  return Object.fromEntries(Object.entries(entries).filter(([code]) => isAvailableStore(code)));
}

/** Remove obsolete store state from the active view, never from purchase history. */
export function availableWorkspace(snapshot: WorkspaceSnapshot): WorkspaceSnapshot {
  return {
    ...snapshot,
    stores: snapshot.stores.filter((store) => isAvailableStore(store.code)),
    prices: Object.fromEntries(Object.entries(snapshot.prices).map(([id, prices]) => [id, availableEntries(prices)])),
    connections: availableEntries(snapshot.connections),
    storeQuotes: snapshot.storeQuotes && availableEntries(snapshot.storeQuotes),
    storePerks: snapshot.storePerks && availableEntries(snapshot.storePerks),
    basketMinimums: snapshot.basketMinimums && availableEntries(snapshot.basketMinimums),
    basketItems: Object.fromEntries(Object.entries(snapshot.basketItems).map(([id, items]) => [id,
      items.map((item) => isAvailableStore(item.preferred_store) ? item : { ...item, preferred_store: null }),
    ])),
  };
}

export function availableSearchResult(row: SearchResultItem): SearchResultItem {
  if (Object.keys(row.prices).every(isAvailableStore)) return row;
  const prices = availableEntries(row.prices);
  const chainsCount = Object.values(prices).filter((price) => price.in_stock && searchPrice(price)).length;
  const small = row.small.split(' · ').filter((part) => !/^(?:в )?\d+ сет(?:\.|и|ях)$/.test(part));
  if (chainsCount) small.push(`в ${chainsCount} ${chainsCount === 1 ? 'сети' : 'сетях'}`);
  else if (row.chainsCount) small.push('нет подтверждённого предложения');
  return { ...row, prices, chainsCount, small: small.filter(Boolean).join(' · '),
    ...(row.available === undefined ? {} : { available: chainsCount > 0 }) };
}
