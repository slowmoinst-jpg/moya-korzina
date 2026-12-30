import { searchPhoton } from '../src/shared/addressSearch';
import { isAvailableStore } from '../src/shared/storeAvailability';
import { availableSearchResult, availableWorkspace } from './utils/availableStores';
import { KorzinaBridge } from './device';
import { loadCachedAuth, loadSessionToken, saveSessionToken, signedOutLocally } from './storage';
import type {
  AddressSuggestion,
  ApkUpdate,
  AuthState,
  SearchResultItem,
  WorkspaceSnapshot,
} from './types';

function resolveApiBase(): string {
  if (typeof window === 'undefined') return '';
  if (typeof window.__KORZINA_API__ === 'string' && window.__KORZINA_API__) {
    return window.__KORZINA_API__.replace(/\/+$/, '');
  }
  if (window.location.protocol === 'file:') {
    const srv = KorzinaBridge.info()?.server;
    if (srv) return srv.replace(/\/+$/, '');
  }
  return '';
}

export function apiUrl(path: string): string {
  return `${resolveApiBase()}${path}`;
}

export class ApiUnavailableError extends Error {
  status?: number;
  constructor(message: string, status?: number) {
    super(message);
    this.name = 'ApiUnavailableError';
    this.status = status;
  }
}

async function fetchOnce(path: string, init?: RequestInit): Promise<Response> {
  const token = loadSessionToken();
  const headers: Record<string, string> = {
    Accept: 'application/json',
    ...(init?.body ? { 'Content-Type': 'application/json' } : {}),
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...(init?.headers as Record<string, string> | undefined),
  };
  return fetch(apiUrl(path), {
    ...init,
    credentials: 'same-origin',
    headers,
  });
}

let reauthInFlight: Promise<boolean> | null = null;
// A queued retry or a late login response must never switch the user back.
let sessionGeneration = 0;
function changeSession() {
  reauthInFlight = null;
  sessionGeneration++;
}
function checkSession(generation: number) {
  if (generation !== sessionGeneration) throw new Error('Профиль изменился. Повторите действие.');
}

async function trySilentReauth(): Promise<boolean> {
  const cached = loadCachedAuth();
  if (!cached?.authenticated || !cached.phone || cached.pinRequired) return false;
  if (reauthInFlight) return reauthInFlight;

  const generation = sessionGeneration;
  reauthInFlight = (async () => {
    try {
      const endpoint = cached.isDemo ? '/api/auth/demo' : '/api/auth/login';
      const body = cached.isDemo ? '{}' : JSON.stringify({ phone: cached.phone, pin: '' });
      const res = await fetch(apiUrl(endpoint), {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
          Accept: 'application/json',
          'Content-Type': 'application/json',
        },
        body,
      });
      if (!res.ok) return false;
      const raw = await res.text();
      if (!raw || raw.trimStart().startsWith('<')) return false;
      const parsed = JSON.parse(raw) as { ok?: boolean; token?: string };
      if (generation !== sessionGeneration || cached.phone !== loadCachedAuth()?.phone) return false;
      if (parsed.ok && parsed.token) {
        saveSessionToken(parsed.token);
        return true;
      }
      return Boolean(parsed.ok);
    } catch {
      return false;
    } finally {
      if (generation === sessionGeneration) reauthInFlight = null;
    }
  })();

  return reauthInFlight;
}

async function requestJson<T>(
  path: string,
  init?: RequestInit,
  allowReauth = true
): Promise<T> {
  const generation = sessionGeneration;
  let res: Response;
  try {
    res = await fetchOnce(path, init);
    // A gateway error can arrive after the server has already applied a
    // basket change, started collection or issued a share link.
    if ((init?.method ?? 'GET') === 'GET' && [502, 503, 504].includes(res.status)) {
      await new Promise((r) => window.setTimeout(r, 650));
      checkSession(generation);
      res = await fetchOnce(path, init);
    }
  } catch (err) {
    checkSession(generation);
    throw new ApiUnavailableError(
      err instanceof Error ? err.message : 'Нет соединения с сервером'
    );
  }

  checkSession(generation);
  // If session cookie/token expired on the server while user is logged in locally, silently re-issue Bearer token once
  if (res.status === 401 && allowReauth && !path.startsWith('/api/auth/')) {
    const recovered = await trySilentReauth();
    checkSession(generation);
    if (recovered) {
      return requestJson<T>(path, init, false);
    }
  }

  const contentType = (res.headers.get('content-type') || '').toLowerCase();
  const rawText = await res.text();
  checkSession(generation);
  let data: Record<string, unknown> | null = null;
  if (rawText && !rawText.trimStart().startsWith('<')) {
    try {
      data = JSON.parse(rawText) as Record<string, unknown>;
    } catch {
      data = null;
    }
  }

  // Non-JSON response (e.g. proxy HTML redirect /__cookie_check.html or static host fallback)
  if (!data) {
    if (res.redirected || contentType.includes('text/html') || [404, 405, 502, 503, 504].includes(res.status) || res.ok) {
      throw new ApiUnavailableError(
        `API недоступен (${res.status})`,
        res.status
      );
    }
    const err = new Error(
      `Сервер ответил с ошибкой ${res.status}. Попробуйте повторить через пару секунд.`
    ) as Error & { status?: number };
    err.status = res.status;
    throw err;
  }

  if (!res.ok) {
    const serverMsg = typeof data.error === 'string' ? data.error : null;
    const err = new Error(
      serverMsg || `Сервер ответил с ошибкой ${res.status}.`
    ) as Error & { status?: number };
    err.status = res.status;
    throw err;
  }

  return data as T;
}

export async function fetchAuthMe(): Promise<AuthState & { apkUpdate?: ApkUpdate }> {
  const data = await requestJson<AuthState & { ok: boolean; token?: string; apkUpdate?: ApkUpdate }>('/api/auth/me');
  if (signedOutLocally()) {
    return { authenticated: false, phone: null, phoneLabel: '', isDemo: false,
      pinRequired: Boolean(data.pinRequired), apkUpdate: data.apkUpdate };
  }
  if (data.authenticated && data.token) {
    saveSessionToken(data.token);
  }
  return {
    authenticated: Boolean(data.authenticated),
    phone: data.phone ?? null,
    phoneLabel: data.phoneLabel || '',
    isDemo: Boolean(data.isDemo),
    pinRequired: Boolean(data.pinRequired),
    apkUpdate: data.apkUpdate,
  };
}

export async function loginByPhone(
  phone: string,
  pin?: string
): Promise<{ auth: AuthState; snapshot: WorkspaceSnapshot }> {
  changeSession();
  const data = await requestJson<{ token?: string; auth: AuthState; snapshot: WorkspaceSnapshot }>(
    '/api/auth/login',
    {
      method: 'POST',
      body: JSON.stringify({ phone, pin: pin || '' }),
    }
  );
  if (data.token) saveSessionToken(data.token);
  return { auth: data.auth, snapshot: data.snapshot };
}

export async function loginDemo(): Promise<{ auth: AuthState; snapshot: WorkspaceSnapshot }> {
  changeSession();
  const data = await requestJson<{ token?: string; auth: AuthState; snapshot: WorkspaceSnapshot }>(
    '/api/auth/demo',
    {
      method: 'POST',
      body: JSON.stringify({}),
    }
  );
  if (data.token) saveSessionToken(data.token);
  return { auth: data.auth, snapshot: data.snapshot };
}

export async function logoutSession(): Promise<void> {
  changeSession();
  const generation = sessionGeneration;
  try {
    await requestJson('/api/auth/logout', { method: 'POST', body: JSON.stringify({}) });
  } finally {
    if (generation === sessionGeneration) saveSessionToken(null);
  }
}

export async function fetchSyncSnapshot(opts: { signal?: AbortSignal; allowReauth?: boolean } = {}): Promise<WorkspaceSnapshot> {
  const data = await requestJson<{ ok: boolean; snapshot: WorkspaceSnapshot }>(
    '/api/sync', { signal: opts.signal }, opts.allowReauth ?? true,
  );
  return data.snapshot;
}

export function snapshotSyncBody(snapshot: WorkspaceSnapshot): string {
  snapshot = availableWorkspace(snapshot);
  return JSON.stringify({
      workspacePhone: snapshot.phone,
      products: snapshot.products,
      baskets: snapshot.baskets,
      nextBasketId: snapshot.nextBasketId,
      basketItems: snapshot.basketItems,
      lastBasketId: snapshot.lastBasketId,
      repeated: snapshot.repeated,
      address: snapshot.address,
      point: snapshot.point,
      connections: snapshot.connections,
      storePerks: snapshot.storePerks || {},
      applyBonuses: snapshot.applyBonuses !== false,
      cards: snapshot.cards,
      offers: snapshot.offers,
      fnsConnected: snapshot.fnsConnected,
      fnsPhone: snapshot.fnsPhone,
    });
}

export async function pushSyncSnapshot(snapshot: WorkspaceSnapshot, body = snapshotSyncBody(snapshot)):
  Promise<{ ok: boolean; syncedAt: string; basketStamp: string; serverStarted?: string[]; snapshot?: WorkspaceSnapshot }> {
  return requestJson('/api/sync', { method: 'POST', body });
}

export async function requestCartLink(store: string, basket: number, stamp: string, productIds: number[],
                                      expectedProductIds?: number[], expectedSkus?: (string | null)[]) {
  if (!isAvailableStore(store)) throw new Error('Выберите другой магазин');
  return requestJson<{ url: string; stamp: string }>('/api/cart-link', {
    method: 'POST', body: JSON.stringify({ store, basket, stamp, productIds, expectedProductIds, expectedSkus }),
  });
}

export async function fetchLiveRuns(opts?: {
  basketId?: number | null;
  pricesVersion?: number | null;
  allowReauth?: boolean;
}): Promise<{
  storeQuotes: NonNullable<WorkspaceSnapshot['storeQuotes']>;
  connections: WorkspaceSnapshot['connections'];
  prices: WorkspaceSnapshot['prices'] | null;
  fallbacks?: WorkspaceSnapshot['fallbacks'];
  pricesVersion?: number | null;
  storePerks: NonNullable<WorkspaceSnapshot['storePerks']>;
  applyBonuses: boolean;
  basketStamp?: string | null;
  syncedAt: string;
}> {
  const params = new URLSearchParams();
  if (opts?.basketId != null) params.set('basket', String(opts.basketId));
  if (opts?.pricesVersion != null) params.set('pv', String(opts.pricesVersion));
  const qs = params.toString();
  return requestJson(qs ? `/api/runs?${qs}` : '/api/runs', undefined, opts?.allowReauth ?? true);
}

export async function searchServerCatalog(q: string, store?: string): Promise<SearchResultItem[]> {
  if (store && !isAvailableStore(store)) return [];
  const data = await requestJson<{ ok: boolean; results: SearchResultItem[] }>(
    `/api/search?q=${encodeURIComponent(q)}${store ? `&store=${encodeURIComponent(store)}` : ''}`
  );
  return (data.results || []).map(availableSearchResult);
}

function replacementParams(stores: string[], unit: string, exclude: number) {
  const params = new URLSearchParams({ unit, exclude: String(exclude) });
  for (const store of stores) params.append('store', store);
  return params;
}

export type ReceiptSummary = Pick<WorkspaceSnapshot['receipts'][number], 'key' | 'date' | 'store' | 'total'>;
export type ReceiptLine = { name: string; quantity: number; price: number; total: number };

export async function receiptLines(key: string) {
  return (await requestJson<{ lines: ReceiptLine[] }>('/api/receipts/other?' + new URLSearchParams({ key }))).lines;
}

export async function otherReceiptPage(offset: number) {
  return (await requestJson<{ receipts: ReceiptSummary[] }>('/api/receipts/other?offset=' + offset)).receipts;
}

export async function repeatOtherReceipt(key: string) {
  return requestJson<{ ok: boolean; basketId: number; count: number; snapshot: WorkspaceSnapshot }>(
    '/api/receipts/other/repeat',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ key }),
    }
  );
}

export async function searchReplacements(q: string, stores: string[], unit: string, exclude: number) {
  if (stores.some((store) => !isAvailableStore(store))) return { results: [], observedStores: [] };
  const params = replacementParams(stores, unit, exclude);
  params.set('q', q);
  const result = await requestJson<{ results: SearchResultItem[]; observedStores?: string[] }>('/api/replacements?' + params);
  return { ...result, results: result.results.map(availableSearchResult),
    observedStores: result.observedStores?.filter(isAvailableStore) };
}

export async function confirmReplacement(row: SearchResultItem, store: string, exclude: number) {
  if (!isAvailableStore(store)) throw new Error('Выберите другой магазин');
  const params = replacementParams([store], row.product.unit, exclude);
  params.set('sku', row.prices[store].sku);
  params.set('product', String(row.product.id));
  return availableSearchResult((await requestJson<{ item: SearchResultItem }>('/api/replacements?' + params, { method: 'POST' })).item);
}

export const getFnsStatus = () => requestJson<{
  running: boolean; message: string; failed: boolean; needsConnection?: boolean; lastSync: string | null;
}>('/api/fns/status');

export async function suggestAddress(q: string): Promise<AddressSuggestion[]> {
  try {
    const data = await requestJson<{ ok: boolean; items: AddressSuggestion[] }>(
      `/api/address/suggest?q=${encodeURIComponent(q)}`, undefined, false
    );
    return data.items;
  } catch {
    return searchPhoton(q);
  }
}

export async function reverseGeocode(lat: number, lon: number): Promise<string> {
  try {
    const data = await requestJson<{ ok: boolean; address: string }>(
      `/api/address/reverse?lat=${encodeURIComponent(String(lat))}&lon=${encodeURIComponent(String(lon))}`,
      undefined,
      false
    );
    if (data.address) return data.address;
  } catch {
    // fallback to direct Nominatim
    try {
      const r = await fetch(
        `https://nominatim.openstreetmap.org/reverse?format=json&addressdetails=1&accept-language=ru&lat=${lat}&lon=${lon}`
      );
      if (r.ok) {
        const j = (await r.json()) as { display_name?: string; address?: Record<string, string> };
        const a = j.address || {};
        const short = [a.city || a.town || a.village || a.state, a.road || a.pedestrian, a.house_number]
          .filter(Boolean)
          .join(', ');
        if (short || j.display_name) return short || j.display_name || `${lat.toFixed(5)}, ${lon.toFixed(5)}`;
      }
    } catch {
      // ignore
    }
  }
  return `${lat.toFixed(5)}, ${lon.toFixed(5)}`;
}
