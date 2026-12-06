export const MIN_COLLECTION_BUDGET_MS = 15000;
export const MAX_COLLECTION_BUDGET_MS = 45000;
export const PER_ITEM_BUDGET_MS = 1200;

/**
 * Adaptive budget for background cart collection across chains.
 * Accounts for server sync, plan fetch, polite 1 req/s rate limits on multi-item
 * baskets (e.g. Pyaterochka adding items sequentially), and Pyaterochka spsc cookie refresh.
 */
export function computeCollectionBudgetMs(itemsCount: number, isTouchEdit = false): number {
  const count = Math.max(0, Math.floor(Number.isFinite(itemsCount) ? itemsCount : 0));
  if (isTouchEdit && count <= 3) return MIN_COLLECTION_BUDGET_MS;
  const raw = MIN_COLLECTION_BUDGET_MS + Math.max(0, count - 3) * PER_ITEM_BUDGET_MS;
  return Math.min(MAX_COLLECTION_BUDGET_MS, Math.max(MIN_COLLECTION_BUDGET_MS, raw));
}
