import type {
  Store,
  StoreCartQuote,
  StoreConnection,
  StoreQuoteReason,
} from '../../src/types';

export interface UnconfirmedStoreInfo {
  storeCode: string;
  storeName: string;
  reason: StoreQuoteReason;
  label: string;
  action?: 'login' | 'address' | 'store';
}

const INTERIM_TAP_WHY = /положу касаниями|ищу в сети после знакомых|добираем товары кнопками сайта/i;

export function isInterimTapReport(quote: StoreCartQuote | undefined): boolean {
  if (!quote) return false;
  if (quote.status === 'ready' || quote.status === 'collecting') return false;
  return INTERIM_TAP_WHY.test(quote.note || '');
}

export function reportFromCollection(
  quote: StoreCartQuote | undefined,
  stamp: string,
  previous: StoreCartQuote | undefined
): boolean {
  if (!stamp || !quote || quote.stamp !== stamp || quote.status === 'collecting' || isInterimTapReport(quote)) {
    return false;
  }
  // A confirmed cart can be reused. An old failure is not evidence of a new attempt.
  return quote.status === 'ready' || !previous || previous.stamp !== stamp ||
    previous.updated_at !== quote.updated_at || previous.status !== quote.status ||
    previous.reason !== quote.reason || previous.note !== quote.note;
}

export function reportTime(value?: string | null): string {
  if (!value) return '';
  // Older snapshots contain UTC server timestamps without an explicit offset.
  const time = new Date(/[zZ]|[+-]\d{2}:?\d{2}$/.test(value) ? value : value + 'Z');
  if (Number.isNaN(time.getTime())) return '';
  return time.toLocaleString('ru-RU', {
    day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit',
  });
}

export function getUnconfirmedStores(
  stores: Store[],
  connections: Record<string, StoreConnection> | undefined,
  storeQuotes: Record<string, StoreCartQuote> | undefined,
  reportStores: string[],
  itemsCount: number,
  pendingPyat = false
): UnconfirmedStoreInfo[] {
  if (itemsCount <= 0) return [];
  const reported = new Set(reportStores);
  const out: UnconfirmedStoreInfo[] = [];

  for (const st of stores) {
    const conn = connections?.[st.code];
    if (!conn || (!conn.connected && !conn.again)) continue;

    if (!reported.has(st.code)) {
      if (pendingPyat && st.code === 'pyaterochka' && conn.connected && !conn.again) {
        out.push({ storeCode: st.code, storeName: st.name, reason: 'failed',
          label: 'магазин пока не подтвердил корзину', action: 'store' });
      }
      continue;
    }
    const q = storeQuotes?.[st.code];
    if (q?.status === 'collecting' || q?.status === 'ready' || isInterimTapReport(q)) continue;

    if (conn.again || q?.reason === 'login') {
      out.push({
        storeCode: st.code,
        storeName: st.name,
        reason: 'login',
        label: 'нужен повторный вход',
        action: 'login',
      });
      continue;
    }

    if (!q) continue;

    if (q.reason === 'address') {
      out.push({ storeCode: st.code, storeName: st.name, reason: 'address',
        label: 'выберите магазин или адрес доставки на сайте сети', action: 'address' });
    } else if (q.reason === 'refused') {
      out.push({
        storeCode: st.code,
        storeName: st.name,
        reason: 'refused',
        label: 'временное ограничение запросов',
      });
    } else if (q.reason === 'empty') {
      out.push({
        storeCode: st.code,
        storeName: st.name,
        reason: 'empty',
        label: 'нет этих товаров в сети',
      });
    } else if (q.reason === 'cant') {
      out.push({
        storeCode: st.code,
        storeName: st.name,
        reason: 'cant',
        label: q.note?.trim() || 'сборка в эту сеть недоступна',
      });
    } else if (q.reason === 'lost') {
      out.push({
        storeCode: st.code,
        storeName: st.name,
        reason: 'lost',
        label: 'сборка прервалась, повторим при обновлении',
      });
    } else if (q.status === 'error' || q.reason === 'failed') {
      out.push({
        storeCode: st.code,
        storeName: st.name,
        reason: 'failed',
        label: q.note?.trim() || 'не удалось подтвердить корзину',
        action: st.code === 'pyaterochka' ? 'store' : undefined,
      });
    }
  }

  return out;
}
