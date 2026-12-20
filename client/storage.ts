import { KorzinaBridge } from './device';
import { availableWorkspace } from './utils/availableStores';
import type { AuthState, WorkspaceSnapshot } from './types';

const SNAPSHOT_PREFIX = 'korzina.spa.ws.v1.';
const AUTH_KEY = 'korzina.spa.auth.v1';
const SIGNED_OUT_KEY = 'korzina.spa.signed-out.v1';
const TOKEN_KEY = 'korzina.spa.token.v1';
const VIEW_KEY = 'korzina.basket.view';
const DIRTY_PREFIX = 'korzina.spa.dirty.v1.';

export function loadSessionToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY) || null;
  } catch {
    return null;
  }
}

export function saveSessionToken(token: string | null): void {
  try {
    if (!token) localStorage.removeItem(TOKEN_KEY);
    else localStorage.setItem(TOKEN_KEY, token);
  } catch {
    // ignore
  }
  KorzinaBridge.setAuthToken(token);
}

export function loadCachedAuth(): AuthState | null {
  try {
    const raw = localStorage.getItem(AUTH_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as AuthState;
    if (parsed && typeof parsed.authenticated === 'boolean') return parsed;
  } catch {
    return null;
  }
  return null;
}

// A failed logout request can leave a valid server cookie. Keep the explicit
// sign-out across restarts, until an interactive login succeeds.
export function signedOutLocally(): boolean {
  try { return localStorage.getItem(SIGNED_OUT_KEY) === '1'; } catch { return false; }
}

export function saveCachedAuth(auth: AuthState | null): void {
  try {
    if (!auth || !auth.authenticated) {
      localStorage.removeItem(AUTH_KEY);
      if (auth === null) localStorage.setItem(SIGNED_OUT_KEY, '1');
    } else {
      localStorage.setItem(AUTH_KEY, JSON.stringify(auth));
      localStorage.removeItem(SIGNED_OUT_KEY);
    }
  } catch {
    // ignore storage quota errors
  }
}

export function loadCachedSnapshot(phone: string): WorkspaceSnapshot | null {
  try {
    const raw = localStorage.getItem(SNAPSHOT_PREFIX + phone);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as WorkspaceSnapshot;
    if (parsed && parsed.phone === phone && Array.isArray(parsed.stores) && Array.isArray(parsed.baskets)) {
      // Links and old network quotes can change while the app is closed.
      // Keep local items and price snapshots until the next live read.
      const snapshot = availableWorkspace(parsed);
      return snapshot.isDemo ? snapshot : { ...snapshot, storeQuotes: {}, basketMinimums: {} };
    }
  } catch {
    return null;
  }
  return null;
}

let pendingSnapshot: WorkspaceSnapshot | null = null;
let snapshotTimer: number | null = null;
let flushListenersBound = false;

export function flushPendingSnapshot(): void {
  if (snapshotTimer !== null) {
    window.clearTimeout(snapshotTimer);
    snapshotTimer = null;
  }
  if (!pendingSnapshot) return;
  const toWrite = pendingSnapshot;
  pendingSnapshot = null;
  try {
    localStorage.setItem(SNAPSHOT_PREFIX + toWrite.phone, JSON.stringify(toWrite));
  } catch {
    // ignore storage quota errors
  }
}

function bindFlushListeners(): void {
  if (flushListenersBound || typeof window === 'undefined') return;
  flushListenersBound = true;
  window.addEventListener('pagehide', flushPendingSnapshot);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') flushPendingSnapshot();
  });
}

export function saveCachedSnapshot(snapshot: WorkspaceSnapshot): void {
  snapshot = availableWorkspace(snapshot);
  if (pendingSnapshot && pendingSnapshot.phone !== snapshot.phone) flushPendingSnapshot();
  pendingSnapshot = null;
  if (snapshotTimer !== null) {
    window.clearTimeout(snapshotTimer);
    snapshotTimer = null;
  }
  try {
    localStorage.setItem(SNAPSHOT_PREFIX + snapshot.phone, JSON.stringify(snapshot));
  } catch {
    // ignore storage quota errors
  }
}

export function scheduleSaveCachedSnapshot(snapshot: WorkspaceSnapshot, delayMs = 260): void {
  if (typeof window === 'undefined') return;
  snapshot = availableWorkspace(snapshot);
  bindFlushListeners();
  if (pendingSnapshot && pendingSnapshot.phone !== snapshot.phone) flushPendingSnapshot();
  pendingSnapshot = snapshot;
  if (snapshotTimer !== null) window.clearTimeout(snapshotTimer);
  snapshotTimer = window.setTimeout(() => {
    snapshotTimer = null;
    flushPendingSnapshot();
  }, delayMs);
}

export function clearCachedSnapshot(phone: string): void {
  if (pendingSnapshot?.phone === phone) pendingSnapshot = null;
  try {
    localStorage.removeItem(SNAPSHOT_PREFIX + phone);
    localStorage.removeItem(DIRTY_PREFIX + phone);
  } catch {
    // ignore
  }
}

export function isSyncDirty(phone: string): boolean {
  try {
    return localStorage.getItem(DIRTY_PREFIX + phone) === '1';
  } catch {
    return false;
  }
}

export function setSyncDirty(phone: string, dirty: boolean): void {
  try {
    if (dirty) localStorage.setItem(DIRTY_PREFIX + phone, '1');
    else localStorage.removeItem(DIRTY_PREFIX + phone);
  } catch {
    // ignore
  }
}

export function loadBasketViewMode(): 'grid' | 'list' {
  try {
    return localStorage.getItem(VIEW_KEY) === 'grid' ? 'grid' : 'list';
  } catch {
    return 'list';
  }
}

export function saveBasketViewMode(mode: 'grid' | 'list'): void {
  try {
    localStorage.setItem(VIEW_KEY, mode);
  } catch {
    // ignore
  }
}
export type BasketLayout = { panel: 'top' | 'bottom'; add: 'first' | 'last' };

const layoutKey = 'korzina.basket.layout.v1';
export function loadBasketLayout(): BasketLayout {
  let stored: Partial<BasketLayout> | null = null;
  try { stored = JSON.parse(localStorage.getItem(layoutKey) || 'null'); } catch { /* unavailable */ }
  return { panel: stored?.panel === 'top' ? 'top' : 'bottom', add: stored?.add === 'last' ? 'last' : 'first' };
}
export function saveBasketLayout(layout: BasketLayout): void {
  try { localStorage.setItem(layoutKey, JSON.stringify(layout)); } catch { /* storage disabled */ }
}
