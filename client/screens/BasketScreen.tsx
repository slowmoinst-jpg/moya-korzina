import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  buildStoreSearchUrl,
  formatMeasure,
  goods,
  NNBSP,
  num,
  qtyLabel,
  stepForUnit,
  STORE_HOME_URLS,
  unitLabel,
  where,
  whom,
  wholeText,
} from '../../src/shared/format';
import { purchasedProducts, rankProducts } from '../../src/shared/searchRank';
import {
  confirmReplacement,
  searchReplacements,
  searchServerCatalog,
} from '../api';
import {
  CoverageRing,
  formatExactOrWhole,
  MissingIcon,
  VariantListPanel,
  VariantPickerDropdown,
} from '../components/BasketInfographics';
import {
  ReceiptBottomSheet,
  ReceiptBreakdownList,
  SearchOverlaySheet,
} from '../components/BasketSheets';
import { ChainMark, Icon, MoneyWhole, ProductPic } from '../components/Icons';
import { StoreProductPicker } from '../components/StoreProductPicker';
import { KorzinaBridge } from '../device';
import {
  buildStorePartMeta,
  localSearchProducts,
  type BasketItemView,
  type StorePartMeta,
} from '../engine';
import type {
  ClientBoard,
  HabitItem,
  SearchResultItem,
  WorkspaceSnapshot,
} from '../types';
import {
  buildTrustProfile,
  estimateSingleStoreWithReplacements,
  rankTrustedReplacements,
} from '../utils/trust';
import { getUnconfirmedStores, reportTime } from '../utils/unconfirmed';
import {
  buildVariantOptions,
  getStoreThresholdInfo,
  getStoreTopupSuggestions,
  pluralGoods,
  pluralGoodsGenitive,
  pluralOrders,
} from '../utils/unifiedBasket';

interface BasketScreenProps {
  ws: WorkspaceSnapshot;
  basketId: number | null;
  basketStamp?: string | null;
  basketName: string;
  items: BasketItemView[];
  habits: HabitItem[];
  board: ClientBoard;
  viewMode: 'grid' | 'list';
  isDesktop: boolean;
  applyBonuses?: boolean;
  collectionNotice: string;
  reportStores: string[];
  pendingPyat?: boolean;
  activeCollecting?: string[];
  onChangeView: (mode: 'grid' | 'list') => void;
  onUpdateQty: (productId: number, nextQty: number) => void;
  onPickPlace: (placeIndex: number) => void;
  onToggleApplyBonuses?: (next: boolean) => void;
  onAddFromSearch: (item: SearchResultItem, store?: string, replaceId?: number) => void;
  onAddHabit: (habit: HabitItem) => void;
  onAddTopupProduct?: (productId: number, productName: string) => void;
  onClearBasket?: () => void;
  onRefreshLive?: () => void;
  onOpenOrders: () => void;
  onOpenBaskets: () => void;
  onOpenPrices: () => void;
  onOpenSettings: () => void;
  onConnectStore?: (storeCode: string) => void;
  onNotify: (msg: string) => void;
}

export const BasketScreen: React.FC<BasketScreenProps> = ({
  ws,
  basketId,
  basketStamp,
  basketName,
  items,
  habits,
  board,
  viewMode,
  isDesktop,
  applyBonuses = true,
  activeCollecting = [],
  collectionNotice,
  reportStores,
  pendingPyat = false,
  onChangeView,
  onUpdateQty,
  onPickPlace,
  onToggleApplyBonuses,
  onAddFromSearch,
  onAddHabit,
  onAddTopupProduct,
  onClearBasket,
  onRefreshLive,
  onOpenOrders,
  onOpenBaskets,
  onOpenPrices,
  onOpenSettings,
  onConnectStore,
  onNotify,
}) => {
  const [pickerOpen, setPickerOpen] = useState(false);
  const [receiptOpen, setReceiptOpen] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchTargetStore, setSearchTargetStore] = useState<string | null>(null);
  const [warnOpen, setWarnOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [confirmClear, setConfirmClear] = useState(false);
  const [catalog, setCatalog] = useState<string | null>(null);
  const [collapsedStores, setCollapsedStores] = useState<Record<string, boolean>>({});
  const [openTileKey, setOpenTileKey] = useState<string | null>(null);
  const [orderedCodes, setOrderedCodes] = useState<Record<string, boolean>>({});

  // Search & replacement state
  const [query, setQuery] = useState('');
  const [replacing, setReplacing] = useState<BasketItemView | null>(null);
  const [searchResults, setSearchResults] = useState<SearchResultItem[]>([]);
  const [searching, setSearching] = useState(false);
  const [observedStores, setObservedStores] = useState<string[] | null>(null);
  const [searchError, setSearchError] = useState('');
  const [confirmingId, setConfirmingId] = useState<number | null>(null);
  const [replaceError, setReplaceError] = useState<{ id: number; text: string } | null>(null);
  const [retry, setRetry] = useState(0);

  const menuRef = useRef<HTMLDivElement>(null);
  const tileTimerRef = useRef<number | null>(null);
  const searchRequestRef = useRef(0);
  const applying = useRef(false);
  const workspace = useRef(ws);
  workspace.current = ws;

  useEffect(() => {
    setOrderedCodes({});
  }, [basketId, basketStamp]);

  useEffect(() => {
    return () => {
      if (tileTimerRef.current) window.clearTimeout(tileTimerRef.current);
    };
  }, []);

  // Auto-collapse tile qty overlay after 3s (DESIGN.md)
  const activateTileOverlay = (key: string | null) => {
    setOpenTileKey(key);
    if (tileTimerRef.current) window.clearTimeout(tileTimerRef.current);
    if (key) {
      tileTimerRef.current = window.setTimeout(() => {
        setOpenTileKey((cur) => (cur === key ? null : cur));
      }, 3200);
    }
  };

  // Close overflow menu on outside click
  useEffect(() => {
    if (!menuOpen) return;
    const onDown = (ev: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(ev.target as Node)) {
        setMenuOpen(false);
        setConfirmClear(false);
      }
    };
    window.addEventListener('mousedown', onDown);
    return () => window.removeEventListener('mousedown', onDown);
  }, [menuOpen]);

  // Close active sheets/dropdown on Escape
  useEffect(() => {
    if (!pickerOpen && !receiptOpen && !searchOpen && !menuOpen) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key !== 'Escape') return;
      if (searchOpen) {
        setReplacing(null);
        setSearchTargetStore(null);
        setQuery('');
        setSearchOpen(false);
      } else if (receiptOpen) {
        setReceiptOpen(false);
      } else if (pickerOpen) {
        setPickerOpen(false);
      } else if (menuOpen) {
        setMenuOpen(false);
        setConfirmClear(false);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [pickerOpen, receiptOpen, searchOpen, menuOpen]);

  const storesByCode = useMemo(
    () => new Map(ws.stores.map((s) => [s.code, s])),
    [ws.stores]
  );
  const storeNameByCode = useMemo(
    () => new Map(ws.stores.map((s) => [s.code, s.name])),
    [ws.stores]
  );
  const productsById = useMemo(
    () => new Map(ws.products.map((p) => [p.id, p])),
    [ws.products]
  );
  const byId = useMemo(
    () => new Map(items.map((item) => [item.product_id, item])),
    [items]
  );
  const inBasketMap = useMemo(
    () => new Map(items.map((it) => [it.product_id, it.qty])),
    [items]
  );
  const inBasketIds = useMemo(
    () => new Set(items.map((it) => it.product_id)),
    [items]
  );

  const trustProfile = useMemo(
    () => buildTrustProfile(ws.history, ws.products),
    [ws.history, ws.products]
  );

  const unconfirmed = useMemo(
    () =>
      getUnconfirmedStores(
        ws.stores,
        ws.connections,
        ws.storeQuotes || {},
        reportStores,
        items.length,
        pendingPyat
      ),
    [ws.stores, ws.connections, ws.storeQuotes, reportStores, items.length, pendingPyat]
  );
  const actionable = useMemo(() => unconfirmed.filter((s) => s.action), [unconfirmed]);
  const passiveUnconfirmed = useMemo(() => unconfirmed.filter((s) => !s.action), [unconfirmed]);

  // Build unified variant list for top bar + dropdown
  const variantOptions = useMemo(
    () => buildVariantOptions(board, items.length, storesByCode),
    [board, items.length, storesByCode]
  );

  const chosen = board.chosenVariant || board.allVariants[0] || null;
  const selectedOption =
    variantOptions.find((o) => o.isSelected) || variantOptions[0] || null;

  const parts: StorePartMeta[] = useMemo(
    () => (chosen ? chosen.stores.map((sb) => buildStorePartMeta(ws, sb, productsById)) : []),
    [ws, chosen, productsById]
  );
  const partByCode = useMemo(
    () => new Map(parts.map((p) => [p.code, p])),
    [parts]
  );

  const assignedIds = useMemo(
    () => new Set(chosen?.stores.flatMap((store) => store.lines.map((line) => line.product_id)) || []),
    [chosen]
  );
  const missingItems = useMemo(
    () => (chosen ? items.filter((item) => !assignedIds.has(item.product_id)) : []),
    [chosen, items, assignedIds]
  );

  // Compute trusted replacements when chosen variant has missing items (especially 1-store variants)
  const chosenReplacementEstimate = useMemo(() => {
    if (!chosen || missingItems.length === 0 || !chosen.stores.length) return null;
    const primaryStore = chosen.stores[0];
    return estimateSingleStoreWithReplacements(
      primaryStore.store_code,
      primaryStore.store_name,
      chosen.total,
      items.length - missingItems.length,
      missingItems,
      ws,
      trustProfile,
      items.map((it) => it.product_id)
    );
  }, [chosen, missingItems, items, ws, trustProfile]);

  const hasAnyBonuses = useMemo(
    () =>
      Object.values(ws.storePerks || {}).some((p) => (p.bonus_balance || 0) > 0) ||
      Object.values(ws.storeQuotes || {}).some((q) => (q.bonus_balance || 0) > 0) ||
      parts.some((p) => p.breakdown.bonus_available > 0 || p.breakdown.bonus_applied > 0),
    [ws.storePerks, ws.storeQuotes, parts]
  );

  const minPriceInfo = (pid: number): { price: number; storeName: string } | null => {
    const pMap = ws.prices[String(pid)];
    if (!pMap) return null;
    let best: { price: number; storeName: string } | null = null;
    for (const [code, snap] of Object.entries(pMap)) {
      if (!snap.in_stock) continue;
      if (!best || snap.price < best.price) {
        best = { price: snap.price, storeName: storeNameByCode.get(code) || code };
      }
    }
    return best;
  };

  const handleSearchChange = (next: string) => {
    searchRequestRef.current += 1;
    setSearchResults([]);
    setSearchError('');
    setSearching(next.trim().length >= 2);
    setQuery(next);
  };

  const openAddSearch = (storeCode: string | null) => {
    setReplacing(null);
    setSearchTargetStore(storeCode);
    setPickerOpen(false);
    setReceiptOpen(false);
    setMenuOpen(false);
    handleSearchChange('');
    setSearchOpen(true);
  };

  const openReplacementSearch = (item: BasketItemView, storeCode?: string) => {
    setReplacing(item);
    setSearchTargetStore(storeCode || chosen?.stores[0]?.store_code || null);
    setPickerOpen(false);
    setReceiptOpen(false);
    setSearchOpen(true);
    setRetry((v) => v + 1);
    const grade = /(?:^|[\s,])([сc][012ов])(?=[\s,.]|$)/iu.exec(item.name);
    const count = /(\d+)\s*шт/iu.exec(item.name);
    const term =
      /яйц/iu.test(item.name) && grade
        ? ['Яйца', grade[1].replace(/c/iu, 'С'), count?.[0]].filter(Boolean).join(' ')
        : item.name.split(/\s+/).slice(0, 2).join(' ');
    handleSearchChange(term);
  };

  const closeSearch = () => {
    setReplacing(null);
    setSearchTargetStore(null);
    handleSearchChange('');
    setSearchOpen(false);
  };

  const stepItem = (productId: number, currentQty: number, unit: 'pcs' | 'kg', delta: number) => {
    const step = stepForUnit(unit);
    const raw = Math.round((currentQty + delta * step) * 1000) / 1000;
    const nextQty = raw <= 0.0001 ? 0 : raw;
    onUpdateQty(productId, nextQty);
    if (nextQty === 0) {
      activateTileOverlay(null);
    } else if (openTileKey) {
      activateTileOverlay(openTileKey);
    }
  };

  const storesInVariant = chosen?.stores || [];
  const scopeCodes = useMemo(() => {
    if (!replacing) return [];
    if (searchTargetStore) return [searchTargetStore];
    return storesInVariant.map((s) => s.store_code);
  }, [replacing, searchTargetStore, storesInVariant]);
  const scopeKey = scopeCodes.slice().sort().join(',');

  // Live catalog / replacement search effect
  useEffect(() => {
    if (!searchOpen) return;
    const request = ++searchRequestRef.current;
    setObservedStores(null);
    const q = query.trim();
    const snapshot = workspace.current;
    setSearchError('');
    setSearchResults([]);
    if (q.length < 2 || (replacing && !scopeKey)) {
      setSearching(false);
      return;
    }
    let current = true;
    setSearching(true);
    const timer = window.setTimeout(async () => {
      try {
        let rows: SearchResultItem[];
        if (replacing) {
          const stores = scopeKey.split(',');
          const targetProd = productsById.get(replacing.product_id);
          const refPrice = minPriceInfo(replacing.product_id)?.price ?? null;
          if (snapshot.isDemo) {
            const raw = localSearchProducts(snapshot, q, Infinity)
              .filter((r) => r.product.id !== replacing.product_id && r.product.unit === replacing.unit)
              .map((r) => {
                const prices = Object.fromEntries(
                  Object.entries(r.prices).filter(
                    ([code, p]) => stores.includes(code) && p.in_stock && p.price > 0
                  )
                );
                return { ...r, prices, available: true };
              })
              .filter((r) => Object.keys(r.prices).length > 0);
            rows = rankTrustedReplacements(
              raw,
              {
                category: targetProd?.category,
                referencePrice: refPrice,
                weight_g: replacing.weight_g,
                unit: replacing.unit,
              },
              trustProfile
            )
              .slice(0, 30)
              .map((r) => ({ ...r.row, trustTier: r.tier, trustLabel: r.label }));
          } else {
            const found = await searchReplacements(q, stores, replacing.unit, replacing.product_id);
            rows = found.results;
            if (current && request === searchRequestRef.current) {
              setObservedStores(found.observedStores ?? null);
            }
            if (rows.length === 0) {
              const localRaw = localSearchProducts(snapshot, q, Infinity)
                .filter((r) => r.product.id !== replacing.product_id && r.product.unit === replacing.unit)
                .map((r) => {
                  const prices = Object.fromEntries(
                    Object.entries(r.prices).filter(
                      ([code, p]) => stores.includes(code) && p.in_stock && p.price > 0
                    )
                  );
                  return { ...r, prices, available: true, small: 'По прошлым ценам' };
                })
                .filter((r) => Object.keys(r.prices).length > 0);
              if (localRaw.length > 0) {
                rows = rankTrustedReplacements(
                  localRaw,
                  {
                    category: targetProd?.category,
                    referencePrice: refPrice,
                    weight_g: replacing.weight_g,
                    unit: replacing.unit,
                  },
                  trustProfile
                )
                  .slice(0, 30)
                  .map((r) => ({ ...r.row, trustTier: r.tier, trustLabel: r.label }));
              }
            }
          }
        } else {
          rows = await searchServerCatalog(q, searchTargetStore || undefined);
          if (snapshot.isDemo || rows.length === 0) {
            const seen = new Set(rows.map((r) => r.product.id));
            const local = localSearchProducts(snapshot, q).filter((r) => !seen.has(r.product.id));
            rows = rankProducts([...rows, ...local], purchasedProducts(snapshot.history), undefined, q).slice(0, 30);
          }
        }
        if (current && request === searchRequestRef.current) setSearchResults(rows);
      } catch {
        if (!current || request !== searchRequestRef.current) return;
        if (replacing) {
          setSearchError('Не удалось проверить наличие. Попробуйте ещё раз.');
        } else {
          setSearchResults(localSearchProducts(snapshot, q));
        }
      } finally {
        if (current && request === searchRequestRef.current) setSearching(false);
      }
    }, 180);
    return () => {
      current = false;
      searchRequestRef.current++;
      window.clearTimeout(timer);
    };
  }, [searchOpen, query, scopeKey, replacing, searchTargetStore, ws.phone, ws.address, retry, trustProfile, productsById]);

  const visibleSearchResults = replacing
    ? searchResults.filter((row) =>
        Object.keys(row.prices).some((code) => scopeCodes.includes(code))
      )
    : searchResults;

  const noDataStores =
    observedStores && storesInVariant.filter((s) => !observedStores.includes(s.store_code));
  const replacementEmpty = !storesInVariant.length
    ? 'Выберите вариант заказа для подбора аналога.'
    : noDataStores?.length === storesInVariant.length
      ? 'Каталог магазина давно не обновлялся по адресу — попробуйте короче или откройте каталог.'
      : `По запросу «${query.trim()}» аналогов не нашлось — попробуйте короче (например, одно слово).`;

  const applyReplacement = async (
    row: SearchResultItem,
    store: string,
    targetItem: BasketItemView | null = replacing,
    confirmKey?: number
  ) => {
    if (!targetItem || applying.current) return;
    const request = searchRequestRef.current;
    const keyId = confirmKey ?? targetItem.product_id;
    applying.current = true;
    setConfirmingId(keyId);
    setReplaceError(null);
    try {
      const isKnownLocalProduct = row.product.id > 0 && productsById.has(row.product.id);
      const accepted =
        ws.isDemo || isKnownLocalProduct
          ? row
          : await confirmReplacement(row, store, targetItem.product_id);
      if (request !== searchRequestRef.current && targetItem === replacing) return;
      onAddFromSearch(accepted, store, targetItem.product_id);
      onNotify(`Замена выбрана: ${accepted.product.title || accepted.product.name}`);
      if (targetItem === replacing) {
        closeSearch();
      }
    } catch (error) {
      if (request !== searchRequestRef.current && targetItem === replacing) return;
      const stale = (error as { status?: number }).status === 409;
      const msg = stale
        ? 'Магазин не подтвердил наличие этого товара — выберите другой аналог'
        : 'Не удалось проверить наличие — попробуйте ещё раз';
      if (targetItem === replacing) {
        if (stale) setSearchResults((rows) => rows.filter((r) => r.product.id !== row.product.id));
        setSearchError(msg);
      } else {
        setReplaceError({ id: targetItem.product_id, text: msg });
      }
    } finally {
      applying.current = false;
      setConfirmingId(null);
    }
  };

  // Real order execution (Android WebView KorzinaBridge OR Web cart_link / clipboard)
  const handleOrderPart = (part: StorePartMeta) => {
    if (KorzinaBridge.available()) {
      if (part.needsLogin) {
        KorzinaBridge.login(part.code);
        onNotify(`Открываем вход ${part.where}…`);
        return;
      }
      if (orderedCodes[part.code]) {
        KorzinaBridge.openStore(part.code);
        return;
      }

      const storesMap: Record<
        string,
        Array<{ product_id: number; name: string; qty: number; unit: string }>
      > = {};
      for (const p of parts) {
        storesMap[p.code] = p.breakdown.lines.map((ln) => ({
          product_id: ln.product_id,
          name: ln.product_name,
          qty: ln.qty,
          unit: ln.unit,
        }));
      }

      const accepted = KorzinaBridge.ordered({
        stamp: basketStamp || '',
        basket: basketId,
        stores: storesMap,
      });

      const quote = ws.storeQuotes?.[part.code];
      const alreadyReadySingle =
        parts.length === 1 &&
        quote?.status === 'ready' &&
        (!basketStamp || !quote.stamp || quote.stamp === basketStamp);

      if (!accepted || alreadyReadySingle) {
        KorzinaBridge.openStore(part.code);
      }

      setOrderedCodes((prev) => ({ ...prev, [part.code]: true }));
      onNotify(
        accepted
          ? parts.length > 1
            ? `Заказ передан: собираем долю в ${part.name} и убираем лишнее в других сетях`
            : `Заказ передан в ${part.name}, лишнее в других сетях убираем`
          : `Открываем ${part.name}…`
      );
      return;
    }

    if (part.needsLogin) {
      if (onConnectStore) onConnectStore(part.code);
      else onOpenSettings();
      return;
    }

    const cartLink = ws.storeQuotes?.[part.code]?.cart_link || null;
    setOrderedCodes((prev) => ({ ...prev, [part.code]: true }));

    if (navigator.clipboard?.writeText) {
      const summary = part.breakdown.lines
        .map((l) => `${l.product_name} — ${qtyLabel(l.qty, l.unit)}`)
        .join('\n');
      void navigator.clipboard.writeText(summary).catch(() => {});
    }

    if (cartLink) {
      const a = document.createElement('a');
      a.href = cartLink;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      a.click();
      onNotify(`Открываем корзину ${part.where} (${goods(part.count)})`);
      return;
    }

    onNotify(`Список для ${part.name} скопирован (${goods(part.count)})`);
  };

  const handlePrimaryCta = () => {
    if (!parts.length) return;
    if (parts.length === 1) {
      handleOrderPart(parts[0]);
      return;
    }
    // For multi-store orders, open the first non-ordered store (or first store)
    const nextPart = parts.find((p) => !orderedCodes[p.code]) || parts[0];
    handleOrderPart(nextPart);
  };

  const toggleStoreCollapse = (code: string) => {
    setCollapsedStores((prev) => ({ ...prev, [code]: !prev[code] }));
  };

  const renderMissingSection = (storeCode: string | null, storeName: string | null) => {
    if (!missingItems.length) return null;
    const whereStore =
      storeCode && storeName ? where(storeCode, storeName) : 'в этих магазинах';

    return (
      <div className="ub-store-missing">
        <div className="ub-store-missing-cap">
          <MissingIcon />
          <span>Нет {whereStore}</span>
        </div>

        {missingItems.map((item) => {
          const isLastUnit = item.qty <= stepForUnit(item.unit) + 1e-9;
          const suggestion = chosenReplacementEstimate?.suggestions.get(item.product_id);
          const isBusy = confirmingId === item.product_id;
          const itemErr = replaceError?.id === item.product_id ? replaceError.text : null;

          return (
            <div key={item.product_id} className="ub-miss-inline">
              <div className="ub-miss-orig-row">
                <div className="ub-split-thumb ub-miss-orig-thumb">
                  <ProductPic photo={item.photo} title={item.name} />
                </div>
                <div className="ub-split-row-body">
                  <div className="ub-miss-wanted-name">{item.name}</div>
                  <div className="ub-split-row-sub">
                    <span>нужно {qtyLabel(item.qty, item.unit)}</span>
                  </div>
                </div>
                <div className="ub-mini-step">
                  <button
                    type="button"
                    aria-label={isLastUnit ? `Убрать ${item.name}` : `Уменьшить ${item.name}`}
                    onClick={() => stepItem(item.product_id, item.qty, item.unit, -1)}
                  >
                    <Icon name={isLastUnit ? 'trash' : 'minus'} className="i ub-i-xs" />
                  </button>
                  <span className="num">{num(item.qty)}</span>
                  <button
                    type="button"
                    aria-label={`Увеличить ${item.name}`}
                    onClick={() => stepItem(item.product_id, item.qty, item.unit, 1)}
                  >
                    <Icon name="plus" className="i ub-i-xs" />
                  </button>
                </div>
              </div>

              {suggestion ? (
                <div className="ub-miss-sug-box">
                  <div className="ub-miss-sug">
                    <div className="ub-sug-thumb">
                      <ProductPic
                        photo={suggestion.item.product.photo ?? null}
                        title={suggestion.item.product.title || suggestion.item.product.name}
                      />
                    </div>
                    <div className="ub-sug-info">
                      <div className="ub-sug-trust">
                        {suggestion.label} · есть{' '}
                        {where(suggestion.storeCode, storeNameByCode.get(suggestion.storeCode))}
                      </div>
                      <div className="ub-sug-name">
                        {suggestion.item.product.title || suggestion.item.product.name}
                      </div>
                      <div className="ub-sug-price num">
                        <MoneyWhole value={suggestion.lineTotal} />
                        {item.qty > 1 && (
                          <span className="ub-sug-unit">
                            {' '}
                            ({wholeText(suggestion.unitPrice)} × {num(item.qty)})
                          </span>
                        )}
                      </div>
                    </div>
                  </div>
                  {itemErr && (
                    <div className="ub-miss-err" role="status">
                      {itemErr}
                    </div>
                  )}
                  <div className="ub-miss-actions">
                    <button
                      type="button"
                      className="ub-btn-dark"
                      disabled={isBusy}
                      onClick={() =>
                        void applyReplacement(
                          suggestion.item,
                          suggestion.storeCode,
                          item,
                          item.product_id
                        )
                      }
                    >
                      {isBusy ? 'Выбираем…' : 'Выбрать'}
                    </button>
                    <button
                      type="button"
                      className="ub-btn-ghost ub-btn-search"
                      onClick={() => openReplacementSearch(item, storeCode || undefined)}
                    >
                      <Icon name="search" className="i ub-i-xs" />
                      <span>Подобрать аналог</span>
                    </button>
                  </div>
                </div>
              ) : (
                <div className="ub-miss-actions">
                  <button
                    type="button"
                    className="ub-btn-ghost ub-btn-search full"
                    onClick={() => openReplacementSearch(item, storeCode || undefined)}
                  >
                    <Icon name="search" className="i ub-i-xs" />
                    <span>Подобрать аналог</span>
                  </button>
                </div>
              )}
            </div>
          );
        })}
      </div>
    );
  };

  const renderStoreItems = (
    storeItems: Array<{ item: BasketItemView; linePrice?: number }>,
    storeCode: string | null
  ) => {
    if (viewMode === 'grid') {
      return (
        <div className="ub-grid">
          {storeItems.map(({ item, linePrice }) => {
            const tileKey = `${storeCode || 'all'}:${item.product_id}`;
            const isOverlay = openTileKey === tileKey;
            const isLastUnit = item.qty <= stepForUnit(item.unit) + 1e-9;

            return (
              <div
                key={item.product_id}
                className={`ub-tile${isOverlay ? ' is-active' : ''}`}
                onClick={() => activateTileOverlay(isOverlay ? null : tileKey)}
              >
                <div className="ub-tile-pic">
                  <ProductPic photo={item.photo} title={item.name} />
                  {isOverlay ? (
                    <div
                      className="ub-qty-overlay"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <button
                        type="button"
                        aria-label={isLastUnit ? `Убрать ${item.name}` : `Уменьшить ${item.name}`}
                        onClick={() => stepItem(item.product_id, item.qty, item.unit, -1)}
                      >
                        <Icon name={isLastUnit ? 'trash' : 'minus'} className="i ub-i-xs" />
                      </button>
                      <span className="num">{num(item.qty)}</span>
                      <button
                        type="button"
                        aria-label={`Увеличить ${item.name}`}
                        onClick={() => stepItem(item.product_id, item.qty, item.unit, 1)}
                      >
                        <Icon name="plus" className="i ub-i-xs" />
                      </button>
                    </div>
                  ) : (
                    <span className="ub-qty-badge num">{qtyLabel(item.qty, item.unit)}</span>
                  )}
                </div>
                {linePrice !== undefined && (
                  <div className="ub-tile-price num">
                    <MoneyWhole value={linePrice} />
                  </div>
                )}
                <div className="ub-tile-name">{item.name}</div>
              </div>
            );
          })}

          <button
            type="button"
            className="ub-add-tile-dashed"
            onClick={() => openAddSearch(storeCode)}
          >
            <span className="ub-add-tile-circle" aria-hidden="true">
              <Icon name="plus" className="i ub-i-sm" />
            </span>
            <span className="ub-add-tile-lbl">Добавить в корзину</span>
          </button>
        </div>
      );
    }

    return (
      <div className="ub-split-rows">
        {storeItems.map(({ item, linePrice }) => {
          const isLastUnit = item.qty <= stepForUnit(item.unit) + 1e-9;
          const weightText = formatMeasure(item.weight_g, item.unit, item.name);

          return (
            <div key={item.product_id} className="ub-split-row">
              <div className="ub-split-thumb">
                <ProductPic photo={item.photo} title={item.name} />
              </div>
              <div className="ub-split-row-body">
                <div className="ub-split-row-name">{item.name}</div>
                <div className="ub-split-row-sub">
                  {linePrice !== undefined && (
                    <>
                      <span className="ub-row-price num">
                        <MoneyWhole value={linePrice} />
                      </span>
                      <span>·</span>
                    </>
                  )}
                  <span>{weightText}</span>
                </div>
              </div>
              <div className="ub-mini-step">
                <button
                  type="button"
                  aria-label={isLastUnit ? `Убрать ${item.name}` : `Уменьшить ${item.name}`}
                  onClick={() => stepItem(item.product_id, item.qty, item.unit, -1)}
                >
                  <Icon name={isLastUnit ? 'trash' : 'minus'} className="i ub-i-xs" />
                </button>
                <span className="num">
                  {num(item.qty)}
                  {item.unit === 'kg' ? ' кг' : ''}
                </span>
                <button
                  type="button"
                  aria-label={`Увеличить ${item.name}`}
                  onClick={() => stepItem(item.product_id, item.qty, item.unit, 1)}
                >
                  <Icon name="plus" className="i ub-i-xs" />
                </button>
              </div>
            </div>
          );
        })}

        <button
          type="button"
          className="ub-add-row-dashed"
          onClick={() => openAddSearch(storeCode)}
        >
          <span className="ub-add-thumb" aria-hidden="true">
            <Icon name="plus" className="i ub-i-sm" />
          </span>
          <span className="ub-add-row-body">
            <span className="ub-add-row-title">Добавить в корзину</span>
            <span className="ub-add-row-sub">Найти товар для покупки</span>
          </span>
          <Icon name="search" className="i ub-i-xs ub-add-ic" />
        </button>
      </div>
    );
  };

  const primaryCtaLabel = useMemo(() => {
    if (!parts.length) return 'Выбрать товары';
    if (parts.length === 1) {
      const p = parts[0];
      if (orderedCodes[p.code]) return `✓ Открыть ${p.name}`;
      if (p.needsLogin) return `Подключить ${p.whom}`;
      return `Заказать ${p.where} →`;
    }
    return `Оформить ${pluralOrders(parts.length)} →`;
  }, [parts, orderedCodes]);

  const warnBadgeCount = unconfirmed.length;
  const showDesktopSplit = isDesktop && items.length > 0 && Boolean(chosen);

  return (
    <div className="spa-screen ub-screen">
      {/* Compact Sticky Top Bar */}
      <header className="ub-compact-header">
        {!isDesktop && items.length > 0 && selectedOption ? (
          <button
            type="button"
            className={`ub-variant-trigger${pickerOpen ? ' is-open' : ''}`}
            aria-expanded={pickerOpen}
            aria-label={`Выбрать вариант заказа: ${selectedOption.title}`}
            onClick={() => {
              setSearchOpen(false);
              setReceiptOpen(false);
              setMenuOpen(false);
              setPickerOpen((v) => !v);
            }}
          >
            <span className="ub-mark-stack">
              {selectedOption.codes.map((c) => (
                <ChainMark key={c} code={c} />
              ))}
            </span>
            <span className="ub-vt-mid">
              <span className="ub-vt-title">
                {!isDesktop && selectedOption.storeCount > 1
                  ? pluralOrders(selectedOption.storeCount)
                  : selectedOption.shortBarTitle}
              </span>
              <span className="ub-vt-meta">
                <span>
                  {selectedOption.have}/{selectedOption.of}
                </span>
                <span aria-hidden="true">·</span>
                <span className="ub-vt-del">
                  <svg
                    className="ub-vt-truck"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2.1"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    aria-hidden="true"
                  >
                    <path d="M1 3h15v13H1z" />
                    <path d="M16 8h4l3 3v5h-7V8z" />
                    <circle cx="5.5" cy="18.5" r="2.2" />
                    <circle cx="18.5" cy="18.5" r="2.2" />
                  </svg>
                  {selectedOption.delivery > 0 ? wholeText(selectedOption.delivery) : `0${NNBSP}₽`}
                </span>
              </span>
            </span>
            <span className="ub-vt-price num">
              <MoneyWhole value={selectedOption.total} />
            </span>
            <span className={`ub-vt-chev${pickerOpen ? ' is-rotated' : ''}`} aria-hidden="true">
              <Icon name="down" className="i ub-i-xs" />
            </span>
          </button>
        ) : (
          <button
            type="button"
            className="ub-basket-title-btn"
            onClick={onOpenBaskets}
            title={basketName}
          >
            <h1>Корзина</h1>
            <Icon name="down" className="i ub-i-xs" />
            {items.length > 0 && <span className="ub-title-cnt">{items.length}</span>}
          </button>
        )}

        <div className="ub-compact-tools">
          <button
            type="button"
            className="ub-tool-btn"
            aria-label="Найти и добавить товар"
            title="Добавить товар"
            onClick={() => openAddSearch(null)}
          >
            <Icon name="search" className="i ub-i-sm" />
          </button>

          {items.length > 0 &&
            (isDesktop ? (
              <div className="ub-view-seg" role="group" aria-label="Вид списка">
                <button
                  type="button"
                  className={viewMode === 'list' ? 'on' : ''}
                  aria-label="Списком"
                  aria-pressed={viewMode === 'list'}
                  onClick={() => onChangeView('list')}
                >
                  <Icon name="list" className="i ub-i-xs" />
                </button>
                <button
                  type="button"
                  className={viewMode === 'grid' ? 'on' : ''}
                  aria-label="Плиткой"
                  aria-pressed={viewMode === 'grid'}
                  onClick={() => onChangeView('grid')}
                >
                  <Icon name="grid" className="i ub-i-xs" />
                </button>
              </div>
            ) : (
              <button
                type="button"
                className="ub-tool-btn"
                aria-label={viewMode === 'list' ? 'Плиткой' : 'Списком'}
                title={viewMode === 'list' ? 'Показать плиткой' : 'Показать списком'}
                onClick={() => onChangeView(viewMode === 'list' ? 'grid' : 'list')}
              >
                <Icon name={viewMode === 'list' ? 'grid' : 'list'} className="i ub-i-sm" />
              </button>
            ))}

          {collectionNotice && items.length > 0 && (
            <button
              type="button"
              className={`ub-tool-btn ub-warn-btn${warnOpen ? ' on' : ''}`}
              aria-expanded={warnOpen}
              aria-label={collectionNotice}
              title={collectionNotice}
              onClick={() => {
                setWarnOpen((v) => {
                  const next = !v;
                  if (next) {
                    const scroller = document.querySelector('.ub-body');
                    if (scroller) scroller.scrollTop = 0;
                  }
                  return next;
                });
              }}
            >
              <Icon name="alert" className="i ub-i-xs" />
              {warnBadgeCount > 0 && <span className="num">{warnBadgeCount}</span>}
            </button>
          )}

          <div className="spa-more-wrap" ref={menuRef}>
            <button
              type="button"
              className="ub-tool-btn"
              aria-label="Ещё действия"
              aria-expanded={menuOpen}
              title="Ещё"
              onClick={() => {
                setMenuOpen((v) => !v);
                setConfirmClear(false);
              }}
            >
              <Icon name="more" className="i ub-i-sm" />
            </button>
            {menuOpen && (
              <div className="spa-more-menu" role="menu">
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    setMenuOpen(false);
                    onOpenBaskets();
                  }}
                >
                  <Icon name="bag" />
                  <span>Мои корзины ({goods(items.length)})</span>
                </button>
                {onRefreshLive && items.length > 0 && (
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setMenuOpen(false);
                      onRefreshLive();
                    }}
                  >
                    <Icon name="check" />
                    <span>Обновить цены</span>
                  </button>
                )}
                {!isDesktop && (
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setMenuOpen(false);
                      onOpenPrices();
                    }}
                  >
                    <Icon name="tag" />
                    <span>Цены по магазинам</span>
                  </button>
                )}
                {isDesktop && (
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setMenuOpen(false);
                      onOpenOrders();
                    }}
                  >
                    <Icon name="clock" />
                    <span>История заказов</span>
                  </button>
                )}
                {items.length > 0 && onClearBasket && (
                  confirmClear ? (
                    <button
                      type="button"
                      role="menuitem"
                      className="danger"
                      onClick={() => {
                        setConfirmClear(false);
                        setMenuOpen(false);
                        onClearBasket();
                      }}
                    >
                      <Icon name="trash" />
                      <span>Точно очистить корзину?</span>
                    </button>
                  ) : (
                    <button
                      type="button"
                      role="menuitem"
                      className="danger"
                      onClick={() => setConfirmClear(true)}
                    >
                      <Icon name="trash" />
                      <span>Очистить корзину</span>
                    </button>
                  )
                )}
              </div>
            )}
          </div>
        </div>
      </header>

      {/* Main Scrollable Workspace */}
      <div
        className={`ph-body ub-body${!isDesktop && items.length > 0 && chosen ? ' has-sticky-cta' : ''}${showDesktopSplit ? ' is-desk-split-body' : ''}`}
      >
        <div className={showDesktopSplit ? 'ub-desk-split' : ''}>
          <div className={showDesktopSplit ? 'ub-desk-main' : ''}>
        {!ws.address && (
          <button type="button" className="spa-addr-prompt" onClick={onOpenSettings}>
            <Icon name="pin" />
            <span>Укажите адрес доставки — цены и наличие зависят от него</span>
            <Icon name="next" />
          </button>
        )}

        {collectionNotice && items.length > 0 && warnOpen && (
          <div className="spa-warn-bar" role="status">
            <button
              type="button"
              className="spa-warn-head"
              aria-expanded={warnOpen}
              onClick={() => setWarnOpen(false)}
            >
              <span className="spa-warn-title">{collectionNotice}</span>
              <span className="spa-warn-chev open" aria-hidden="true">
                <Icon name="down" />
              </span>
            </button>
            {unconfirmed.length > 0 && (
              <div className="spa-warn-list">
                {actionable.map((store) => (
                  <div key={store.storeCode} className="spa-warn-item">
                    <span className="spa-warn-store">
                      <ChainMark code={store.storeCode} />
                      <span className="spa-warn-txt">
                        <strong>{store.storeName}</strong>
                        <span>
                          {[
                            reportStores.includes(store.storeCode) &&
                              reportTime(ws.storeQuotes?.[store.storeCode]?.updated_at),
                            store.label,
                          ]
                            .filter(Boolean)
                            .join(' · ')}
                        </span>
                        {store.action === 'store' && KorzinaBridge.available() && (
                          <span>В магазине нажмите «Собрать».</span>
                        )}
                      </span>
                    </span>
                    <button
                      type="button"
                      className="bt sm"
                      onClick={() => {
                        if (store.action === 'login') {
                          if (onConnectStore) onConnectStore(store.storeCode);
                          else onOpenSettings();
                        } else if (!KorzinaBridge.openStore(store.storeCode)) {
                          const home = STORE_HOME_URLS[store.storeCode];
                          if (home) window.open(home, '_blank', 'noopener,noreferrer');
                        }
                      }}
                    >
                      {store.action === 'address'
                        ? 'Выбрать адрес'
                        : store.action === 'store'
                          ? 'Открыть магазин'
                          : 'Войти'}
                    </button>
                  </div>
                ))}
                {passiveUnconfirmed.length > 0 && (
                  <div className="spa-warn-passive">
                    {passiveUnconfirmed.map((store) => (
                      <div key={store.storeCode} className="spa-warn-passive-row">
                        <ChainMark code={store.storeCode} />
                        <span>
                          <strong>{store.storeName}</strong> ·{' '}
                          {[
                            reportTime(ws.storeQuotes?.[store.storeCode]?.updated_at),
                            store.label,
                          ]
                            .filter(Boolean)
                            .join(' · ')}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        {activeCollecting.length > 0 && items.length > 0 && (
          <div className="spa-live-pill" role="status">
            <span className="spa-pulse" aria-hidden="true" />
            <span>
              Проверяем цены и наличие:{' '}
              {activeCollecting
                .slice(0, 3)
                .map((c) => storeNameByCode.get(c) || c)
                .join(', ')}
              {activeCollecting.length > 3 ? ` и ещё ${activeCollecting.length - 3}` : ''}
            </span>
          </div>
        )}

        {/* Unified Store Cards (same structure for 1, 2, or 3+ stores) */}
        {chosen && chosen.stores.length > 0 ? (
          <div className="ub-stores-stack">
            {chosen.stores.map((sb, gIdx) => {
              const storeMeta = storesByCode.get(sb.store_code);
              const part = partByCode.get(sb.store_code);
              const isSingleStore = chosen.stores.length === 1;
              const isCollapsed = !isSingleStore && Boolean(collapsedStores[sb.store_code]);
              const storeMissingCount = isSingleStore ? missingItems.length : 0;
              const totalStorePositions = sb.lines.length + storeMissingCount;
              const threshold = getStoreThresholdInfo(sb, storeMeta);
              const topups =
                threshold && onAddTopupProduct
                  ? getStoreTopupSuggestions(sb.store_code, threshold.shortfall, ws, inBasketIds, 3)
                  : [];

              const storeItems = sb.lines
                .map((ln) => {
                  const item = byId.get(ln.product_id);
                  return item ? { item, linePrice: ln.price } : null;
                })
                .filter((x): x is { item: BasketItemView; linePrice: number } => Boolean(x));

              const cartLink = ws.storeQuotes?.[sb.store_code]?.cart_link || null;
              const done = Boolean(orderedCodes[sb.store_code]);

              return (
                <section key={sb.store_code} className="ub-store-block">
                  {/* Show store header for multi-store splits; for single-store only show threshold banner when needed */}
                  {(!isSingleStore || threshold) && (
                    <div className={`ub-store-head${isSingleStore ? ' is-threshold-only' : ''}`}>
                      {!isSingleStore && (
                        <div className="ub-store-head-top">
                          <div className="ub-store-head-l">
                            <ChainMark code={sb.store_code} name={sb.store_name} />
                            <div className="ub-store-title-col">
                              <div className="ub-store-name-row">
                                <h2 className="ub-store-name">{sb.store_name}</h2>
                                <span className="ub-store-idx">
                                  {gIdx + 1}/{chosen.stores.length}
                                </span>
                              </div>
                              <div className="ub-store-sub-inline">
                                {storeMissingCount > 0 ? (
                                  <span className="ub-status-pill is-warn-txt">
                                    <MissingIcon />
                                    <span>нет {pluralGoodsGenitive(storeMissingCount)}</span>
                                  </span>
                                ) : (
                                  <span className="ub-status-pill is-ok-txt">
                                    <Icon name="check" className="i ub-i-xs" />
                                    <span>собрано {pluralGoods(sb.lines.length)}</span>
                                  </span>
                                )}
                              </div>
                            </div>
                          </div>

                          <div className="ub-store-head-r">
                            <CoverageRing
                              have={sb.lines.length}
                              total={totalStorePositions}
                              size={44}
                            />
                            <div className="ub-store-price num">
                              <MoneyWhole value={sb.total} />
                            </div>
                            <button
                              type="button"
                              className="ub-store-fold"
                              aria-label={isCollapsed ? 'Развернуть состав' : 'Свернуть состав'}
                              aria-expanded={!isCollapsed}
                              onClick={() => toggleStoreCollapse(sb.store_code)}
                            >
                              <Icon name={isCollapsed ? 'down' : 'next'} className="i ub-i-xs" />
                            </button>
                          </div>
                        </div>
                      )}

                      {/* Inline threshold progress bar (only when below min order or free delivery) */}
                      {!isCollapsed && threshold && (
                        <div className={`ub-inline-threshold${threshold.type === 'min' ? ' is-min' : ''}`}>
                          <div className="ub-th-row">
                            <span>
                              {threshold.type === 'min'
                                ? 'До минимального заказа '
                                : 'До бесплатной доставки '}
                              <strong className="num">
                                {formatExactOrWhole(threshold.shortfall)}
                              </strong>
                            </span>
                            <span className="ub-th-pct num">{threshold.pct}%</span>
                          </div>
                          <div className="ub-progress">
                            <div
                              className="ub-progress-fill"
                              style={{ width: `${threshold.pct}%` }}
                            />
                          </div>
                          {topups.length > 0 && onAddTopupProduct && (
                            <div className="ub-topups">
                              {topups.map((t) => (
                                <button
                                  key={t.id}
                                  type="button"
                                  className="ub-topup-btn"
                                  onClick={() => onAddTopupProduct(t.id, t.name)}
                                >
                                  <span>+</span>
                                  <span>{t.name}</span>
                                  <span className="ub-topup-p num">{wholeText(t.price)}</span>
                                </button>
                              ))}
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  )}

                  {/* Store Items Body */}
                  {!isCollapsed && (
                    <div className="ub-store-body">
                      {isSingleStore &&
                        missingItems.length > 0 &&
                        renderMissingSection(sb.store_code, sb.store_name)}

                      {renderStoreItems(storeItems, sb.store_code)}

                      {!isSingleStore && part && (
                        <div className="ub-store-foot">
                          <button
                            type="button"
                            className="ub-store-order-btn"
                            onClick={() => handleOrderPart(part)}
                          >
                            <span>
                              {done
                                ? `✓ Открыть ${part.name}`
                                : part.needsLogin
                                  ? `Подключить ${part.whom}`
                                  : `Открыть ${part.where}`}
                            </span>
                            <span className="num">
                              <MoneyWhole value={part.total} /> →
                            </span>
                          </button>
                          {!KorzinaBridge.available() && !part.needsLogin && (
                            <a
                              href={cartLink || buildStoreSearchUrl(part.code, part.breakdown.lines)}
                              target="_blank"
                              rel="noreferrer"
                              className="ub-ext-link"
                              aria-label={`Открыть сайт ${part.name}`}
                              title={`Открыть сайт ${part.name}`}
                            >
                              <Icon name="out" className="i ub-i-xs" />
                            </a>
                          )}
                        </div>
                      )}
                    </div>
                  )}
                </section>
              );
            })}

            {/* Multi-store missing items card (only when items are unavailable across all chosen stores) */}
            {chosen.stores.length > 1 && missingItems.length > 0 && (
              <section className="ub-store-block ub-missing-card">
                {renderMissingSection(null, null)}
              </section>
            )}
          </div>
        ) : items.length > 0 ? (
          /* Fallback when items exist but no store prices have arrived yet */
          <section className="ub-store-block">
            <div className="ub-store-head">
              <div className="ub-store-head-top">
                <div className="ub-store-head-l">
                  <div className="ub-store-title-col">
                    <h2 className="ub-store-name">{basketName}</h2>
                    <div className="ub-store-sub-inline">{pluralGoods(items.length)} · ждём цены сетей</div>
                  </div>
                </div>
              </div>
            </div>
            <div className="ub-store-body">
              {renderStoreItems(
                items.map((item) => {
                  const info = minPriceInfo(item.product_id);
                  return { item, linePrice: info ? info.price * item.qty : undefined };
                }),
                null
              )}
            </div>
          </section>
        ) : (
          <div className="ub-empty-card">
            <div className="ub-empty-txt">
              <strong>Корзина пока пустая</strong>
              <span>Добавьте товары — сразу покажем лучший вариант заказа по всем сетям</span>
            </div>
            <div className="ub-empty-actions">
              <button
                type="button"
                className="ub-cta-lime"
                onClick={() => openAddSearch(null)}
              >
                <Icon name="search" className="i ub-i-sm" />
                <span>Найти товары</span>
              </button>
              <button type="button" className="ub-btn-ghost" onClick={onOpenOrders}>
                <Icon name="clock" className="i ub-i-sm" />
                <span>История заказов</span>
              </button>
            </div>
          </div>
        )}

        {/* Habitual Quick-Add Strip */}
        {habits.length > 0 && (
          <section className="sec ub-habits-sec">
            <div className="sh">
              <h2>{items.length === 0 ? 'Быстро добавить' : 'Из привычного'}</h2>
            </div>
            <div className={items.length === 0 ? 'hab-grid' : 'hab-row'}>
              {habits.map((h) => {
                const info = minPriceInfo(h.pid);
                const isDue = h.why === 'пора докупить';
                return (
                  <button
                    key={h.pid}
                    type="button"
                    className="hc"
                    onClick={() => onAddHabit(h)}
                  >
                    <div className="hc-top">
                      <ProductPic photo={h.photo} title={h.name} />
                      <span className={`hc-tag${isDue ? ' due' : ''}`}>{h.why}</span>
                    </div>
                    <div className="nm">{h.name}</div>
                    <div className="hc-foot">
                      <span className="hc-price">
                        {info ? (
                          <>
                            от <MoneyWhole value={info.price} />
                          </>
                        ) : (
                          unitLabel(h.unit)
                        )}
                      </span>
                      <span className="hc-plus" aria-hidden="true">
                        <Icon name="plus" />
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>
          </section>
        )}
          </div>

          {showDesktopSplit && chosen && selectedOption && (
            <aside className="ub-desk-aside" aria-label="Варианты и расчёт заказа">
              <section className="ub-desk-summary">
                <div className="ub-desk-summary-head">
                  <div className="ub-desk-summary-l">
                    <span className="ub-mark-stack">
                      {selectedOption.codes.map((c) => (
                        <ChainMark key={c} code={c} />
                      ))}
                    </span>
                    <div className="ub-desk-summary-titles">
                      <h2>{selectedOption.title}</h2>
                      <span>
                        {selectedOption.liveVerified ? '✓ Живые цены' : 'Пересчитано'} · {board.when}
                      </span>
                    </div>
                  </div>
                  <CoverageRing have={selectedOption.have} total={selectedOption.of} size={42} />
                </div>

                <ReceiptBreakdownList variant={chosen} applyBonuses={applyBonuses} />

                <button
                  type="button"
                  className="ub-cta-lime ub-desk-cta"
                  onClick={handlePrimaryCta}
                >
                  {primaryCtaLabel}
                </button>
              </section>

              {variantOptions.length > 0 && (
                <section className="ub-desk-variants">
                  <div className="ub-desk-variants-head">
                    <h3>Варианты заказа</h3>
                    <span className="cnt">{variantOptions.length}</span>
                  </div>
                  <VariantListPanel
                    options={variantOptions}
                    hasAnyBonuses={hasAnyBonuses}
                    applyBonuses={applyBonuses}
                    onToggleApplyBonuses={onToggleApplyBonuses}
                    onSelect={onPickPlace}
                  />
                </section>
              )}
            </aside>
          )}
        </div>
      </div>

      {/* Pinned Bottom Checkout Bar (Mobile) */}
      {!isDesktop && items.length > 0 && chosen && (
        <div className="ub-bottom-bar">
          <button
            type="button"
            className="ub-total-trigger"
            onClick={() => {
              setPickerOpen(false);
              setSearchOpen(false);
              setMenuOpen(false);
              setReceiptOpen(true);
            }}
          >
            <span className="ub-total-sum num">
              <MoneyWhole value={chosen.total} />
            </span>
            <span className="ub-total-sub">
              <span>Расчёт</span>
              {selectedOption && (
                <span>
                  · доставка {selectedOption.delivery > 0 ? wholeText(selectedOption.delivery) : `0${NNBSP}₽`}
                </span>
              )}
              <Icon name="down" className="i ub-i-xs" />
            </span>
          </button>

          <button
            type="button"
            className="ub-cta-lime"
            onClick={handlePrimaryCta}
          >
            {primaryCtaLabel}
          </button>
        </div>
      )}

      {/* Infographic Variant Picker Dropdown */}
      <VariantPickerDropdown
        open={pickerOpen}
        options={variantOptions}
        hasAnyBonuses={hasAnyBonuses}
        applyBonuses={applyBonuses}
        onToggleApplyBonuses={onToggleApplyBonuses}
        onSelect={onPickPlace}
        onClose={() => setPickerOpen(false)}
      />

      {/* Search & Analog Picker Bottom Sheet */}
      <SearchOverlaySheet
        open={searchOpen}
        ws={ws}
        query={query}
        searching={searching}
        searchError={searchError}
        results={visibleSearchResults}
        habits={habits}
        replacing={replacing}
        targetStoreCode={searchTargetStore}
        targetStoreName={searchTargetStore ? storeNameByCode.get(searchTargetStore) || searchTargetStore : null}
        scopeStoreCodes={scopeCodes}
        replacementEmpty={replacementEmpty}
        inBasketMap={inBasketMap}
        confirmingId={confirmingId}
        storeNameByCode={storeNameByCode}
        onQueryChange={handleSearchChange}
        onRetry={() => setRetry((v) => v + 1)}
        onClose={closeSearch}
        onAddProduct={(item, storeCode) => {
          onAddFromSearch(item, storeCode);
          onNotify(`Добавлено: ${item.product.title || item.product.name}`);
        }}
        onAddHabit={onAddHabit}
        onStepQty={stepItem}
        onChooseReplacement={(row, storeCode) => {
          void applyReplacement(row, storeCode, replacing, row.product.id);
        }}
        onOpenStoreCatalog={(code) => setCatalog(code)}
      />

      {/* Receipt Breakdown Bottom Sheet */}
      <ReceiptBottomSheet
        open={receiptOpen}
        variant={chosen}
        when={board.when}
        address={ws.address}
        hasAnyBonuses={hasAnyBonuses}
        applyBonuses={applyBonuses}
        onToggleApplyBonuses={onToggleApplyBonuses}
        onRefreshLive={onRefreshLive}
        onClose={() => setReceiptOpen(false)}
      />

      {/* Full Store Catalog Dialog (fallback for browsing specific chain catalog) */}
      {catalog && (
        <StoreProductPicker
          ws={ws}
          code={catalog}
          name={storeNameByCode.get(catalog) || catalog}
          quantities={inBasketMap}
          add={onAddFromSearch}
          close={() => setCatalog(null)}
        />
      )}
    </div>
  );
};
