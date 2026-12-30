import { CheckoutDialog } from './components/CheckoutDialog';
import { collectionContext, connected, storeKey, orderLines, minimumsAfterEdit, quotesForBasket } from './utils/checkout';
import { ApkUpdateBanner } from './components/ApkUpdateBanner';
import { MobileTabs } from './components/MobileTabs';
import React, { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { humanDay, PHONE_CHAINS } from '../src/shared/format';
import type { StorePerk } from '../src/types';
import {
  ApiUnavailableError,
  fetchAuthMe,
  fetchLiveRuns,
  fetchSyncSnapshot,
  loginByPhone,
  loginDemo,
  logoutSession,
  pushSyncSnapshot,
  snapshotSyncBody,
} from './api';
import { KorzinaBridge } from './device';
import { Icon } from './components/Icons';
import {
  buildBoardClient,
  usablePrice,
  buildOrdersClient,
  computeBasketStamp,
  computeSingleStoreTotals,
  getActiveBasket,
  getActiveBasketItems,
  getHabitsClient,
  movedWorkspace,
  groupOrdersByMonth,
} from './engine';
import { reportFromCollection } from './utils/unconfirmed';
import { addTopupToBasket, type TopupSuggestion } from './utils/unifiedBasket';
import { computeCollectionBudgetMs } from './utils/collectionBudget';
import { availableWorkspace } from './utils/availableStores';
import { assignFallback, targetMatches, type ReplacementTarget } from './utils/replacement';
import { readRecovery, RecoverySessionError } from './utils/serverRecovery';
import { isAvailableStore } from '../src/shared/storeAvailability';
import { BasketScreen } from './screens/BasketScreen';
import { CheaperScreen } from './screens/CheaperScreen';
import {
  flushPendingSnapshot,
  isSyncDirty,
  loadBasketViewMode,
  loadCachedAuth,
  loadCachedSnapshot,
  loadSessionToken,
  saveBasketViewMode,
  saveCachedAuth,
  saveCachedSnapshot,
  scheduleSaveCachedSnapshot,
  setSyncDirty,
} from './storage';
import type {
  ApkUpdate,
  AuthState,
  HabitItem,
  OrderEntry,
  SearchResultItem,
  SpaScreen,
  WorkspaceSnapshot,
} from './types';

const BasketsScreen = lazy(() =>
  import('./screens/BasketsScreen').then((m) => ({ default: m.BasketsScreen }))
);
const LoginScreen = lazy(() =>
  import('./screens/LoginScreen').then((m) => ({ default: m.LoginScreen }))
);
const OrdersScreen = lazy(() =>
  import('./screens/OrdersScreen').then((m) => ({ default: m.OrdersScreen }))
);
const PricesScreen = lazy(() =>
  import('./screens/PricesScreen').then((m) => ({ default: m.PricesScreen }))
);
const SettingsScreen = lazy(() =>
  import('./screens/SettingsScreen').then((m) => ({ default: m.SettingsScreen }))
);

function readScreenFromLocation(): SpaScreen {
  if (typeof window === 'undefined') return 'basket';
  const raw =
    window.location.protocol === 'file:'
      ? window.location.hash.replace(/^#/, '')
      : window.location.pathname;
  if (raw.includes('/orders')) return 'orders';
  if (raw.includes('/baskets')) return 'baskets';
  if (raw.includes('/prices')) return 'prices';
  if (raw.includes('/settings') || raw === '/phone/receipts') return 'settings';
  return 'basket';
}

function pushScreenToHistory(screen: SpaScreen): void {
  if (typeof window === 'undefined') return;
  const pathMap: Record<SpaScreen, string> = {
    basket: '/phone/basket',
    cheaper: '/phone/cheaper',
    orders: '/phone/orders',
    baskets: '/phone/baskets',
    prices: '/phone/prices',
    settings: '/phone/settings',
  };
  const target = pathMap[screen];
  try {
    if (window.location.protocol === 'file:') {
      window.location.hash = target;
    } else if (window.location.pathname !== target) {
      window.history.pushState({ screen }, '', target);
    }
  } catch {
    // ignore history errors in sandboxed frames
  }
}

interface CollectionWindow {
  localStamp: string;
  previousQuotes: WorkspaceSnapshot['storeQuotes'];
  startMissed: boolean;
  deadline: number;
  starting: string[];
  pending: string[];
  failed: string[];
  stamp: string;
  expired: boolean;
  syncing: boolean;
}

export const App: React.FC = () => {
  const [apkUpdate, setApkUpdate] = useState<ApkUpdate | null>(null);
  const [auth, setAuth] = useState<AuthState | null>(() => loadCachedAuth());
  const [rawWorkspace, setWs] = useState<WorkspaceSnapshot | null>(() => {
    const cached = loadCachedAuth();
    return cached?.phone ? loadCachedSnapshot(cached.phone) : null;
  });
  const rawWorkspaceRef = useRef(rawWorkspace);
  rawWorkspaceRef.current = rawWorkspace;
  // Expiry does not change the price id on the server. Invalidate once at
  // the next expiry even when the buyer leaves the same basket open.
  const [expiryTick, setExpiryTick] = useState(0);
  const [ws, nextExpiry] = useMemo(() => {
    if (!rawWorkspace) return [rawWorkspace, Infinity] as const;
    const activeWorkspace = availableWorkspace(rawWorkspace);
    let earliest = Infinity;
    const stores = activeWorkspace.basketMinimums ? activeWorkspace.stores.map(store => {
      const floor = activeWorkspace.basketMinimums?.[store.code];
      if (!floor || !(floor.until > Date.now())) return store;
      earliest = Math.min(earliest, floor.until);
      return { ...store, min_order: floor.amount };
    }) : activeWorkspace.stores;
    const current = stores === activeWorkspace.stores ? activeWorkspace : { ...activeWorkspace, stores };
    if (activeWorkspace.isDemo) return [current, earliest] as const;
    const prices: WorkspaceSnapshot['prices'] = {};
    let filtered = false;
    for (const [id, offers] of Object.entries(activeWorkspace.prices)) {
      let valid = offers;
      for (const [code, offer] of Object.entries(offers)) {
        if (usablePrice(activeWorkspace, offer)) {
          earliest = Math.min(earliest, offer.expires_at_ms!);
        } else {
          if (valid === offers) valid = { ...offers };
          delete valid[code];
          filtered = true;
        }
      }
      prices[id] = valid;
    }
    const storeQuotes = quotesForBasket(activeWorkspace.storeQuotes, getActiveBasket(current)?.id);
    if (Object.keys(storeQuotes).length !== Object.keys(activeWorkspace.storeQuotes ?? {}).length) filtered = true;
    for (const code of KorzinaBridge.cartReviews(current.lastBasketId, current.basketStamp)) {
      if (storeQuotes[code]) {
        delete storeQuotes[code];
        filtered = true;
      }
    }
    for (const [code, quote] of Object.entries(storeQuotes)) {
      const expires = quote.expires_at_ms;
      if (typeof expires === 'number' && Number.isFinite(expires)) {
        if (expires > Date.now()) {
          earliest = Math.min(earliest, expires);
          continue;
        }
        delete storeQuotes[code];
        filtered = true;
      } else if (quote.items_confirmed || quote.totals_usable) {
        // A pre-upgrade quote with no expiry cannot verify today's order.
        storeQuotes[code] = { ...quote, items_confirmed: false, totals_usable: false };
        filtered = true;
      }
    }
    return [filtered ? { ...current, prices, storeQuotes } : current, earliest] as const;
  }, [rawWorkspace, expiryTick]);
  useEffect(() => {
    if (!Number.isFinite(nextExpiry)) return;
    const timer = window.setTimeout(() => setExpiryTick(t => t + 1),
      Math.min(2147483647, Math.max(50, nextExpiry - Date.now() + 10)));
    return () => window.clearTimeout(timer);
  }, [nextExpiry, expiryTick]);
  const [booting, setBooting] = useState<boolean>(() => !loadCachedAuth());
  const [bootstrapReady, setBootstrapReady] = useState(false);
  const [screen, setScreen] = useState<SpaScreen>(() => readScreenFromLocation());
  // Returning from a shop loads a new document. Restore the user's choice
  // by store codes, since live quotes can change the order of the ranking.
  const [pickedPlace, setPickedPlace] = useState<string | null>(() => {
    try {
      const back = JSON.parse(sessionStorage.getItem('korzina.checkout.return') || 'null');
      return back && back.phone === ws?.phone && back.basket === ws?.lastBasketId &&
        back.stamp === ws?.basketStamp ? back.key : null;
    } catch { return null; }
  });
  // Only restore a list from the same profile, basket revision and store choice.
  // A return from a blocked shop must never submit the order again.
  const [manualList, setManualList] = useState(() => {
    const code = new URLSearchParams(window.location.search).get('list');
    return code && isAvailableStore(code) && typeof pickedPlace === 'string' &&
      pickedPlace.split('+').includes(code) && ws?.lastBasketId && ws.basketStamp && !ws.isDemo
      ? { code, key: JSON.stringify([ws.phone, ws.lastBasketId, pickedPlace]), stamp: ws.basketStamp } : null;
  });
  const [checkoutKey, setCheckoutKey] = useState(manualList?.key ?? '');
  useEffect(() => {
    const url = new URL(window.location.href);
    if (!url.searchParams.has('list')) return;
    url.searchParams.delete('list');
    window.history.replaceState(window.history.state, '', url.href);
  }, []);
  const [pendingAuthStore, setPendingAuthStore] = useState<string | null>(null);
  const [viewMode, setViewMode] = useState<'grid' | 'list'>(() => loadBasketViewMode());
  const [toast, setToast] = useState<string | null>(null);
  const [collection, setCollection] = useState<CollectionWindow | null>(null);
  const [syncPending, setSyncPending] = useState(() => {
    const cached = loadCachedAuth();
    return Boolean(cached?.phone && !cached.isDemo && isSyncDirty(cached.phone));
  });
  const [serverUnavailable, setServerUnavailable] = useState(false);
  const [sessionExpired, setSessionExpired] = useState<{ pinRequired: boolean } | null>(null);
  const [retryingSync, setRetryingSync] = useState(false);
  const [isDesktop, setIsDesktop] = useState<boolean>(() =>
    typeof window !== 'undefined' ? window.innerWidth >= 960 : false
  );

  const syncTimerRef = useRef<number | null>(null);
  const revision = useRef(0);
  const profile = useRef(0);
  // Viewing the previous basket on upgrade or return from a store is read-only.
  const holdReturnedCollection = useRef((() => {
    const params = new URLSearchParams(window.location.search);
    return params.has('list') || params.get('choose') === '1' ||
      params.get('saved') === 'connected' || params.get('shopReturn') === '1' ||
      params.get('afterUpdate') === '1';
  })());
  // A failed or restored write must wait for an explicit retry. Passive reads
  // must not start a store collection when the server becomes reachable.
  const recoveryBlocked = useRef(syncPending);
  const afterSync = useRef<() => void>(() => {});
  const pricesVersionRef = useRef<number | null>(null);
  const activeBasketIdRef = useRef<number | null>(null);
  const collectTimerRef = useRef<number | null>(null);
  const lastCollectedKeyRef = useRef<string>('');
  const collectionRef = useRef<CollectionWindow | null>(null);
  const editedAtRef = useRef(0);
  const [serverCarts, setServerCarts] = useState<{
    stamp: string; phone: string; basket: number | null; codes: string[];
  } | null>(null);
  const liveRead = useRef(0);
  const appliedRead = useRef(0);
  const syncRef = useRef<{
    phone: string;
    body: string;
    request: ReturnType<typeof pushSyncSnapshot>;
  } | null>(null);

  const syncWorkspace = useCallback((snapshot: WorkspaceSnapshot) => {
    const body = snapshotSyncBody(snapshot);
    const current = syncRef.current;
    if (current?.phone === snapshot.phone && current.body === body) return current.request;
    const owner = profile.current;
    // Serialize writes so a slower response cannot roll back a later edit.
    const request = Promise.resolve(current?.request)
      .then(() => {
        if (owner !== profile.current || snapshot.phone !== loadCachedAuth()?.phone) {
          throw new Error('Профиль изменился. Войдите в нужный профиль.');
        }
        return pushSyncSnapshot(snapshot, body);
      });
    const edit = revision.current;
    const entry = { phone: snapshot.phone, body, request };
    syncRef.current = entry;
    void request.then(({ serverStarted, basketStamp, snapshot: saved }) => {
      if (syncRef.current !== entry || revision.current !== edit) return;
      if (saved && saved.phone === snapshot.phone) {
        // The server imported a new catalog item. Both the price map and the
        // native shopping plan must use its permanent id immediately.
        if (syncTimerRef.current) window.clearTimeout(syncTimerRef.current);
        entry.body = snapshotSyncBody(saved);
        setSyncDirty(saved.phone, false);
        pricesVersionRef.current = null;
        lastCollectedKeyRef.current = '';
        setWs(saved);
        scheduleSaveCachedSnapshot(saved);
      }
      if (!basketStamp || !serverStarted?.length) return;
      setServerCarts({ phone: snapshot.phone, basket: saved?.lastBasketId ?? snapshot.lastBasketId,
        stamp: basketStamp, codes: serverStarted.filter(isAvailableStore) });
    }).catch((err) => {
      if (syncRef.current !== entry) return;
      syncRef.current = null;
      if (profile.current === owner &&
          snapshot.phone === loadCachedAuth()?.phone && isSyncDirty(snapshot.phone)) {
        recoveryBlocked.current = true;
        setSyncPending(true);
        if (err instanceof ApiUnavailableError || [502, 503, 504].includes(err?.status)) {
          setServerUnavailable(true);
        }
      }
      if (revision.current === edit && (err?.status === 422 || err?.status === 409)) {
        setToast(err.message);
      }
    }).finally(() => {
      if (syncRef.current === entry) syncRef.current = null;
    });
    return request;
  }, []);

  const updateCollection = useCallback((windowState: CollectionWindow | null) => {
    collectionRef.current = windowState;
    setCollection(windowState ? { ...windowState } : null);
  }, []);
  const toastTimerRef = useRef<number | null>(null);

  const notify = useCallback((msg: string) => {
    setToast(msg);
    if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current);
    toastTimerRef.current = window.setTimeout(() => setToast(null), 3200);
  }, []);

  const retryPendingSync = useCallback(async () => {
    const snapshot = rawWorkspace;
    if (!snapshot || snapshot.isDemo || snapshot.phone !== auth?.phone || retryingSync) return;
    const edit = revision.current;
    const owner = profile.current;
    holdReturnedCollection.current = false;
    if (syncTimerRef.current) {
      window.clearTimeout(syncTimerRef.current);
      syncTimerRef.current = null;
    }
    setRetryingSync(true);
    try {
      const saved = await syncWorkspace(snapshot);
      if (edit !== revision.current || owner !== profile.current ||
          snapshot.phone !== loadCachedAuth()?.phone) return;
      setSyncDirty(snapshot.phone, false);
      setSyncPending(false);
      setServerUnavailable(false);
      recoveryBlocked.current = false;
      lastCollectedKeyRef.current = '';
      setWs(latest => {
        if (!latest || latest.phone !== snapshot.phone || saved.snapshot) return latest;
        const next = { ...latest, basketStamp: saved.basketStamp || null };
        scheduleSaveCachedSnapshot(next);
        return next;
      });
      afterSync.current();
      notify('Изменения синхронизированы с сервером');
    } catch {
      if (owner === profile.current && edit === revision.current) {
        setSyncPending(true);
      }
    } finally {
      if (owner === profile.current) setRetryingSync(false);
    }
  }, [auth?.phone, notify, rawWorkspace, retryingSync, syncWorkspace]);

  // Track responsive breakpoint (mobile < 960px vs 2-column desktop >= 960px)
  useEffect(() => {
    const mq = window.matchMedia('(min-width: 960px)');
    const onChange = () => setIsDesktop(mq.matches);
    onChange();
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);

  // Browser back/forward navigation
  useEffect(() => {
    const onPop = () => setScreen(readScreenFromLocation());
    window.addEventListener('popstate', onPop);
    window.addEventListener('hashchange', onPop);
    return () => {
      window.removeEventListener('popstate', onPop);
      window.removeEventListener('hashchange', onPop);
    };
  }, []);

  const navigate = useCallback((next: SpaScreen) => {
    setScreen(next);
    pushScreenToHistory(next);
  }, []);

  // Background server hydration & reconciliation on mount (never blocks cached UI!)
  useEffect(() => {
    const openingRevision = revision.current;
    const openingOwner = profile.current;
    const existingToken = loadSessionToken();
    if (existingToken) KorzinaBridge.setAuthToken(existingToken);
    let active = true;
    const bootstrapTimeout = window.setTimeout(() => {
      if (!active) return;
      if (profile.current === openingOwner && loadCachedAuth()?.phone) {
        recoveryBlocked.current = true;
        setServerUnavailable(true);
      }
      setBooting(false);
      setBootstrapReady(true);
    }, 8000);
    (async () => {
      try {
        const { apkUpdate: update, ...me } = await fetchAuthMe();
        if (!active || revision.current !== openingRevision) return;
        setApkUpdate(update ?? null);
        if (me.authenticated && me.phone) {
          const previousPhone = loadCachedAuth()?.phone;
          const cached = loadCachedSnapshot(me.phone);
          if (previousPhone !== me.phone) {
            // A server session can belong to a different profile. Never carry
            // the first profile's retry state or workspace into the second.
            profile.current++;
            syncRef.current = null;
            recoveryBlocked.current = Boolean(cached && !me.isDemo && isSyncDirty(me.phone));
            setSyncPending(recoveryBlocked.current);
            setServerUnavailable(false);
            setSessionExpired(null);
            setRetryingSync(false);
            setWs(cached);
          }
          setAuth(me);
          saveCachedAuth(me);
          // Demo edits are local. Only an explicit new demo session starts over.
          if (cached?.isDemo && me.isDemo) return;
          if (cached && isSyncDirty(me.phone) && !me.isDemo) {
            recoveryBlocked.current = true;
            setSyncPending(true);
            setWs(cached);
            return; // Keep unsent edits until the user chooses to retry.
          }
          const fresh = await fetchSyncSnapshot();
          if (!active || revision.current !== openingRevision) return;
          setWs(fresh);
          saveCachedSnapshot(fresh);
        } else {
          // If user already has a valid Local-First session in localStorage, silently restore server session token so API calls never 401
          const cachedAuth = loadCachedAuth();
          const cachedWs = cachedAuth?.phone ? loadCachedSnapshot(cachedAuth.phone) : null;
          if (cachedAuth?.authenticated && cachedWs) {
            if (!cachedAuth.isDemo && me.pinRequired) {
              recoveryBlocked.current = true;
              setAuth({ ...me, authenticated: false });
              return;
            }
            setAuth(cachedAuth);
            setWs(cachedWs);
            if (!cachedAuth.isDemo && !me.pinRequired && cachedAuth.phone) {
              try {
                const restored = await loginByPhone(cachedAuth.phone, '');
                if (!active || revision.current !== openingRevision) return;
                if (!restored.auth.authenticated || restored.auth.phone !== cachedAuth.phone ||
                    restored.snapshot.phone !== cachedAuth.phone) throw new Error('Профиль не подтверждён');
                if (isSyncDirty(cachedAuth.phone)) {
                  recoveryBlocked.current = true;
                  setSyncPending(true);
                } else {
                  setWs(restored.snapshot);
                  saveCachedSnapshot(restored.snapshot);
                }
              } catch {
                if (!active || revision.current !== openingRevision) return;
                recoveryBlocked.current = true;
                setServerUnavailable(true);
              }
            }
          } else {
            setAuth(me);
            saveCachedAuth(me);
            setWs(null);
          }
        }
      } catch {
        // Offline or proxy-redirected startup: keep cached auth & snapshot if present
        if (!active || revision.current !== openingRevision) return;
        if (loadCachedAuth()?.phone) {
          recoveryBlocked.current = true;
          setServerUnavailable(true);
        }
        setAuth((prev) => prev || { authenticated: false, phone: null, phoneLabel: '', isDemo: false, pinRequired: false });
      } finally {
        window.clearTimeout(bootstrapTimeout);
        if (active) {
          setBooting(false);
          setBootstrapReady(true);
        }
      }
    })();

    const checkUpdateOnReturn = () => {
      if (document.visibilityState !== 'visible') return;
      void fetchAuthMe().then(({ apkUpdate: update }) => {
        if (active) setApkUpdate(update ?? null);
      }).catch(() => {});
    };
    document.addEventListener('visibilitychange', checkUpdateOnReturn);
    return () => {
      active = false;
      window.clearTimeout(bootstrapTimeout);
      document.removeEventListener('visibilitychange', checkUpdateOnReturn);
    };
  }, []);

  const commitWorkspace = useCallback(
    (updater: (prev: WorkspaceSnapshot) => WorkspaceSnapshot) => {
      const edit = ++revision.current;
      editedAtRef.current = performance.now();
      holdReturnedCollection.current = false;
      if (recoveryBlocked.current) setSyncPending(true);
      setWs((prev) => {
        if (!prev) return prev;
        let next = updater(prev);
        if (prev.lastBasketId !== next.lastBasketId || prev.basketItems !== next.basketItems ||
            prev.address !== next.address || String(prev.point) !== String(next.point)) {
          next = { ...next, basketMinimums: minimumsAfterEdit(prev, next), basketStamp: null, storeQuotes: {},
            fallbacks: prev.lastBasketId === next.lastBasketId && prev.address === next.address &&
              String(prev.point) === String(next.point) ? next.fallbacks : null };
          pricesVersionRef.current = null;
        }
        scheduleSaveCachedSnapshot(next);

        if (!next.isDemo) {
          const awaitingRetry = recoveryBlocked.current;
          setSyncDirty(next.phone, true);
          if (syncTimerRef.current) window.clearTimeout(syncTimerRef.current);
          if (awaitingRetry) return next;
          syncTimerRef.current = window.setTimeout(() => {
            if (recoveryBlocked.current) return;
            void syncWorkspace(next)
              .then(({ basketStamp }) => {
                if (edit !== revision.current) return;
                setSyncDirty(next.phone, false);
                setSyncPending(false);
                setServerUnavailable(false);
                setWs(latest => {
                  if (!latest || latest.phone !== next.phone || latest.basketStamp === basketStamp) return latest;
                  const synced = { ...latest, basketStamp };
                  scheduleSaveCachedSnapshot(synced);
                  return synced;
                });
                afterSync.current();
              })
              .catch(() => { /* Keep edits for an explicit retry. */ });
          }, 450);
        }
        return next;
      });
    },
    [syncWorkspace]
  );

  // Derived data calculated locally in <3ms
  const activeBasket = useMemo(() => (ws ? getActiveBasket(ws) : null), [ws]);
  const activeBasketId = activeBasket?.id ?? null;
  if (activeBasketIdRef.current !== activeBasketId) pricesVersionRef.current = null;
  activeBasketIdRef.current = activeBasketId;

  const items = useMemo(
    () => (ws ? getActiveBasketItems(ws, activeBasketId) : []),
    [ws, activeBasketId]
  );

  const board = useMemo(
    () =>
      ws
        ? buildBoardClient(ws, activeBasketId, pickedPlace)
        : {
            places: [],
            morePlaces: [],
            allVariants: [],
            chosenVariant: null,
            bestIndex: 0,
            onIndex: 0,
            baseline: 0,
            positions: 0,
            pricesByPid: {},
            when: '',
          },
    [ws, activeBasketId, pickedPlace]
  );

  const habits = useMemo(
    () => (ws ? getHabitsClient(ws, activeBasketId, 10) : []),
    [ws, activeBasketId]
  );

  const orders = useMemo(
    () => (ws && screen === 'orders' ? buildOrdersClient(ws) : []),
    [ws, screen]
  );
  const groupedOrders = useMemo(
    () => (screen === 'orders' ? groupOrdersByMonth(orders) : []),
    [orders, screen]
  );
  const storeTotals = useMemo(
    () => (ws && screen === 'settings' ? computeSingleStoreTotals(ws, activeBasketId) : {}),
    [ws, activeBasketId, screen]
  );

  const basketStamp = useMemo(
    () => computeBasketStamp(activeBasketId, items, ws?.address ?? null),
    [activeBasketId, items, ws?.address]
  );

  const connectedSig = useMemo(() => {
    if (!ws) return '';
    return PHONE_CHAINS.filter((c) => connected(ws.connections[c])).join(',');
  }, [ws]);

  const rememberReadSnapshot = useCallback((snapshot: WorkspaceSnapshot) => {
    const id = getActiveBasket(snapshot)?.id ?? null;
    const stamp = computeBasketStamp(id, getActiveBasketItems(snapshot, id), snapshot.address);
    const codes = PHONE_CHAINS.filter(code => connected(snapshot.connections[code])).join(',');
    lastCollectedKeyRef.current = `${stamp}::${snapshot.basketStamp || ''}::${codes}`;
    recoveryBlocked.current = false;
  }, []);

  // Pull live collection quotes, delta prices for active basket, connections, and detected bonuses from server
  const refreshLiveRuns = useCallback(async () => {
    const readRevision = revision.current;
    const readOwner = profile.current;
    const checking = collectionRef.current;
    if (!ws || ws.isDemo || isSyncDirty(ws.phone)) return;
    try {
      const requestedBasket = activeBasketIdRef.current;
      const requestedPhone = ws?.phone;
      const requestId = ++liveRead.current;
      const live = await fetchLiveRuns({
        basketId: requestedBasket,
        pricesVersion: pricesVersionRef.current,
        allowReauth: !recoveryBlocked.current,
      });
      live.storeQuotes = quotesForBasket(live.storeQuotes, requestedBasket);
      if (requestedBasket !== activeBasketIdRef.current || requestedPhone !== loadCachedAuth()?.phone) return;
      if (readOwner !== profile.current || readRevision !== revision.current ||
          isSyncDirty(requestedPhone) || requestId <= appliedRead.current) return;
      const currentStamp = rawWorkspaceRef.current?.basketStamp || null;
      if ((live.basketStamp || null) !== currentStamp) {
        // /runs can describe a basket changed on another device. Do not mix
        // its prices with our old items; fetch the complete account snapshot.
        recoveryBlocked.current = true;
        if (collectTimerRef.current) window.clearTimeout(collectTimerRef.current);
        const fresh = await fetchSyncSnapshot({ allowReauth: false });
        if (fresh.phone !== requestedPhone) throw new Error('Профиль не подтверждён');
        if (requestedBasket !== activeBasketIdRef.current || requestedPhone !== loadCachedAuth()?.phone ||
            readOwner !== profile.current || readRevision !== revision.current ||
            isSyncDirty(requestedPhone) || requestId <= appliedRead.current) return;
        appliedRead.current = requestId;
        pricesVersionRef.current = null;
        setWs(prev => {
          if (!prev || prev.phone !== requestedPhone || readOwner !== profile.current ||
              readRevision !== revision.current || isSyncDirty(requestedPhone)) return prev;
          rememberReadSnapshot(fresh);
          scheduleSaveCachedSnapshot(fresh);
          return fresh;
        });
        return live;
      }
      appliedRead.current = requestId;
      if (typeof live.pricesVersion === 'number') {
        pricesVersionRef.current = live.pricesVersion;
      }
      setWs((prev) => {
        if (!prev) return prev;
        const next: WorkspaceSnapshot = {
          ...prev,
          storeQuotes: live.storeQuotes,
          connections: { ...prev.connections, ...live.connections },
          prices: live.prices ? { ...prev.prices, ...live.prices } : prev.prices,
          fallbacks: live.fallbacks?.basketId === getActiveBasket(prev)?.id ? live.fallbacks : null,
          storePerks: { ...(prev.storePerks || {}), ...live.storePerks },
          basketStamp: live.basketStamp || prev.basketStamp || null,
          syncedAt: live.syncedAt,
        };
        scheduleSaveCachedSnapshot(next);
        return next;
      });
      if (checking && checking === collectionRef.current && checking.stamp) {
        checking.pending = checking.starting.filter((code) => {
          const quote = live.storeQuotes?.[code];
          return !reportFromCollection(quote, checking.stamp, checking.previousQuotes?.[code]);
        });
        checking.failed = checking.starting.filter((code) => {
          const quote = live.storeQuotes?.[code];
          return quote?.status === 'error' && !checking.pending.includes(code);
        });
        updateCollection(checking);
      }
      return live;
    } catch {
      // Collection has a bounded retry window. Manual refresh reports a failure.
      if (readOwner === profile.current && readRevision === revision.current &&
          ws.phone === loadCachedAuth()?.phone) {
        recoveryBlocked.current = true;
        setServerUnavailable(true);
      }
      return undefined;
    }
  }, [rememberReadSnapshot, updateCollection, ws?.phone, ws?.isDemo]);
  afterSync.current = refreshLiveRuns;

  useEffect(() => {
    if (!serverUnavailable || sessionExpired || !auth?.authenticated || !ws || ws.isDemo || auth.phone !== ws.phone) return;
    const phone = ws.phone;
    const delays = [1000, 2000, 4000, 8000, 16000, 30000, 60000];
    let active = true;
    let attempts = 0;
    let timer: number | undefined;
    let controller: AbortController | undefined;

    const schedule = () => {
      if (!active) return;
      const delay = delays[Math.min(attempts++, delays.length - 1)];
      timer = window.setTimeout(() => void check(), delay);
    };
    const check = async () => {
      if (!active) return;
      if (document.visibilityState !== 'visible') { schedule(); return; }
      const owner = profile.current;
      const edit = revision.current;
      const basket = activeBasketIdRef.current;
      const pending = isSyncDirty(phone);
      const requestId = ++liveRead.current;
      controller = new AbortController();
      const timeout = window.setTimeout(() => controller?.abort(), 8000);
      try {
        const live = await readRecovery(phone, basket, pricesVersionRef.current, pending, controller.signal);
        if (!active) return;
        if (owner !== profile.current || edit !== revision.current ||
            phone !== loadCachedAuth()?.phone || basket !== activeBasketIdRef.current ||
            pending !== isSyncDirty(phone)) { schedule(); return; }
        let fresh: WorkspaceSnapshot | null = null;
        if (live && (live.basketStamp || null) !== (rawWorkspaceRef.current?.basketStamp || null)) {
          recoveryBlocked.current = true;
          if (collectTimerRef.current) window.clearTimeout(collectTimerRef.current);
          fresh = await fetchSyncSnapshot({ signal: controller.signal, allowReauth: false });
          if (fresh.phone !== phone) throw new Error('Профиль не подтверждён');
          if (!active) return;
          if (owner !== profile.current || edit !== revision.current || phone !== loadCachedAuth()?.phone ||
              basket !== activeBasketIdRef.current || isSyncDirty(phone)) { schedule(); return; }
        }
        if (live && requestId > appliedRead.current) {
          appliedRead.current = requestId;
          if (fresh) pricesVersionRef.current = null;
          else if (typeof live.pricesVersion === 'number') pricesVersionRef.current = live.pricesVersion;
          setWs(prev => {
            if (!prev || prev.phone !== phone || owner !== profile.current || edit !== revision.current ||
                isSyncDirty(phone)) return prev;
            const next: WorkspaceSnapshot = fresh || {
              ...prev, storeQuotes: live.storeQuotes,
              connections: { ...prev.connections, ...live.connections },
              prices: live.prices ? { ...prev.prices, ...live.prices } : prev.prices,
              fallbacks: live.fallbacks?.basketId === getActiveBasket(prev)?.id ? live.fallbacks : null,
              storePerks: { ...(prev.storePerks || {}), ...live.storePerks },
              basketStamp: live.basketStamp || prev.basketStamp || null, syncedAt: live.syncedAt,
            };
            // This read can change the connected stores. Remember its key so
            // React does not treat the recovered status as a new cart edit.
            rememberReadSnapshot(next);
            scheduleSaveCachedSnapshot(next);
            return next;
          });
        } else if (!pending) {
          recoveryBlocked.current = false;
        }
        setServerUnavailable(false);
      } catch (error) {
        if (!active) return;
        if (owner !== profile.current || edit !== revision.current ||
            phone !== loadCachedAuth()?.phone || basket !== activeBasketIdRef.current ||
            pending !== isSyncDirty(phone)) { schedule(); return; }
        if (error instanceof RecoverySessionError) {
          recoveryBlocked.current = true;
          holdReturnedCollection.current = true;
          setSessionExpired({ pinRequired: error.pinRequired ?? Boolean(auth?.pinRequired) });
          setServerUnavailable(false);
        } else {
          schedule();
        }
      } finally {
        window.clearTimeout(timeout);
      }
    };
    schedule();
    return () => {
      active = false;
      if (timer !== undefined) window.clearTimeout(timer);
      controller?.abort();
    };
  }, [auth?.authenticated, auth?.phone, auth?.pinRequired, rememberReadSnapshot, serverUnavailable, sessionExpired, ws?.phone, ws?.isDemo]);

  useEffect(() => {
    if (!collection || collection.expired || (!collection.syncing && !collection.pending.length)) return;
    const checking = collectionRef.current;
    if (!checking) return;
    const alarm = window.setTimeout(() => {
      if (checking !== collectionRef.current) return;
      checking.expired = true;
      updateCollection(checking);
    }, Math.max(0, checking.deadline - performance.now()));
    const poll = collection.syncing ? undefined : window.setInterval(() => void refreshLiveRuns(), 700);
    return () => {
      window.clearTimeout(alarm);
      if (poll !== undefined) window.clearInterval(poll);
    };
  }, [collection, refreshLiveRuns, updateCollection]);

  const returnStoreParam = new URLSearchParams(window.location.search).get('store');
  const returnStore = returnStoreParam && isAvailableStore(returnStoreParam) ? returnStoreParam : null;
  const loginVisible = !!(returnStore && connected(ws?.connections[returnStore]));
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (!auth?.authenticated || !['settings', 'basket'].includes(screen) || params.get('saved') !== 'connected') return;
    if (!returnStore || loginVisible) return;
    // Android confirms the login asynchronously, sometimes after opening Settings.
    const timers = [0, 700, 2000, 5000].map(delay => window.setTimeout(refreshLiveRuns, delay));
    return () => timers.forEach(window.clearTimeout);
  }, [auth?.authenticated, screen, returnStore, loginVisible, refreshLiveRuns]);

  // Listen for Android MainActivity.java tellPage() -> window.kzRunsChanged() and visibility return from WebView login
  useEffect(() => {
    if (!auth?.authenticated) return;
    window.kzRunsChanged = () => {
      void refreshLiveRuns();
    };
    const onFocusOrVisible = () => {
      if (document.visibilityState === 'visible') {
        void refreshLiveRuns();
      }
    };
    window.addEventListener('focus', onFocusOrVisible);
    document.addEventListener('visibilitychange', onFocusOrVisible);
    return () => {
      delete window.kzRunsChanged;
      window.removeEventListener('focus', onFocusOrVisible);
      document.removeEventListener('visibilitychange', onFocusOrVisible);
    };
  }, [auth?.authenticated, refreshLiveRuns]);

  // The server can be creating a link even when no phone session is active.
  // Stop after a bounded number of reads or when the basket changes.
  useEffect(() => {
    const pending = serverCarts;
    if (!pending || pending.phone !== ws?.phone || pending.basket !== activeBasketId ||
        (ws.basketStamp && pending.stamp !== ws.basketStamp)) return;
    let active = true;
    let timer: number;
    const { codes, stamp } = pending;
    const delays = [600, 1000, 1600, 2400, 4000, 6000];
    async function check(index: number) {
      if (!active) return;
      const live = await refreshLiveRuns();
      if (!active) return;
      if (live && codes.every(code => {
        const quote = live.storeQuotes?.[code];
        return quote?.stamp === stamp && !!quote.cart_link;
      })) return;
      if (index + 1 < delays.length) timer = window.setTimeout(() => void check(index + 1), delays[index + 1]);
    }
    timer = window.setTimeout(() => void check(0), delays[0]);
    return () => { active = false; window.clearTimeout(timer); };
  }, [serverCarts, activeBasketId, ws?.phone, ws?.basketStamp, refreshLiveRuns]);

  // Trigger Android background cart assembly automatically after any basket or address change.
  const triggerBackgroundCollect = useCallback(
    async (force = false) => {
      if (!bootstrapReady || !ws || ws.isDemo || activeBasketId === null || !items.length || !basketStamp) return;
      if (!KorzinaBridge.available()) return;
      if (recoveryBlocked.current || holdReturnedCollection.current) return;

      const collectingRevision = revision.current;
      const collectKey = `${basketStamp}::${ws.basketStamp || ""}::${connectedSig}`;
      if (!force && lastCollectedKeyRef.current === collectKey) return;
      lastCollectedKeyRef.current = collectKey;

      const started = force ? 0 : editedAtRef.current;
      editedAtRef.current = 0;
      const budgetMs = computeCollectionBudgetMs(items.length, started > 0);
      const checking: CollectionWindow = {
        localStamp: basketStamp,
        previousQuotes: ws.storeQuotes,
        startMissed: false,
        deadline: (started || performance.now()) + budgetMs,
        starting: [],
        pending: [],
        failed: [],
        stamp: '',
        expired: false,
        syncing: true,
      };
      updateCollection(checking);

      try {
        // A clean server snapshot is already persisted. Reposting the cached
        // workspace on every launch could erase changes from another device.
        const knownStamp = !isSyncDirty(ws.phone) && ws.basketStamp ? ws.basketStamp : null;
        const synced = knownStamp ? { basketStamp: knownStamp } : await syncWorkspace(ws);
        if (checking !== collectionRef.current || revision.current !== collectingRevision) return;
        if ('snapshot' in synced && synced.snapshot) return; // new IDs restart collection from saved workspace
        setSyncDirty(ws.phone, false);
        checking.syncing = false;
        checking.stamp = synced.basketStamp;
        if (!checking.stamp) {
          checking.startMissed = true;
          checking.expired = true;
          updateCollection(checking);
          return;
        }
        const remaining = Math.floor(checking.deadline - performance.now());
        if (remaining <= 0) {
          checking.startMissed = true;
          checking.expired = true;
          updateCollection(checking);
          return;
        }
        lastCollectedKeyRef.current = `${basketStamp}::${checking.stamp}::${connectedSig}`;
        const result = KorzinaBridge.collect({
          ...collectionContext(ws, activeBasketId, checking.stamp),
          preserve_order: started <= 0,
          budget_ms: remaining,
        }) as { starting?: string[] } | null;
        const busy = KorzinaBridge.busy();
        checking.starting = (result?.starting || [...new Set([...busy.going, ...busy.soon])]).filter(isAvailableStore);
        checking.pending = checking.starting;
        updateCollection(checking);
        if (checking.pending.length) void refreshLiveRuns();
      } catch {
        if (checking !== collectionRef.current) return;
        checking.startMissed = !checking.syncing;
        checking.expired = true;
        updateCollection(checking);
      }
    },
    [bootstrapReady, ws, activeBasketId, items.length, basketStamp, connectedSig, refreshLiveRuns, syncWorkspace, updateCollection]
  );

  useEffect(() => {
    if (!bootstrapReady || !KorzinaBridge.available()) return;
    if (!ws || activeBasketId === null || !items.length || !basketStamp) {
      lastCollectedKeyRef.current = '';
      updateCollection(null);
      return;
    }
    if (collectTimerRef.current) window.clearTimeout(collectTimerRef.current);
    collectTimerRef.current = window.setTimeout(() => {
      void triggerBackgroundCollect(false);
    }, 150);
    return () => {
      if (collectTimerRef.current) window.clearTimeout(collectTimerRef.current);
    };
  }, [bootstrapReady, ws, activeBasketId, items.length, basketStamp, connectedSig, triggerBackgroundCollect, updateCollection]);

  // Only an already authenticated session can keep editing offline. Starting
  // a blank profile for an unreachable account could overwrite its real basket.
  const handleLogin = async (phone: string, pin: string) => {
    if (!phone.replace(/\D/g, '')) throw new Error('Введите номер телефона');
    const edit = ++revision.current;
    profile.current++;
    let res: Awaited<ReturnType<typeof loginByPhone>>;
    try {
      res = await loginByPhone(phone, pin);
    } catch (err) {
      if (!(err instanceof ApiUnavailableError)) throw err;
      throw new Error('Для входа нужен интернет. Проверьте соединение или откройте демо-корзину.');
    }
    if (edit !== revision.current) return;
    setBootstrapReady(true);
    pricesVersionRef.current = null;
    setAuth(res.auth);
    saveCachedAuth(res.auth);
    const cached = isSyncDirty(res.snapshot.phone) ? loadCachedSnapshot(res.snapshot.phone) : null;
    const pending = cached && !cached.isDemo && !res.auth.isDemo ? cached : null;
    setWs(pending ?? res.snapshot);
    if (!pending) saveCachedSnapshot(res.snapshot);
    recoveryBlocked.current = Boolean(pending);
    setSyncPending(Boolean(pending));
    setServerUnavailable(false);
    setSessionExpired(null);
    setRetryingSync(false);
    setPickedPlace(null);
    navigate('basket');
  };

  const handleDemo = async () => {
    revision.current++;
    profile.current++;
    setBootstrapReady(true);
    recoveryBlocked.current = false;
    setSyncPending(false);
    setServerUnavailable(false);
    setSessionExpired(null);
    setRetryingSync(false);
    try {
      const res = await loginDemo();
      pricesVersionRef.current = null;
      setAuth(res.auth);
      saveCachedAuth(res.auth);
      setWs(res.snapshot);
      saveCachedSnapshot(res.snapshot);
      setPickedPlace(null);
      navigate('basket');
      return;
    } catch (err) {
      if (!(err instanceof ApiUnavailableError)) {
        throw err;
      }
      const seed = await import('./localSeed');
      const localAuth: AuthState = {
        authenticated: true,
        phone: seed.DEMO_PHONE,
        phoneLabel: 'Демо',
        isDemo: true,
        pinRequired: false,
      };
      const localWs = loadCachedSnapshot(seed.DEMO_PHONE) || seed.buildLocalWorkspace(seed.DEMO_PHONE);
      pricesVersionRef.current = null;
      setAuth(localAuth);
      saveCachedAuth(localAuth);
      setWs(localWs);
      saveCachedSnapshot(localWs);
      setPickedPlace(null);
      navigate('basket');
    }
  };

  const handleRecoveryLogin = () => {
    // Preserve this phone's dirty snapshot while the user signs in again.
    revision.current++;
    profile.current++;
    flushPendingSnapshot();
    if (syncTimerRef.current) window.clearTimeout(syncTimerRef.current);
    if (collectTimerRef.current) window.clearTimeout(collectTimerRef.current);
    syncRef.current = null;
    holdReturnedCollection.current = true;
    recoveryBlocked.current = true;
    setCheckoutKey('');
    setManualList(null);
    setServerCarts(null);
    updateCollection(null);
    setRetryingSync(false);
    setAuth({ authenticated: false, phone: null, phoneLabel: '', isDemo: false,
      pinRequired: sessionExpired?.pinRequired ?? Boolean(auth?.pinRequired) });
    setSessionExpired(null);
    setServerUnavailable(false);
  };

  const handleLogout = async () => {
    revision.current++;
    profile.current++;
    setBootstrapReady(true);
    recoveryBlocked.current = false;
    setSyncPending(false);
    setServerUnavailable(false);
    setSessionExpired(null);
    setRetryingSync(false);
    flushPendingSnapshot();
    saveCachedAuth(null);
    try { sessionStorage.removeItem('korzina.checkout.return'); } catch { /* private mode */ }
    if (syncTimerRef.current) window.clearTimeout(syncTimerRef.current);
    if (collectTimerRef.current) window.clearTimeout(collectTimerRef.current);
    syncRef.current = null;
    setCheckoutKey('');
    setServerCarts(null);
    lastCollectedKeyRef.current = '';
    updateCollection(null);
    KorzinaBridge.leaveReceiptProfile();
    try {
      await logoutSession();
    } catch {
      // clear locally anyway
    }
    setAuth({ authenticated: false, phone: null, phoneLabel: '', isDemo: false, pinRequired: Boolean(auth?.pinRequired) });
    setWs(null);
    setPickedPlace(null);
    navigate('basket');
  };

  // Basket mutations (100% local & instant)
  const ensureBasket = (prev: WorkspaceSnapshot): { next: WorkspaceSnapshot; basketId: number } => {
    const cur = getActiveBasket(prev);
    if (cur) return { next: prev, basketId: cur.id };
    const id = prev.nextBasketId;
    const basket = {
      id,
      name: `Корзина от ${humanDay(new Date().toISOString().slice(0, 10))}`,
      created_at: new Date().toISOString().slice(0, 10),
      source: 'manual' as const,
    };
    return {
      basketId: id,
      next: {
        ...prev,
        baskets: [basket, ...prev.baskets],
        nextBasketId: id + 1,
        basketItems: { ...prev.basketItems, [String(id)]: [] },
        lastBasketId: id,
      },
    };
  };

  const handleUpdateQty = useCallback(
    (productId: number, nextQty: number) => {
      commitWorkspace((prev) => {
        const { next, basketId } = ensureBasket(prev);
        const key = String(basketId);
        const list = [...(next.basketItems[key] || [])];
        const idx = list.findIndex((i) => i.product_id === productId);
        if (nextQty <= 0) {
          if (idx !== -1) list.splice(idx, 1);
        } else if (idx !== -1) {
          list[idx] = { ...list[idx], qty: nextQty };
        } else {
          list.push({ basket_id: basketId, product_id: productId, qty: nextQty });
        }
        return {
          ...next,
          basketItems: { ...next.basketItems, [key]: list },
          lastBasketId: basketId,
        };
      });
    },
    [commitWorkspace]
  );

  const handleSetFallback = useCallback(
    (target: ReplacementTarget, choice: SearchResultItem | null, store?: string) => {
      const current = rawWorkspaceRef.current;
      if (!current || !targetMatches(current, target)) return false;
      commitWorkspace(prev => assignFallback(prev, target, choice, store));
      return true;
    },
    [commitWorkspace]
  );

  const handleAddFromSearch = useCallback(
    (res: SearchResultItem, store?: string) => {
      commitWorkspace((prev) => {
        const { next, basketId } = ensureBasket(prev);
        const exists = next.products.some((p) => p.id === res.product.id);
        const products = exists ? next.products : [...next.products, res.product];
        const prices = {
          ...next.prices,
          [String(res.product.id)]: {
            ...(next.prices[String(res.product.id)] || {}),
            ...res.prices,
          },
        };
        const key = String(basketId);
        const list = [...(next.basketItems[key] || [])];
        const idx = list.findIndex((i) => i.product_id === res.product.id);
        if (idx !== -1) {
          list[idx] = { ...list[idx], qty: Math.round((list[idx].qty + 1) * 1000) / 1000 };
        } else {
          list.push({ basket_id: basketId, product_id: res.product.id, preferred_store: store, qty: 1 });
        }
        return {
          ...next,
          products,
          prices,
          basketItems: { ...next.basketItems, [key]: list },
          lastBasketId: basketId,
        };
      });
    },
    [commitWorkspace]
  );

  const handleAddHabit = useCallback(
    (habit: HabitItem) => {
      handleUpdateQty(habit.pid, habit.qty || 1);
      notify(`Добавлено: ${habit.name}`);
    },
    [handleUpdateQty, notify]
  );

  const handleAddTopupProduct = useCallback(
    (item: TopupSuggestion, storeCode: string) => {
      commitWorkspace((prev) => {
        const { next, basketId } = ensureBasket(prev);
        const key = String(basketId);
        const list = addTopupToBasket(next.basketItems[key] || [], basketId, item, storeCode);
        return {...next, basketItems: {...next.basketItems, [key]: list}, lastBasketId: basketId};
      });
      notify(`Добавлено: ${item.name} · ${item.quantityLabel}`);
    },
    [commitWorkspace, notify]
  );

  const handleClearBasket = useCallback(() => {
    if (activeBasketId === null) return;
    commitWorkspace((prev) => ({
      ...prev,
      basketItems: { ...prev.basketItems, [String(activeBasketId)]: [] },
    }));
    setPickedPlace(null);
    notify('Корзина очищена');
  }, [activeBasketId, commitWorkspace, notify]);

  const handleRefreshLive = useCallback(async () => {
    if (!ws || ws.isDemo) {
      notify('В демо показаны цены из примера. Войдите, чтобы обновить цены.');
      return 'demo' as const;
    }
    if (isSyncDirty(ws.phone)) {
      notify('Изменения пока на телефоне. Повторите отправку.');
      return 'failed' as const;
    }
    const edit = revision.current;
    pricesVersionRef.current = null;
    notify('Проверяем данные корзины…');
    if (KorzinaBridge.available()) await triggerBackgroundCollect(true);
    if (edit !== revision.current) return 'failed' as const;
    const live = await refreshLiveRuns();
    const check = collectionRef.current;
    if (check?.pending.length && !check.expired) return 'pending' as const;
    if (!live) {
      notify('Не удалось получить данные. Проверьте соединение и повторите попытку.');
      return 'failed' as const;
    }
    notify('Показаны последние данные с сервера. Сверьте цены в магазине.');
    return 'read' as const;
  }, [refreshLiveRuns, triggerBackgroundCollect, notify, ws]);

  const handleRepeatOrder = useCallback(
    (order: OrderEntry) => {
      const lines = order.lines.filter((line) => line.repeatable && line.product_id !== null);
      if (!lines.length) return;
      const qtyByProduct = new Map<number, number>();
      for (const ln of lines) {
        const pid = ln.product_id!;
        qtyByProduct.set(pid, (qtyByProduct.get(pid) || 0) + (ln.qty || 1));
      }
      commitWorkspace((prev) => {
        const id = prev.nextBasketId;
        const basket = {
          id,
          name: `${order.store_name} · ${order.day}`,
          created_at: new Date().toISOString().slice(0, 10),
          source: 'history' as const,
        };
        const newItems = Array.from(qtyByProduct.entries()).map(([product_id, qty]) => ({
          basket_id: id,
          product_id,
          qty,
        }));
        return {
          ...prev,
          baskets: [basket, ...prev.baskets],
          nextBasketId: id + 1,
          basketItems: { ...prev.basketItems, [String(id)]: newItems },
          lastBasketId: id,
          repeated: { key: order.key, basket: id },
        };
      });
      setPickedPlace(null);
      const skipped = order.lines.length - lines.length;
      notify(skipped ? `Добавлено позиций: ${lines.length} из ${order.lines.length}. Проверьте список.`
        : `Создана корзина «${order.store_name} · ${order.day}»`);
      navigate('basket');
    },
    [commitWorkspace, notify, navigate]
  );

  const handleSelectBasket = useCallback(
    (id: number) => {
      commitWorkspace((prev) => ({ ...prev, lastBasketId: id }));
      setPickedPlace(null);
      navigate('basket');
    },
    [commitWorkspace, navigate]
  );

  const handleCreateBasket = useCallback(
    (name: string) => {
      commitWorkspace((prev) => {
        const id = prev.nextBasketId;
        const basket = {
          id,
          name,
          created_at: new Date().toISOString().slice(0, 10),
          source: 'manual' as const,
        };
        return {
          ...prev,
          baskets: [basket, ...prev.baskets],
          nextBasketId: id + 1,
          basketItems: { ...prev.basketItems, [String(id)]: [] },
          lastBasketId: id,
        };
      });
      setPickedPlace(null);
      navigate('basket');
    },
    [commitWorkspace, navigate]
  );

  const handleDeleteBasket = useCallback(
    (id: number) => {
      commitWorkspace((prev) => {
        const remaining = prev.baskets.filter((b) => b.id !== id);
        const nextItems = { ...prev.basketItems };
        delete nextItems[String(id)];
        return {
          ...prev,
          baskets: remaining,
          basketItems: nextItems,
          lastBasketId: prev.lastBasketId === id ? (remaining[0]?.id ?? null) : prev.lastBasketId,
        };
      });
      setPickedPlace(null);
    },
    [commitWorkspace]
  );

  const handleToggleStore = useCallback(
    (code: string, connect: boolean, mode?: 'session' | 'manual') => {
      commitWorkspace((prev) => ({
        ...prev,
        connections: {
          ...prev.connections,
          [code]: {
            store_code: code,
            connected: connect,
            disconnectSeen: connect ? null : prev.connections[code]?.connectedAt,
            again: false,
            last: connect ? new Date().toISOString().slice(0, 16).replace('T', ' ') : null,
            mode: connect ? mode || 'manual' : undefined,
          },
        },
      }));
      const storeName = ws?.stores.find((s) => s.code === code)?.name || code;
      notify(
        connect
          ? mode === 'session'
            ? `${storeName}: сессия подключена`
            : `${storeName}: отмечен подключённым`
          : `${storeName} отключён`
      );
    },
    [commitWorkspace, ws, notify]
  );

  const handleSaveAddress = useCallback(
    (address: string | null, point: [number, number] | null) => {
      commitWorkspace((prev) => movedWorkspace(prev, address, point));
    },
    [commitWorkspace]
  );

  const handleUpdateStorePerk = useCallback(
    (code: string, perk: StorePerk) => {
      commitWorkspace((prev) => ({
        ...prev,
        storePerks: {
          ...(prev.storePerks || {}),
          [code]: {
            store_code: code,
            promo_label: perk.promo_label ? perk.promo_label.trim() : null,
            promo_percent: Math.max(0, Math.min(90, Number(perk.promo_percent) || 0)),
            promo_rub: Math.max(0, Number(perk.promo_rub) || 0),
            bonus_balance: Math.max(0, Number(perk.bonus_balance) || 0),
            bonus_max_pct: Math.max(0, Math.min(100, Number(perk.bonus_max_pct ?? 30))),
          },
        },
      }));
      const storeName = ws?.stores.find((s) => s.code === code)?.name || code;
      notify(`${storeName}: скидки и бонусы обновлены`);
    },
    [commitWorkspace, ws, notify]
  );

  const handleToggleApplyBonuses = useCallback(
    (next: boolean) => {
      commitWorkspace((prev) => ({ ...prev, applyBonuses: next }));
    },
    [commitWorkspace]
  );

  const handleToggleOffer = useCallback(
    (offerId: number) => {
      commitWorkspace((prev) => ({
        ...prev,
        offers: prev.offers.map((o) =>
          o.id === offerId ? { ...o, requires_activation: true, activated: !o.activated } : o
        ),
      }));
    },
    [commitWorkspace]
  );

  const handleAddOffer = useCallback(
    (input: { bank: string; cardName: string; storeId: number; percent: number; capRub: number }) => {
      commitWorkspace((prev) => {
        let card = prev.cards.find(
          (c) =>
            c.bank.toLowerCase() === input.bank.toLowerCase() &&
            c.name.toLowerCase() === input.cardName.toLowerCase()
        );
        const cards = [...prev.cards];
        if (!card) {
          const nextCardId = cards.reduce((m, c) => Math.max(m, c.id), 0) + 1;
          card = { id: nextCardId, bank: input.bank, name: input.cardName };
          cards.push(card);
        }
        const nextOfferId = prev.offers.reduce((m, o) => Math.max(m, o.id), 0) + 1;
        const now = new Date();
        const validFrom = new Date(now.getFullYear(), now.getMonth(), 1).toISOString().slice(0, 10);
        const validTo = new Date(now.getFullYear(), now.getMonth() + 2, 0).toISOString().slice(0, 10);
        return {
          ...prev,
          cards,
          offers: [
            ...prev.offers,
            {
              id: nextOfferId,
              card_id: card.id,
              store_id: input.storeId,
              percent: input.percent,
              cap_rub: input.capRub,
              min_check_rub: 0,
              valid_from: validFrom,
              valid_to: validTo,
              requires_activation: true,
              activated: true,
              cap_used: 0,
            },
          ],
        };
      });
      notify('Кэшбэк добавлен — цены пересчитаны');
    },
    [commitWorkspace, notify]
  );

  const handleDeleteOffer = useCallback(
    (offerId: number) => {
      commitWorkspace((prev) => ({
        ...prev,
        offers: prev.offers.filter((o) => o.id !== offerId),
      }));
      notify('Предложение удалено');
    },
    [commitWorkspace, notify]
  );

  const refreshReceipts = useCallback(async () => {
    const fresh = await fetchSyncSnapshot();
    setWs(prev => {
      if (!prev || prev.phone !== fresh.phone) return prev;
      const ids = new Set(prev.products.map(p => p.id));
      const next = { ...prev, history: fresh.history, receipts: fresh.receipts, otherReceipts: fresh.otherReceipts,
        products: [...prev.products, ...fresh.products.filter(p => !ids.has(p.id))],
        fnsConnected: fresh.fnsConnected, fnsPhone: fresh.fnsPhone, fnsSyncedAt: fresh.fnsSyncedAt };
      saveCachedSnapshot(next);
      return next;
    });
  }, []);

  useEffect(() => {
    if (screen !== 'orders' || !ws?.phone || ws.isDemo) return;
    let updated: string | undefined, checked = 0, pending = false;
    const refresh = async () => {
      if (document.hidden || pending) return;
      const device = KorzinaBridge.receiptStatus(ws.phone);
      const revision = device.updated;
      if (Date.now() - checked < 60000 && !(device.phase === 'done' && revision !== updated)) return;
      pending = true;
      try {
        await refreshReceipts();
        updated = revision;
        checked = Date.now();
      } catch { checked = Date.now(); }
      finally { pending = false; }
    };
    void refresh();
    const timer = window.setInterval(refresh, 4000);
    document.addEventListener('visibilitychange', refresh);
    return () => { clearInterval(timer); document.removeEventListener('visibilitychange', refresh); };
  }, [screen, ws?.phone, ws?.isDemo, refreshReceipts]);

  const handleChangeView = useCallback((mode: 'grid' | 'list') => {
    setViewMode(mode);
    saveBasketViewMode(mode);
  }, []);

  const screenFallback = (
    <div className="spa-boot">
      <span>Загружаем…</span>
    </div>
  );

  if (booting) {
    return (
      <div className="spa-boot">
        <div className="spa-boot-mark">
          <Icon name="cart" />
        </div>
        <span>Открываем вашу корзину…</span>
      </div>
    );
  }

  if (!auth?.authenticated || !ws) {
    return (
      <Suspense fallback={screenFallback}>
      <LoginScreen
        pinRequired={Boolean(auth?.pinRequired)}
        apkUpdate={apkUpdate}
        onLogin={handleLogin}
        onDemo={handleDemo}
      />
      </Suspense>
    );
  }

  const bestTotal = board.places.length > 0 ? board.places[0].total : null;

  const applyBonuses = ws.applyBonuses !== false;
  const collectingChains = collection?.expired ? [] : collection?.pending || [];
  const collectionNotice = collection?.localStamp !== basketStamp ? '' : collection?.startMissed
    ? 'Корзина сохранена. Сборка в магазинах не началась'
    : collection?.expired
    ? collection.syncing
      ? 'Корзина пока не синхронизирована с сервером'
      : collection.pending.length
        ? 'Часть сетей не успела ответить'
        : collection.failed.length
          ? 'Часть сетей не подтвердила корзину'
          : ''
    : collection?.failed.length && !collection.pending.length
      ? 'Часть сетей не подтвердила корзину'
      : '';

  const chosen = board.chosenVariant;
  const selectionKey = chosen ? JSON.stringify([ws.phone, activeBasketId, storeKey(chosen)]) : '';
  const openCheckout = () => {
    if (!chosen) return;
    setManualList(null);
    setPickedPlace(storeKey(chosen));
    setCheckoutKey(selectionKey);
  };
  const pickPlace = (index: number) => {
    try { sessionStorage.removeItem('korzina.checkout.return'); } catch { /* private mode */ }
    const selected = board.allVariants[index];
    setPickedPlace(selected ? storeKey(selected) : null);
  };
  const checkout = chosen && checkoutKey && checkoutKey === selectionKey &&
    (!manualList || manualList.stamp === ws.basketStamp) && (
    <CheckoutDialog key={JSON.stringify([basketStamp, orderLines(chosen)])} ws={ws} variant={chosen} basket={activeBasketId}
      listOnly={manualList?.code}
      close={() => { setManualList(null); setCheckoutKey(''); }}
      login={() => { setCheckoutKey(''); void handleLogout(); }}
      settings={() => { setCheckoutKey(''); navigate('settings'); }}
      refresh={handleRefreshLive} />
  );

  const recoveryNotice = !ws.isDemo && (syncPending || serverUnavailable || sessionExpired) ? (
    <div className="note warn spa-recovery-notice">
      <span role="status">{sessionExpired
        ? syncPending ? 'Изменения сохранены на телефоне. Сеанс завершён. Войдите снова.'
          : 'Сеанс завершён. Войдите снова, чтобы обновить корзину.'
        : syncPending
        ? 'Изменения сохранены на телефоне. Повторите отправку, чтобы обновить корзины.'
        : 'Не удалось связаться с сервером. Проверяем соединение.'}</span>
      {sessionExpired ? <button type="button" className="bt sm" aria-label="Войти снова в Мою корзину" onClick={handleRecoveryLogin}>Войти</button>
        : syncPending && <button type="button" className="bt sm" disabled={retryingSync}
        onClick={() => void retryPendingSync()}>{retryingSync ? 'Сохраняем…' : 'Повторить'}</button>}
    </div>
  ) : null;

  const leftScreenContent = (() => {
    if (screen === 'cheaper') {
      return (
        <CheaperScreen
          ws={ws}
          basketId={activeBasketId}
          onCheckout={openCheckout}
          board={board}
          itemsCount={items.length}
          applyBonuses={applyBonuses}
          activeCollecting={collectingChains}
          onToggleApplyBonuses={handleToggleApplyBonuses}
          onPickPlace={pickPlace}
          onAddTopupProduct={handleAddTopupProduct}
          onOpenBasketReplacements={() => {
            navigate('basket');
          }}
          onBack={() => navigate('basket')}
          onOpenSettings={() => navigate('settings')}
          onRefreshLive={handleRefreshLive}
        />
      );
    }

    if (screen === 'orders') {
      return (
        <Suspense fallback={screenFallback}>
        <OrdersScreen
          groupedOrders={groupedOrders}
          repeatedKey={ws.repeated && ws.baskets.some(b => b.id === ws.repeated?.basket) ? ws.repeated.key : null}
          onRepeatOrder={order => {
            if (ws.repeated?.key === order.key && ws.baskets.some(b => b.id === ws.repeated?.basket)) {
              handleSelectBasket(ws.repeated.basket);
            } else {
              handleRepeatOrder(order);
            }
          }}
          onBack={() => navigate('basket')}
          onOpenSettings={() => navigate('settings')}
        />
        </Suspense>
      );
    }

    if (screen === 'baskets') {
      return (
        <Suspense fallback={screenFallback}>
          <BasketsScreen
            ws={ws}
            activeBasketId={activeBasketId}
            onSelectBasket={handleSelectBasket}
            onCreateBasket={handleCreateBasket}
            onDeleteBasket={handleDeleteBasket}
            onBack={() => navigate('basket')}
          />
        </Suspense>
      );
    }

    if (screen === 'prices') {
      return (
        <Suspense fallback={screenFallback}>
        <PricesScreen
          ws={ws}
          items={items}
          isDesktop={isDesktop}
          onUpdateQty={handleUpdateQty}
          onOpenBasket={() => navigate('basket')}
          onOpenSettings={() => navigate('settings')}
        />
        </Suspense>
      );
    }

    if (screen === 'settings') {
      return (
        <Suspense fallback={screenFallback}>
        <SettingsScreen
          ws={ws}
          storeTotals={storeTotals}
          activeCollecting={collectingChains}
          onToggleStore={handleToggleStore}
          onUpdateStorePerk={handleUpdateStorePerk}
          onSaveAddress={handleSaveAddress}
          onToggleOffer={handleToggleOffer}
          onAddOffer={handleAddOffer}
          onDeleteOffer={handleDeleteOffer}
          onRefreshReceipts={refreshReceipts}
          onOpenPrices={() => navigate('prices')}
          onLogout={handleLogout}
          initialAuthStore={pendingAuthStore}
          onClearInitialAuthStore={() => setPendingAuthStore(null)}
        />
        </Suspense>
      );
    }

    return (
      <BasketScreen
        ws={ws}
        onCheckout={openCheckout}
        basketName={activeBasket?.name || 'Корзина'}
        items={items}
        habits={habits}
        board={board}
        viewMode={viewMode}
        isDesktop={isDesktop}
        applyBonuses={applyBonuses}
        activeCollecting={collectingChains}
        collectionNotice={collectionNotice}
        pendingPyat={Boolean(collection?.localStamp === basketStamp && collection?.expired && !collection.syncing && collection.pending.includes('pyaterochka'))}
        reportStores={collection?.starting.filter((code) => !collection.pending.includes(code) && ws.storeQuotes?.[code]?.stamp === collection.stamp) || []}
        onChangeView={handleChangeView}
        onUpdateQty={handleUpdateQty}
        onPickPlace={pickPlace}
        onToggleApplyBonuses={handleToggleApplyBonuses}
        onAddFromSearch={handleAddFromSearch}
        onSetFallback={handleSetFallback}
        onAddHabit={handleAddHabit}
        onAddTopupProduct={handleAddTopupProduct}
        onClearBasket={handleClearBasket}
        onRefreshLive={handleRefreshLive}
        onOpenOrders={() => navigate('orders')}
        onOpenBaskets={() => navigate('baskets')}
        onOpenPrices={() => navigate('prices')}
        onOpenSettings={() => navigate('settings')}
        onConnectStore={(code) => {
          if (KorzinaBridge.available()) {
            if (!KorzinaBridge.login(code)) notify('Вход не открылся. Повторите попытку.');
            return;
          }
          setPendingAuthStore(code);
          navigate('settings');
        }}
        onNotify={notify}
      />
    );
  })();

  if (isDesktop) {
    const fullWidthScreen = ['basket', 'cheaper', 'prices'].includes(screen);
    return (
      <div className="spa-desk-shell">
        {apkUpdate && <ApkUpdateBanner update={apkUpdate} />}
        {recoveryNotice}
        <header className="spa-desk-nav">
          <div className="spa-desk-nav-in">
            <button
              type="button"
              className="spa-desk-brand"
              onClick={() => navigate('basket')}
            >
              <span className="spa-brand-dot">
                <Icon name="cart" />
              </span>
              <strong>Моя корзина</strong>
              {ws.isDemo && <span className="spa-demo-tag">Демо</span>}
            </button>

            <nav className="spa-desk-links" aria-label="Навигация">
              <button
                type="button"
                className={screen === 'basket' || screen === 'cheaper' || screen === 'baskets' ? 'on' : ''}
                onClick={() => navigate('basket')}
              >
                <Icon name="cart" />
                <span>Корзина</span>
              </button>
              <button
                type="button"
                className={screen === 'prices' ? 'on' : ''}
                onClick={() => navigate('prices')}
              >
                <Icon name="list" />
                <span>Таблица цен</span>
              </button>
              <button
                type="button"
                className={screen === 'orders' ? 'on' : ''}
                onClick={() => navigate('orders')}
              >
                <Icon name="clock" />
                <span>Заказы</span>
              </button>
              <button
                type="button"
                className={screen === 'settings' ? 'on' : ''}
                onClick={() => navigate('settings')}
              >
                <Icon name="gear" />
                <span>Настройки</span>
              </button>
            </nav>

            <div className="spa-desk-user">
              <span>{ws.phoneLabel}</span>
            </div>
          </div>
        </header>

        <main className={`spa-desk-grid${fullWidthScreen ? ' full' : ''}`}>
          <div className="spa-desk-col spa-desk-left">{leftScreenContent}</div>
          {!fullWidthScreen && (
            <aside className="spa-desk-col spa-desk-right" aria-label="Где дешевле">
              <CheaperScreen
                ws={ws}
                basketId={activeBasketId}
                onCheckout={openCheckout}
                board={board}
                embedded
                applyBonuses={applyBonuses}
                activeCollecting={collectingChains}
                onToggleApplyBonuses={handleToggleApplyBonuses}
                onPickPlace={pickPlace}
                onAddTopupProduct={handleAddTopupProduct}
                onOpenBasketReplacements={() => {
                  navigate('basket');
                }}
                onRefreshLive={handleRefreshLive}
              />
            </aside>
          )}
        </main>
        {checkout}

        {toast && (
          <div className="spa-toast" role="status">
            {toast}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="ph spa-mobile-shell">
      {apkUpdate && <ApkUpdateBanner update={apkUpdate} />}
      {recoveryNotice}
      {leftScreenContent}
      {checkout}
      <MobileTabs
        active={screen === 'orders' || screen === 'settings' ? screen : 'basket'}
        itemsCount={items.length}
        onSelect={navigate}
      />
      {toast && (
        <div className="spa-toast" role="status">
          {toast}
        </div>
      )}
    </div>
  );
};
