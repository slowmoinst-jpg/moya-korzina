import { apiUrl, fetchLiveRuns } from '../api';
import { loadSessionToken } from '../storage';

type LiveRuns = Awaited<ReturnType<typeof fetchLiveRuns>>;

export class RecoverySessionError extends Error {
  constructor(readonly pinRequired?: boolean) {
    super('Сеанс завершён');
    this.name = 'RecoverySessionError';
  }
}

/** Read the same account without reauthentication or any basket write. */
export async function readRecovery(
  phone: string, basket: number | null, pricesVersion: number | null,
  pending: boolean, signal: AbortSignal,
): Promise<LiveRuns | null> {
  const token = loadSessionToken();
  let pinRequired: boolean | undefined;
  const get = async (path: string) => {
    const response = await fetch(apiUrl(path), {
      method: 'GET', cache: 'no-store', credentials: 'same-origin', signal,
      headers: { Accept: 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    });
    if (response.status === 401) throw new RecoverySessionError(pinRequired);
    if (!response.ok) throw new Error('Сервер недоступен');
    return response.json();
  };
  const me = await get('/api/auth/me');
  if (typeof me?.pinRequired === 'boolean') pinRequired = me.pinRequired;
  if (me?.authenticated === false || (me?.authenticated === true && me.phone !== phone)) {
    throw new RecoverySessionError(pinRequired);
  }
  if (me?.authenticated !== true) throw new Error('Профиль не подтверждён');
  if (pending) return null;

  const params = new URLSearchParams();
  if (basket !== null) params.set('basket', String(basket));
  if (pricesVersion !== null) params.set('pv', String(pricesVersion));
  const query = params.toString();
  const live = await get(`/api/runs${query ? `?${query}` : ''}`);
  if (!live || typeof live !== 'object' || !live.connections || !live.storeQuotes || !live.storePerks) {
    throw new Error('Ответ сервера не подтверждён');
  }
  return live as LiveRuns;
}
