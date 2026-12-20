/** Historical purchases remain readable even when a store no longer participates. */
export function isAvailableStore(code: string | null | undefined): boolean {
  return String(code || '').trim().toLowerCase() !== 'vprok';
}
