import test from 'node:test';
import assert from 'node:assert/strict';
import {
  computeCollectionBudgetMs,
  MIN_COLLECTION_BUDGET_MS,
  MAX_COLLECTION_BUDGET_MS,
} from './collectionBudget';

test('computeCollectionBudgetMs gives at least 15s for small baskets and touch edits', () => {
  assert.equal(computeCollectionBudgetMs(0), MIN_COLLECTION_BUDGET_MS);
  assert.equal(computeCollectionBudgetMs(1, true), MIN_COLLECTION_BUDGET_MS);
  assert.equal(computeCollectionBudgetMs(3, true), MIN_COLLECTION_BUDGET_MS);
});

test('computeCollectionBudgetMs scales up for multi-item baskets and caps at 45s', () => {
  const ten = computeCollectionBudgetMs(10, false);
  const thirteen = computeCollectionBudgetMs(13, false);
  assert.ok(ten > MIN_COLLECTION_BUDGET_MS, `expected >15s for 10 items, got ${ten}`);
  assert.ok(thirteen > ten, `expected 13 items (${thirteen}) > 10 items (${ten})`);
  assert.equal(computeCollectionBudgetMs(100, false), MAX_COLLECTION_BUDGET_MS);
});
