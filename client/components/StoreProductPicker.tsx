import React, { useEffect, useRef, useState } from 'react';
import type { BasketItemView } from '../engine';
import { canChoose } from '../utils/replacement';
import { qtyLabel } from '../../src/shared/format';
import { searchServerCatalog } from '../api';
import { purchasedProducts, rankProducts } from '../../src/shared/searchRank';
import { searchPrice } from '../../src/shared/searchPrice';
import { packSuffix, productSize } from '../../src/shared/packSize';
import { Icon, MoneyExact } from './Icons';
import { SearchPic } from './SearchPic';
import type { SearchResultItem, WorkspaceSnapshot } from '../types';

interface Props {
  ws: WorkspaceSnapshot;
  code: string;
  name: string;
  quantities: Map<number, number>;
  replacing: BasketItemView;
  confirmingId: number | null;
  error: string;
  choose: (item: SearchResultItem, store: string) => void;
  changeQuery: () => void;
  close: () => void;
}

export function StoreProductPicker({ ws, code, name, quantities, replacing, confirmingId, error, choose, changeQuery, close }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [query, setQuery] = useState('');
  const [remote, setRemote] = useState<SearchResultItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => { dialog.current?.showModal(); }, []);
  useEffect(() => {
    let current = true;
    setRemote([]);
    setFailed(false);
    const search = query.trim();
    setLoading(search.length >= 2);
    if (search.length < 2 || ws.isDemo) { setLoading(false); return; }
    const timer = window.setTimeout(async () => {
      try {
        const rows = await searchServerCatalog(search, code);
        if (current) setRemote(rows);
      } catch { if (current) setFailed(true); }
      finally { if (current) setLoading(false); }
    }, 180);
    return () => { current = false; clearTimeout(timer); };
  }, [code, query, ws.phone, ws.isDemo, ws.address, String(ws.point)]);

  const valid = (row: SearchResultItem) => canChoose(ws, { item: replacing }, row, code);
  const matches = new Map(remote.filter(valid).map(row => [row.product.id, row]));
  for (const product of ws.products) {
    const prices = ws.prices[product.id] || {};
    const title = product.title || product.name;
    if (matches.has(product.id) || !prices[code] ||
        !(title + ' ' + product.name).toLowerCase().includes(query.trim().toLowerCase())) continue;
    const row = { product, prices, small: '', chainsCount: Object.keys(prices).length };
    if (valid(row)) matches.set(product.id, row);
  }
  const results = rankProducts([...matches.values()], purchasedProducts(ws.history), code).slice(0,30);
  return <dialog ref={dialog} className="store-picker" onClose={close} onCancel={close} aria-label={'Выбрать аналог · ' + name}>
    <div className="picker-head"><h2>Аналог · {name}</h2><button type="button" className="ibtn" aria-label="Закрыть" onClick={close}><Icon name="x" /></button></div>
    <div className="picker-context">{replacing.name} · {qtyLabel(replacing.qty, replacing.unit)}<br />Заменим только там, где товара нет.</div>
    <input type="search" className="ub-search-inp" aria-label={'Найти товар · ' + name} placeholder="Найти аналог в магазине" value={query}
      onChange={e => { changeQuery(); setRemote([]); setQuery(e.target.value); }} />
    {error && <div className="picker-error" role="status">{error}</div>}
    <div className="picker-list">{loading && <p role="status">Ищем…</p>}
      {failed && <p role="status">Поиск по сети недоступен. Показаны сохранённые товары.</p>}
      {!loading && !results.length && <p>{query.length < 2 ? 'Введите хотя бы две буквы названия' : 'Товаров не найдено'}</p>}
      {results.map(row => {
        const offer = row.prices[code];
        const price = searchPrice(offer);
        const suffix = price?.perKg ? ' /кг'
          : row.product.unit === 'kg' && offer.weight_g ? packSuffix(offer.weight_g, offer.raw_name) : '';
        return <div className="picker-row" key={row.product.id}>
          <SearchPic item={row} /><div>
            {price && <div className="search-price"><MoneyExact value={price.value} />{suffix}</div>}
            <strong>{row.product.title || offer.raw_name || row.product.name}</strong>
            {!!row.product.weight_g && <div>{productSize(row.product, offer.raw_name)}</div>}
            {quantities.has(row.product.id) && <small>Отдельно в списке · {qtyLabel(quantities.get(row.product.id)!, row.product.unit)}</small>}
          </div>
          <button className="ub-btn-dark sm" type="button" disabled={confirmingId !== null}
            aria-label={'Выбрать ' + row.product.name}
            onClick={() => choose(row, code)}>
            {confirmingId === row.product.id ? '…' : 'Выбрать'}</button>
        </div>;
      })}</div>
  </dialog>;
}
