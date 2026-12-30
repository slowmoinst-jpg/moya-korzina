import React, { useEffect, useRef, useState } from 'react';
import type { Variant } from '../../src/types';
import type { WorkspaceSnapshot } from '../types';
import { goods, rub, STORE_HOME_URLS } from '../../src/shared/format';
import { requestCartLink } from '../api';
import { KorzinaBridge } from '../device';
import { collectionContext, connected, confirmedCart, currentLink, hasCurrentExtraItems, openCartForReview, orderLines, shoppingLine, storeKey, storeLink, transferWarnings } from '../utils/checkout';
import { getStoreThresholdInfo } from '../utils/unifiedBasket';
import { ChainMark, Icon } from './Icons';

const WAITING_FOR_STORE = 'Собираем корзину. Когда магазин ответит, её можно будет открыть.';

interface Props {
  ws: WorkspaceSnapshot;
  variant: Variant;
  basket: number | null;
  listOnly?: string;
  close: () => void;
  login: () => void;
  refresh: () => Promise<'demo' | 'pending' | 'read' | 'failed'>;
  settings: () => void;
}

export function CheckoutDialog({ ws, variant, basket, listOnly, close, login, refresh, settings }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const waitingForStore = useRef<string | null>(null);
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState<string[]>([]);
  const [completed, setCompleted] = useState<string[]>([]);
  const [orderWarnings, setOrderWarnings] = useState<{ selection: string; codes: string[] }>({ selection: '', codes: [] });
  const [refreshing, setRefreshing] = useState(false);
  const [preparing, setPreparing] = useState('');
  const [links, setLinks] = useState<Record<string, { stamp: string; url: string }>>({});
  const [linkError, setLinkError] = useState<{ store: string; message: string } | null>(null);
  const [sent, setSent] = useState(() => {
    try {
      const back = JSON.parse(sessionStorage.getItem('korzina.checkout.return') || 'null');
      return Boolean(back?.sent && back.phone === ws.phone && back.basket === basket &&
        back.stamp === ws.basketStamp && back.lines === JSON.stringify(orderLines(variant)));
    } catch { return false; }
  });
  const android = KorzinaBridge.available();
  const split = variant.stores.length > 1;
  const stamp = ws.basketStamp;
  const reviews = KorzinaBridge.cartReviews(basket, stamp);
  const stores = orderLines(variant);
  const selection = JSON.stringify({ stamp, basket, stores });
  const storeUrl = (s: Variant['stores'][number]) => {
    const saved = links[s.store_code];
    if (saved && saved.stamp === selection) return saved.url;
    if (s.lines.some(l => l.expected_product_id != null)) return null;
    return currentLink(s.store_code, ws.storeQuotes?.[s.store_code], stamp,
      split || variant.missing_products.length > 0, s.lines.length, basket);
  };
  const readyForSplit = variant.stores.every(s => {
    const c = ws.connections[s.store_code];
    const quote = ws.storeQuotes?.[s.store_code];
    return connected(c) && !s.below_min_order && !(quote?.stamp === stamp && quote?.reason === 'login');
  });
  useEffect(() => { dialog.current?.showModal(); }, []);
  useEffect(() => {
    if (message) dialog.current?.querySelector('[role="status"]')?.scrollIntoView({ block: 'nearest' });
  }, [message]);
  useEffect(() => {
    if (!android || ws.isDemo || listOnly) return;
    function check() {
      const { going, soon } = KorzinaBridge.busy();
      const active = [...going, ...soon];
      setBusy(active);
      if (waitingForStore.current && !active.includes(waitingForStore.current)) {
        waitingForStore.current = null;
        setMessage(current => current === WAITING_FOR_STORE ? '' : current);
      }
      if (sent) {
        setCompleted(KorzinaBridge.orderResults(selection));
        setOrderWarnings({ selection, codes: KorzinaBridge.orderWarnings(selection) });
      }
    }
    check();
    const timer = window.setInterval(check, 800);
    return () => window.clearInterval(timer);
  }, [android, ws.isDemo, sent, selection, listOnly]);

  async function makeLink(code: string) {
    if (!stamp || !basket || ws.isDemo || preparing) return;
    setPreparing(code);
    setLinkError(null);
    try {
      const lines = stores[code];
      const expected = lines.some(l => l.expected_product_id != null)
        ? lines.map(l => l.expected_product_id ?? l.product_id) : undefined;
      const skus = expected ? lines.map(l => l.expected_sku ?? null) : undefined;
      const result = await requestCartLink(code, basket, stamp, lines.map(l => l.product_id), expected, skus);
      const url = result.stamp === stamp ? storeLink(code, result.url) : null;
      if (!url) throw new Error('Ссылка не подходит к этой корзине. Обновите данные.');
      setLinks(prev => ({ ...prev, [code]: { url, stamp: selection } }));
    } catch (e) {
      const fallback = 'Не удалось создать ссылку. Войдите в магазин или скопируйте список.';
      const status = (e as { status?: number }).status;
      setLinkError({ store: code, message: status && [400, 409, 422, 424].includes(status) && e instanceof Error ? e.message : fallback });
    } finally {
      setPreparing('');
    }
  }
  function describe(line: Variant['stores'][number]['lines'][number]) {
    const product = ws.products.find(p => p.id === (line.expected_product_id ?? line.product_id));
    return shoppingLine(line, product?.weight_g, product?.name, product?.title);
  }
  function shoppingList(code: string) {
    const store = variant.stores.find(s => s.store_code === code);
    return store?.lines.map(l => describe(l) + (l.note ? ' · ' + l.note : '')).join('\n') ?? '';
  }
  async function copy(code: string) {
    const list = shoppingList(code);
    if (!list) return;
    try {
      await navigator.clipboard.writeText(list);
      setMessage('Список скопирован. Добавьте в магазине только недостающие товары.');
    } catch {
      setMessage(listOnly ? 'Выделите текст списка и скопируйте вручную.' :
        'Скопировать не удалось. Раскройте список и выделите текст вручную.');
    }
  }
  function rememberSelection(dispatched: boolean) {
    try {
      sessionStorage.setItem('korzina.checkout.return', JSON.stringify({
        phone: ws.phone, basket, stamp, key: storeKey(variant), sent: dispatched, lines: JSON.stringify(stores),
      }));
    } catch { /* A private WebView may disable session storage. */ }
  }
  async function refreshCheckout() {
    if (refreshing) return;
    setRefreshing(true);
    setMessage('Проверяем цены и наличие…');
    try {
      const result = await refresh();
      setMessage(result === 'pending' ? 'Проверка началась. Ждём ответа магазинов.' :
        result === 'read' ? 'Показаны последние данные с сервера. Сверьте цены в магазине.' :
        'Не удалось получить данные. Проверьте соединение.');
    } finally {
      setRefreshing(false);
    }
  }
  function prepare() {
    if (ws.isDemo || !stamp || !basket) return false;
    if (!KorzinaBridge.ordered({ stamp, basket, stores, context: collectionContext(ws, basket, stamp) })) {
      setMessage('Сборка не началась. Обновите данные и попробуйте ещё раз.');
      return false;
    }
    const { going, soon } = KorzinaBridge.busy();
    setBusy([...going, ...soon]);
    rememberSelection(true);
    setSent(true);
    setMessage('Выбор сохранён. Перед оплатой сверьте товары и итог в каждом магазине.');
    return true;
  }
  if (listOnly && !ws.isDemo) {
    const store = variant.stores.find(s => s.store_code === listOnly);
    const list = shoppingList(listOnly);
    return <dialog className="checkout-dialog spa-modal" ref={dialog} onClose={close} aria-labelledby="list-title">
      <div className="spa-modal-head">
        <div className="spa-modal-title"><h3 id="list-title">Список покупок</h3></div>
        <button className="ibtn" type="button" aria-label="Закрыть" onClick={close}><Icon name="x" /></button>
      </div>
      <div className="spa-modal-body">
        {store && list ? <>
          <div className="checkout-title"><ChainMark code={listOnly}/><strong>{store.store_name}</strong>
            <span>{goods(store.lines.length)}</span></div>
          <p className="spa-modal-desc">Проверьте, что уже есть в корзине магазина. Добавьте только недостающие товары.</p>
          <button type="button" className="bt lime" onClick={() => void copy(listOnly)}>Скопировать список</button>
          {message && <p className="checkout-status" role="status">{message}</p>}
          <p style={{whiteSpace: 'pre-line', overflowWrap: 'anywhere', userSelect: 'text'}}>{list}</p>
        </> : <p className="checkout-warning">Список изменился. Откройте корзину и проверьте товары.</p>}
        <button type="button" className="bt" onClick={close}>К корзине</button>
      </div>
    </dialog>;
  }
  return <dialog className="checkout-dialog spa-modal" ref={dialog} onClose={close} aria-labelledby="checkout-title">
    <div className="spa-modal-head">
      <div className="spa-modal-title"><h3 id="checkout-title">{ws.isDemo ? 'Демо-корзина' : split ? 'Корзины в магазинах' : 'Проверка корзины'}</h3></div>
      <button className="ibtn" type="button" aria-label="Закрыть" onClick={close}><Icon name="x" /></button>
    </div>
    {ws.isDemo ? <div className="spa-modal-body">
      <p>Это пример покупки. Товары из демо не попадут в магазины.</p>
      <p className="spa-modal-desc">Войдите по номеру телефона, укажите адрес доставки и соберите свой список.</p>
      <button className="bt lime" onClick={login}>Войти по телефону</button>
      <button className="bt" onClick={close}>Остаться в демо</button>
    </div> : <div className="spa-modal-body">
      {message && <p className="checkout-status" role="status">{message}</p>}
      {!stamp && <p className="checkout-warning">Список ещё не сохранён на сервере. Проверьте соединение и обновите данные перед сборкой.</p>}
      {!ws.address ? <button className="bt" onClick={settings}>Указать адрес доставки</button> :
        <p className="spa-modal-desc">{ws.address}</p>}
      {variant.missing_products.length > 0 && <p className="checkout-warning">В заказ не войдут товары ({variant.missing_products.length}) — {variant.missing_products.join(', ')}</p>}
      {!split && android && !sent && readyForSplit && stamp && !reviews.includes(variant.stores[0].store_code) &&
        !hasCurrentExtraItems(variant.stores[0].store_code, ws.storeQuotes?.[variant.stores[0].store_code], stamp, basket) &&
        !storeUrl(variant.stores[0]) &&
        <p className="spa-modal-desc">При переходе в магазин приложение уберёт из других корзин товары, которые добавило само.</p>}
      {split && android && !sent && readyForSplit && stamp && <>
        <p className="spa-modal-desc">В каждом магазине останется его часть списка. Из других корзин приложение уберёт товары, которые добавило само.</p>
        <button className="bt lime" onClick={prepare} disabled={busy.some(code => code in stores)}>Распределить по магазинам</button>
      </>}
      {variant.stores.map(s => {
        const code = s.store_code;
        const conn = ws.connections[code];
        const quote = ws.storeQuotes?.[code];
        const waiting = busy.includes(code);
        const edited = !waiting && reviews.includes(code);
        const hasExtra = !waiting && !edited && (!(split && sent) && hasCurrentExtraItems(code, quote, stamp, basket) ||
          (sent && orderWarnings.selection === selection && orderWarnings.codes.includes(code)));
        const fromQuote = !split && !variant.missing_products.length && !!basket &&
          !s.lines.some(l => l.expected_product_id != null) &&
          quote?.basket_id === basket && quote.store_code === code && confirmedCart(quote, stamp, s.lines.length);
        const ready = !edited && !hasExtra && (fromQuote || (sent && completed.includes(code)));
        // На витрине Дикси показана корзина со сбором, но без доставки.
        const cartSubtotal = !edited && code === 'dixy' && s.network_total != null && s.delivery_known &&
          s.delivery > 0 && s.cart_subtotal != null && s.cart_subtotal > 0 &&
          Math.abs(s.cart_subtotal + s.delivery - s.network_total) < 0.005 ? s.cart_subtotal : null;
        const link = ready || edited || hasExtra ? null : storeUrl(s);
        const supportsLink = code === 'lenta' || code === 'vkusvill';
        const needsLogin = !link && (!connected(conn) || (quote?.stamp === stamp && quote?.reason === 'login'));
        const distributeFirst = split && !sent && readyForSplit && !!stamp;
        const canRequestLink = supportsLink && !ready && !link && !edited && !hasExtra && !!stamp && (!android || needsLogin || (split && !readyForSplit));
        const threshold = getStoreThresholdInfo(s, ws.stores.find(st => st.code === code));
        const open = () => {
          rememberSelection(sent);
          if (!split && !link && !sent && !prepare()) return;
          // Сохранение выбора может запустить новую сборку даже при готовом отчёте.
          if (!link) {
            const { going, soon } = KorzinaBridge.busy();
            if (going.includes(code) || soon.includes(code)) {
              waitingForStore.current = code;
              setBusy([...going, ...soon]);
              setMessage(WAITING_FOR_STORE);
              return;
            }
          }
          // A saved choice also exists if a shop refused the request or the phone skipped it.
          const assembled = fromQuote || (sent && KorzinaBridge.orderResults(selection).includes(code));
          if (!basket || !KorzinaBridge.openCart(code, stores[code], link, assembled, basket, stamp ?? undefined)) {
            setMessage('Магазин не открылся. Попробуйте ещё раз или скопируйте список.');
          }
        };
        const review = () => {
          rememberSelection(sent);
          if (!openCartForReview(code, stores[code], basket, stamp ?? undefined)) {
            setMessage('Магазин не открылся. Попробуйте ещё раз.');
          }
        };
        return <section key={code} className="checkout-store">
          <div className="checkout-title">
            <ChainMark code={code}/><strong>{s.store_name}</strong>
            <span>{cartSubtotal != null ? 'С доставкой' : s.network_total != null ? 'В магазине' : 'Расчёт'} {rub(s.network_total ?? (s.total + s.discount))}</span>
          </div>
          {cartSubtotal != null && <p className="spa-modal-desc">В корзине {rub(cartSubtotal)} · Доставка {rub(s.delivery)}</p>}
          {s.discount > 0 && <p className="spa-modal-desc">С учётом кэшбэка {rub(s.total)}</p>}
          <details><summary>{goods(s.lines.length)} · Состав</summary>
            {s.lines.map(l => <p key={l.product_id}>{describe(l)} · {rub(l.price)}</p>)}
          </details>
          {s.lines.filter(l => l.note).map(l => <div className="ub-pack-note" key={l.product_id}>{l.product_name} · {l.note}</div>)}
          {transferWarnings(s, ws.prices, android && !link).map(text =>
            <p className="checkout-warning" key={text}>{text}</p>)}
          {threshold?.type === 'min' && <p className="checkout-warning">До минимального заказа не хватает {rub(threshold.shortfall)}</p>}
          {hasExtra && <p className="checkout-warning">В корзине магазина есть товары сверх списка. Сверьте состав перед оплатой.</p>}
          {edited && <p className="checkout-warning">Корзина магазина могла измениться. Сверьте товары и сумму перед заказом.</p>}
          {!edited && !hasExtra && <p className="spa-modal-desc">{waiting ? 'Собираем корзину…' :
            link && code === 'lenta' ? 'Если видите список, нажмите «Добавить в корзину». Проверьте адрес и способ получения — «Лента» может выбрать самовывоз. Обновите страницу корзины и сверьте цены и минимум заказа. Стоимость сборки и доставки смотрите в разделе «Подробнее».' :
            link ? 'Сверьте товары по ссылке, количество, цены и адрес доставки.' :
            distributeFirst ? 'Сначала распределите список между магазинами.' :
            canRequestLink ? 'Можно передать эти товары по ссылке. Адрес и цены проверьте в магазине.' :
            needsLogin && android ? 'Для сборки войдите в магазин на этом телефоне.' :
            ready ? 'В отчёте есть все позиции. Перед оплатой проверьте адрес, способ получения, количество и цены.' :
            android ? 'Состав не подтверждён. Если товаров нет, нажмите «Собрать» в магазине.' :
            'Скопируйте список и добавьте товары на сайте магазина.'}</p>}
          {linkError?.store === code && <p className="checkout-warning" role="alert">{linkError.message}</p>}
          {canRequestLink && <button className="bt lime" onClick={() => void makeLink(code)} disabled={!!preparing}>
            {preparing === code ? 'Запрашиваем ссылку…' : 'Создать ссылку на товары'}
          </button>}
          {android ? needsLogin ?
            <button className={canRequestLink ? 'bt' : 'bt lime'} onClick={() => {
              rememberSelection(sent);
              if (!KorzinaBridge.loginForCheckout(code)) setMessage('Вход не открылся. Попробуйте ещё раз.');
            }}>Войти в магазин</button> : edited || hasExtra ?
            <button className="bt lime" disabled={waiting || !stamp} onClick={review}>Проверить в магазине</button> :
            <button className="bt lime" disabled={waiting || distributeFirst || !stamp} onClick={open}>{link || ready ? 'Открыть корзину' : 'Открыть магазин'}</button>
          : <a className="bt lime" href={link || STORE_HOME_URLS[code]} target="_blank" rel="noreferrer">{link ? 'Открыть корзину' : 'Открыть сайт'}</a>}
          <button className="bt" onClick={() => void copy(code)}>Скопировать список</button>
        </section>;
      })}
      <button className="bt" onClick={() => void refreshCheckout()} disabled={refreshing}>{refreshing ? 'Обновляем…' : 'Обновить данные'}</button>
    </div>}
  </dialog>;
}
