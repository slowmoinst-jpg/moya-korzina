/** Historical purchases remain readable even when a store no longer participates. */
export function isAvailableStore(code: string | null | undefined): boolean {
  return String(code || '').trim().toLowerCase() !== 'vprok';
}

/** Синхронно с app.catalog.model.placeholder_sku. В демо все артикулы учебные. */
export function usableStoreSku(code: string, sku: string | null | undefined, demo = false): boolean {
  if (!code || !isAvailableStore(code) || typeof sku !== 'string' || !sku.trim()) return false;
  const value = sku.trim().toLowerCase();
  return demo || (!/^(?:hist|list|preview)-|-preview-\d/.test(value) && !value.startsWith(code.toLowerCase() + '-'));
}

/** Старые корзины без замены и закрепления сохраняют прежний ключ строки. */
export function lineStamp(item: { product_id: number; qty: number; fallback_product_id?: number | null },
                          preferred?: string | null): string {
  const code = preferred?.trim().toLowerCase();
  return `${item.product_id}:${item.qty}` + (item.fallback_product_id ? '~' + item.fallback_product_id : '') +
    (code && isAvailableStore(code) ? '@' + code : '');
}
