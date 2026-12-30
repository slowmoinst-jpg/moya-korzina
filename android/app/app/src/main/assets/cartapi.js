// cartapi.js — корзина сетей (Перекрёсток, Пятёрочка, Дикси, Магнит, METRO, Самокат) собственными запросами сети.
// Встроен в APK «Моей корзины» 1.24 (09.11.2026), Магнит — с 1.26, METRO — с 1.27, Самокат — с 1.29
// (адаптер из 1.28 брал витрину по точке из кода и считал копейки сети рублями).
// Вызывается из MainActivity.java в скрытом WebView-окне фоновой сборки.

var KZ_CARTAPI = (function () {
  'use strict';

  /**
   * Чистая функция расчёта изменений корзины (без сети и побочных эффектов).
   *
   * @param {Object} live  {sku: упаковок} — что лежит в корзине сети сейчас
   * @param {Array}  lines [{sku, target}] — позиции наряда и целевое число упаковок
   * @param {Object} mine  {sku: упаковок} — память телефона (ledger), что он клал сам
   * @param {Object} want  {sku: упаковок} — сколько артикула хочет корзина человека
   * @param {boolean} drop снимать ли своё лишнее
   * @returns {{set: Array, kept: Array, drops: Array}}
   */
  function ops(live, lines, mine, want, drop) {
    live = live || {};
    lines = lines || [];
    mine = mine || {};
    want = want || {};
    drop = !!drop;

    var set = [];
    var kept = [];
    var drops = [];

    // Позиции наряда: повтор одного sku обрабатывается один раз, target берётся наибольший.
    var distinctTargets = {};
    var skuOrder = [];
    for (var i = 0; i < lines.length; i++) {
      var item = lines[i];
      if (!item || item.sku == null) continue;
      var skuStr = String(item.sku);
      var tgt = item.target != null ? (parseInt(item.target, 10) || 0) : 1;
      if (distinctTargets[skuStr] == null) {
        distinctTargets[skuStr] = tgt;
        skuOrder.push(skuStr);
      } else if (tgt > distinctTargets[skuStr]) {
        distinctTargets[skuStr] = tgt;
      }
    }

    for (var j = 0; j < skuOrder.length; j++) {
      var s = skuOrder[j];
      var target = distinctTargets[s];
      var have = parseInt(live[s], 10) || 0;
      if (have >= target) {
        // Лишнее сверх нашего мог положить сам человек — не уменьшаем
        kept.push(s);
      } else {
        set.push({ sku: s, from: have, to: target });
      }
    }

    // Снятие своего лишнего: человек положил 2, телефон 1, корзина хочет 0 — в сети останется 2.
    if (drop) {
      for (var mSku in mine) {
        if (!Object.prototype.hasOwnProperty.call(mine, mSku)) continue;
        var mVal = parseInt(mine[mSku], 10) || 0;
        if (mVal <= 0) continue;
        var w = parseInt(want[mSku], 10) || 0;
        var lHave = parseInt(live[mSku], 10) || 0;
        if (lHave > w) {
          var to = Math.max(w, lHave - mVal);
          if (to < lHave) {
            drops.push({ sku: mSku, from: lHave, to: to });
          }
        }
      }
    }

    return { set: set, kept: kept, drops: drops };
  }

  // An external reduction could have removed our items first. An increase is
  // always the buyer's until this run confirms an addition of its own.
  function ownAt(input, live) {
    live = live || {};
    if (!input._cartBefore) input._cartBefore = Object.assign({}, live);
    var mine = input.mine || {}, seen = input.seen || {}, result = {};
    Object.keys(mine).forEach(function (sku) {
      var previous = Number(seen[sku]);
      if (!Object.prototype.hasOwnProperty.call(seen, sku) || !Number.isFinite(previous) || previous < 0) return;
      var now = Math.max(0, Number(live[sku]) || 0);
      result[sku] = Math.min(now, Math.max(0, (Number(mine[sku]) || 0) - Math.max(0, previous - now)));
    });
    return result;
  }

  /** Ожидание паузы между запросами в миллисекундах. */
  function waitMs(ms) {
    return new Promise(function (resolve) {
      setTimeout(resolve, ms);
    });
  }

  /**
   * Корзину поправили снова, пока шла эта сборка: приложение называет её ключ в window.__kzNewer
   * (MainActivity.fastChange, 1.46). Итог такой корзины уже никому не нужен.
   */
  function newer(input) {
    return typeof window !== 'undefined' && !!input.key && window.__kzNewer === input.key;
  }

  /** Сколько запросов ушло и сколько ждали темпа за эту сборку: в итог и в журнал телефона. */
  var stats = { requests: 0, paced: 0 };

  /**
   * Ведро токенов на окно: темп не чаще connectors.rate_limit_rps.
   * Живёт в window.__kzPace между сборками, пока окно отдыхает на robots.txt.
   * Часы монотонные: на эмуляторе время отскакивало на 12 дней назад (09.11.2026),
   * и по Date.now() ведро уходило в минус на миллионы токенов.
   */
  function pace(pauseMs, burst) {
    if (typeof window === 'undefined') return Promise.resolve();
    var now = typeof performance !== 'undefined' ? performance.now() : Date.now();
    var p = window.__kzPace;
    // Очередь дальше минуты вперёд не бывает: это ведро чужих часов, начинаем заново.
    if (!p || p.at - now > 60000) {
      p = window.__kzPace = { t: burst, at: now };
    }
    p.t = Math.min(burst, p.t + (now - p.at) / pauseMs);
    p.at = now;
    var delay = 0;
    if (p.t < 1) {
      delay = (1 - p.t) * pauseMs;
      p.t = 0;
      p.at = now + delay;
    } else {
      p.t -= 1;
    }
    if (delay > 0) {
      stats.paced += delay;
      return waitMs(delay);
    }
    return Promise.resolve();
  }

  /**
   * Запрос через XMLHttpRequest (сайты сетей оборачивают window.fetch).
   * Таймаут 15 с; при ошибке или обрыве статус 0.
   */
  var requestDeadline = 0;

  function retryAfterTime(header) {
    if (!header) return 0;
    var at = /^\d+$/.test(header) ? Date.now() + Number(header) * 1000 : Date.parse(header);
    return Number.isSafeInteger(at) && at > Date.now() ? at : 0;
  }

  function httpReq(method, url, headers, body, withCredentials, boundedWrite) {
    var left = requestDeadline ? requestDeadline - Date.now() : 15000;
    if (left <= 0) return Promise.resolve({ status: 0, ms: 0, json: null, text: '', deadline: true, failure: 'истекло время сборки до отправки запроса' });
    stats.requests++;
    return new Promise(function (resolve) {
      var t0 = Date.now();
      var xhr = new XMLHttpRequest();
      // An in-flight write can have reached the retailer. Let its normal response
      // reconcile the ledger, while preventing new requests after the deadline.
      var clampedByDeadline = (method === 'GET' || boundedWrite) && requestDeadline > 0 && left < 15000;
      xhr.timeout = method === 'GET' || boundedWrite ? Math.min(15000, left) : 15000;
      if (withCredentials) {
        xhr.withCredentials = true;
      }
      xhr.open(method, url, true);
      if (headers) {
        for (var k in headers) {
          if (Object.prototype.hasOwnProperty.call(headers, k)) {
            xhr.setRequestHeader(k, headers[k]);
          }
        }
      }
      function done(status, text, failure, deadlineHit) {
        var ms = Date.now() - t0;
        var json = null;
        try {
          if (text) json = JSON.parse(text);
        } catch (e) {}
        var retryAt = 0;
        if ((status === 403 || status === 429 || status === 503) && xhr.getResponseHeader) {
          retryAt = retryAfterTime(xhr.getResponseHeader('Retry-After'));
        }
        resolve({ status: status, ms: ms, json: json, text: text || '', failure: failure,
          url: xhr.responseURL || '',
          deadline: !!deadlineHit,
          retryAt: retryAt });
      }
      xhr.onload = function () {
        done(xhr.status, xhr.responseText);
      };
      xhr.onerror = function () {
        done(0, '', 'ошибка связи');
      };
      xhr.ontimeout = function () {
        done(0, '', 'истекло время ожидания ответа', clampedByDeadline);
      };
      xhr.onabort = function () {
        done(0, '', 'запрос отменён');
      };
      try {
        xhr.send(body != null ? body : null);
      } catch (e) {
        done(0, '', 'не удалось отправить запрос');
      }
    });
  }

  /** Форматирование строки журнала запроса без хоста и параметров авторизации. */
  function formatCall(method, url, res, orderId) {
    var p = '';
    // Дикси пишет «/ajax/ajax.php add»: действие через пробел, адресом его не разбираем (иначе %20).
    if (/\s/.test(url)) return method + ' ' + url + ' ' + res.status + ' ' + res.ms + 'ms';
    try {
      p = new URL(url, (typeof location !== 'undefined' ? location.href : 'http://localhost')).pathname;
    } catch (e) {
      p = String(url || '').split('?')[0];
    }
    if (orderId) {
      p = p.split(orderId).join('{order}');
    }
    return method + ' ' + p + ' ' + res.status + ' ' + res.ms + 'ms';
  }

  /** Причина отказа сети: detail.message (Пятёрочка), error.message или error.code (Перекрёсток), message (Магнит). */
  function errText(res) {
    var j = res.json || {};
    var e = j.error || {};
    if (e.code === 'OUT_OF_STOCK') return 'нет в наличии';
    return (j.detail && j.detail.message) || e.message || e.code
      || (typeof j.message === 'string' && j.message) || res.text.slice(0, 80);
  }

  /**
   * Разбор ответа корзины Перекрёстка (/api/customer/1.4.1.0/basket).
   */
  function perekParse(json) {
    if (!json || !json.content) return null;
    var c = json.content;
    var itemsList = Array.isArray(c.items) ? c.items : [];
    var cart = {};
    var items = {};

    for (var i = 0; i < itemsList.length; i++) {
      var it = itemsList[i];
      if (!it || !it.product || !it.product.masterData) continue;
      var md = it.product.masterData;
      var sku = String(md.plu);
      var quantum = parseInt(md.quantum, 10) || 1000;
      var q = Math.round((parseFloat(it.amount) || 0) / quantum);
      var price = q ? ((parseFloat(it.cost) || 0) / q / 100) : 0;
      var gone = it.state !== 'ok';
      cart[sku] = q;
      items[sku] = {
        sku: sku,
        q: q,
        price: price,
        gone: gone,
        quantum: quantum
      };
    }

    var inv = c.invoice || {};
    var count = parseInt(inv.itemNumber, 10) || 0;
    var total = null;
    if (count > 0) {
      total = {
        amount: (parseFloat(inv.paymentAmount) || 0) / 100,
        goods: (parseFloat(inv.cost) || 0) / 100,
        base: (parseFloat(inv.grossCost) || 0) / 100,
        discount: (parseFloat(inv.discountValue) || 0) / 100,
        delivery: (parseFloat(inv.deliveryCost) || 0) / 100,
        count: count,
        path: '/api/customer/1.4.1.0/basket'
      };
    }
    var meta = {};
    // Сумма уже входит в paymentAmount; разбивку берём только из одной подписанной строки.
    if (total && Array.isArray(inv.details)) {
      var packing = inv.details.filter(function (line) {
        return line && typeof line.title === 'string'
          && line.title.trim().toLowerCase() === 'сборка и упаковка';
      });
      var packingKopecks = packing.length === 1 ? packing[0].value : null;
      if (typeof packingKopecks === 'number' && Number.isFinite(packingKopecks) && packingKopecks > 0) {
        meta.service = packingKopecks / 100;
      }
    }
    var minRaw = c.minimalOrderAmount != null ? c.minimalOrderAmount : inv.minimalOrderAmount;
    if (typeof minRaw === 'number' && minRaw > 0) meta.min_order = minRaw / 100;
    var freeRaw = inv.freeDeliveryThreshold != null ? inv.freeDeliveryThreshold : c.freeDeliveryAmount;
    if (typeof freeRaw === 'number' && freeRaw > 0) meta.free_delivery_from = freeRaw / 100;

    return { cart: cart, items: items, total: total, meta: meta };
  }

  /**
   * Разбор ответа корзины Пятёрочки (/api/orders/v10/orders/<oid>/).
   */
  function pyatParse(json) {
    if (!json || !json.basket || !Array.isArray(json.basket.items)) return null;
    var b = json.basket;
    var itemsList = b.items;
    var cart = {};
    var items = {};

    for (var i = 0; i < itemsList.length; i++) {
      var it = itemsList[i];
      if (!it || it.product_plu == null) continue;
      var sku = String(it.product_plu);
      var weighted = it.uom !== 'шт';
      var q = weighted ? 1 : Math.round(parseFloat(it.quantity) || 0);
      var price = q ? ((parseFloat(it.total) || 0) / q) : 0;
      var gone = it.unavailability != null;
      cart[sku] = q;
      items[sku] = {
        sku: sku,
        q: q,
        price: price,
        gone: gone,
        weighted: weighted
      };
    }

    var count = parseInt(b.items_count, 10) || 0;
    var total = null;
    function pyatAmount(value) {
      if (typeof value === 'number') return Number.isFinite(value) && value >= 0 ? value : null;
      if (typeof value !== 'string') return null;
      var text = value.trim();
      if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/.test(text)) return null;
      var amount = Number(text);
      return Number.isFinite(amount) && amount >= 0 ? amount : null;
    }
    var finalSum = pyatAmount(b.final_sum), base = pyatAmount(b.total_sum);
    if (count > 0 && finalSum !== null && base !== null) {
      var discount = parseFloat(b.total_discount) || 0;
      var goods = Math.round((base - discount) * 100) / 100;
      total = {
        amount: finalSum,
        goods: goods,
        base: base,
        discount: discount,
        count: count,
        path: '/api/orders/v10/orders'
      };
      var delivery = pyatAmount(b.delivery_cost);
      if (delivery !== null) total.delivery = delivery;
    }

    var meta = {};
    // В full_summary магазин уже включил сбор в final_sum. Выделяем его для
    // расшифровки только по подписанной строке и сверяем суммы в копейках.
    var subtotal = b.full_summary && b.full_summary.subtotal;
    if (total && total.delivery != null && Array.isArray(subtotal)) {
      var fees = subtotal.filter(function (line) {
        return line && typeof line.type_ === 'string' && /^сервисный\s+сбор$/i.test(line.type_.trim());
      });
      var amounts = fees.length === 1 && fees[0].amount;
      if (amounts) {
        var fee = pyatAmount(amounts.cart);
        if (fee !== null && fee === pyatAmount(amounts.checkout) && total.goods >= 0
            && Math.round(total.goods * 100) + Math.round(fee * 100) + Math.round(total.delivery * 100)
              === Math.round(total.amount * 100)) meta.service = fee;
      }
    }
    var minPyat = parseFloat(b.min_order_sum != null ? b.min_order_sum
      : (b.minimal_sum != null ? b.minimal_sum : b.minimal_items_price));
    if (isFinite(minPyat) && minPyat > 0) meta.min_order = minPyat;
    var freePyat = parseFloat(b.free_delivery_threshold != null ? b.free_delivery_threshold : b.free_delivery_sum);
    if (!(isFinite(freePyat) && freePyat > 0) && Array.isArray(json.delivery_by_basket_amount)) {
      for (var ti = 0; ti < json.delivery_by_basket_amount.length; ti++) {
        var tier = json.delivery_by_basket_amount[ti];
        if (tier && Number(tier.delivery_price) === 0 && Number(tier.min_basket_amount) > 0) {
          freePyat = Number(tier.min_basket_amount);
          break;
        }
      }
    }
    if (!(isFinite(freePyat) && freePyat > 0) && json.delivery_cost_ranges
        && Number(json.delivery_cost_ranges.min_delivery_cost) === 0
        && Number(json.delivery_cost_ranges.min_basket_amount) > 0) {
      freePyat = Number(json.delivery_cost_ranges.min_basket_amount);
    }
    if (isFinite(freePyat) && freePyat > 0) meta.free_delivery_from = freePyat;

    return { cart: cart, items: items, total: total, meta: meta };
  }

  /**
   * Разбор ответа корзины Дикси (/ajax/ajax.php action:calculateDiscounts).
   */
  function dixyParse(json) {
    if (!json || !json.template_data) return null;
    var td = json.template_data;
    if (!Array.isArray(td.items)) return null;
    var itemsList = td.items;
    var cart = {};
    var items = {};
    var goodsSum = 0;
    var goodsKnown = true, ids = {};
    // Невалидное или отсутствующее значение не равно нулю. Пробелы могут быть разделителями тысяч.
    var num = function (v) {
      if (v == null || (typeof v !== 'number' && typeof v !== 'string')) return null;
      var s = String(v).replace(/\s/g, '').replace(',', '.');
      if (!/^[+-]?\d+(?:\.\d+)?$/.test(s)) return null;
      var n = Number(s);
      return Number.isFinite(n) ? n : null;
    };
    var count = num(td.count);
    if (count === null || count < 0 || !Number.isInteger(count)) return null;

    for (var i = 0; i < itemsList.length; i++) {
      var it = itemsList[i];
      if (!it || it.xml_id == null || !/^[1-9]\d*$/.test(String(it.id || ''))
          || (it.canBuy !== true && it.canBuy !== false)) return null;
      var sku = String(it.xml_id).trim(), id = String(it.id);
      var ratio = num(it.ratio), itQty = num(it.quantity);
      if (!sku || Object.prototype.hasOwnProperty.call(items, sku) || ids[id]
          || ratio === null || ratio <= 0 || itQty === null || itQty < 0) return null;
      var packs = itQty / ratio, q = Math.round(packs);
      if (!Number.isSafeInteger(q) || Math.abs(packs - q) > 1e-6) return null;
      ids[id] = true;
      var itPrice = num(it.priceSimple);
      var price = itPrice !== null && itPrice >= 0 ? itPrice * ratio : 0;
      var gone = it.canBuy === false;
      if (itPrice === null || itPrice < 0) goodsKnown = false;
      else goodsSum += itPrice * itQty;
      cart[sku] = q;
      items[sku] = {
        sku: sku,
        id: it.id,
        q: q,
        price: price,
        gone: gone,
        ratio: ratio
      };
    }

    var hasGoods = Object.keys(cart).some(function (sku) { return cart[sku] > 0; });
    if ((count > 0) !== hasGoods) return null;
    var total = null;
    var meta = {};
    var goods = Math.round(goodsSum * 100) / 100;
    var toPay = num(td.toPay);
    if (count > 0 && toPay !== null && toPay >= 0) {
      var base = num(td.baseBskSumm);
      var delivRaw = td.deliveryPrice != null ? td.deliveryPrice
        : (td.deliveryCost != null ? td.deliveryCost : td.delivery);
      var delivery = num(delivRaw);
      total = {
        amount: toPay,
        count: count,
        path: '/ajax/ajax.php calculateDiscounts'
      };
      if (goodsKnown) total.goods = goods;
      if (base !== null && base >= 0) {
        total.base = base;
        if (goodsKnown) total.discount = Math.round((base - goods) * 100) / 100;
      }
      if (delivery !== null && delivery >= 0) total.delivery = delivery;
    }
    var minDixy = num(td.canBuyFrom);
    if (!(minDixy > 0)) minDixy = td.minOrderSum != null ? num(td.minOrderSum) : num(td.minSum);
    if (minDixy > 0) meta.min_order = minDixy;
    function centsEqual(a, b) { return Math.round(a * 100) === Math.round(b * 100); }
    var subtotal = num(td.bskSumm);
    var service = td.packages && typeof td.packages === 'object' ? num(td.packages.price) : null;
    if (subtotal !== null && subtotal >= 0) {
      if (goodsKnown && service !== null && service >= 0
          && centsEqual(subtotal, goods + service)) meta.service = service;
      if (total && total.delivery != null && centsEqual(subtotal, total.amount - total.delivery)) {
        meta.cart_subtotal = subtotal;
      }
    }
    var shortfall = num(td.toCanBuy);
    if (minDixy > 0 && shortfall > 0 && shortfall <= minDixy
        && (!goodsKnown || centsEqual(shortfall, minDixy - goods))) meta.shortfall = shortfall;
    var freeDixy = td.freeDeliverySum != null ? num(td.freeDeliverySum) : 0;
    if (freeDixy > 0) meta.free_delivery_from = freeDixy;

    return { cart: cart, items: items, total: total, meta: meta };
  }

  /** Чтение куки по имени в браузере. */
  function getCookie(name) {
    if (typeof document === 'undefined' || !document.cookie) return null;
    var parts = document.cookie.split(';');
    for (var i = 0; i < parts.length; i++) {
      var p = parts[i].trim();
      if (p.indexOf(name + '=') === 0) {
        return p.slice(name.length + 1);
      }
    }
    return null;
  }

  /**
   * Запуск сбора корзины запросами сети.
   *
   * @param {Object} input
   * {key, chain, lines: [{sku, target, url}], mine: {...}, want: {...}, drop: bool, pause_ms, burst}
   * @returns {Promise<Object>}
   */
  async function run(input) {
    delete input._cartBefore;
    var tStart = Date.now();
    var chain = input && input.chain;
    var pauseMs = Math.max(300, parseInt(input.pause_ms, 10) || 1000);
    var burst = Math.max(1, parseInt(input.burst, 10) || 3);
    var linesIn = Array.isArray(input.lines) ? input.lines : [];

    function makeFail(stage, status, why, lastCart) {
      var out = {
        ok: false,
        stage: stage,
        status: status || 0,
        why: why || '',
        ms: Date.now() - tStart
      };
      if (lastCart) out.cart = lastCart;
      return out;
    }

    var runners = { perekrestok: runPerekrestok, pyaterochka: runPyaterochka, dixy: runDixy, magnit: runMagnit, metro: runMetro, samokat: runSamokat };
    if (!Object.prototype.hasOwnProperty.call(runners, chain)) {
      return makeFail('chain', 0, 'неизвестная сеть ' + chain);
    }
    if (chain === 'pyaterochka' && pyatLocalPlace(input.place) === 'far') {
      return makeFail('address', 0, 'В Пятёрочке выбран другой адрес доставки. Выберите свой адрес в магазине.');
    }

    // Чтение корзины заранее (peek, 1.41) сборка ждёт: корзину она возьмёт из памяти, которую оно
    // оставит, а два чтения разом сети ни к чему.
    var w = typeof window !== 'undefined' ? window : {};
    var budget = Math.max(0, Math.min(45000, Number(input.budget_ms) || 0));
    if (!input.peek && w.__kzPeek) {
      if (budget) {
        let timer;
        try {
          await Promise.race([w.__kzPeek, new Promise(function (resolve) {
            timer = setTimeout(resolve, budget);
          })]);
        } finally {
          clearTimeout(timer);
        }
      } else {
        await w.__kzPeek;
      }
    }

    requestDeadline = budget ? tStart + budget : 0;
    if (requestDeadline && Date.now() >= requestDeadline) {
      return makeFail('deadline', 0, 'Сеть не успела подтвердить корзину');
    }

    stats = { requests: 0, paced: 0 };
    var job = (async function () {
      try {
        return await runners[chain](input, linesIn, pauseMs, burst, tStart, makeFail);
      } catch (err) {
        if (err instanceof CartRunFailure) return err.result;
        return makeFail('js', 0, 'cartapi.js: ' + (err && err.message ? err.message : String(err)));
      }
    })();
    if (input.peek) w.__kzPeek = job;
    var res = await job;
    if (input.peek && w.__kzPeek === job) w.__kzPeek = null;
    // Чтение заранее не вышло (сеть отказала, нет входа, нет адреса): приложение не повторяет его,
    // пока метка свежа, — сеть, которая не пускает, лишними запросами не дёргаем.
    if (input.peek && !res.ok) w.__kzPeekFailAt = Date.now();
    res.requests = stats.requests;
    if (input._cartBefore) res.before = input._cartBefore;
    res.paced_ms = Math.round(stats.paced);
    return res;
  }

  // --- 1.5 Адаптер Перекрёстка ---
  async function runPerekrestok(input, linesIn, pauseMs, burst, tStart, makeFail) {
    var rawCookie = getCookie('session');
    if (!rawCookie) {
      return makeFail('auth', 0, 'Перекрёсток: нет входа на сайте сети');
    }
    var sess;
    try {
      sess = JSON.parse(decodeURIComponent(rawCookie));
    } catch (e) {
      return makeFail('auth', 0, 'Перекрёсток: нет входа на сайте сети');
    }
    var token = sess && sess.accessToken;
    var dev = (sess && sess.device && sess.device.uuid) || '';
    if (!token) {
      return makeFail('auth', 0, 'Перекрёсток: нет входа на сайте сети');
    }

    function headers(hasBody) {
      var h = {
        'Accept': 'application/json, text/plain, */*',
        'Auth': 'Bearer ' + token,
        'X-Device-Id': dev
      };
      if (hasBody) h['Content-Type'] = 'application/json';
      return h;
    }

    await pace(pauseMs, burst);
    var initRes = await httpReq('GET', '/api/customer/1.4.1.0/basket', headers(false));
    if (initRes.status === 401) {
      return makeFail('auth', 401, 'Перекрёсток: 401');
    }
    if (initRes.status === 0) {
      return makeFail('net', 0, 'Перекрёсток: обрыв сети');
    }
    if (initRes.status >= 400 || !initRes.json) {
      return makeFail('read', initRes.status, 'Перекрёсток: корзина не читается');
    }

    var parsed = perekParse(initRes.json);
    if (!parsed) {
      return makeFail('read', initRes.status, 'Перекрёсток: ответ корзины не распознан');
    }

    var lastCart = parsed.cart;
    var lastTotal = parsed.total;
    var quanta = {};
    for (var k in parsed.items) {
      quanta[k] = parsed.items[k].quantum;
    }

    // Ошибка после отправки записи не доказывает, что магазин её не применил.
    function perekWriteFailure(res) {
      if (res.status === 403 || res.status === 429)
        return makeFail('wall', res.status, 'Перекрёсток: защита (' + res.status + ')', lastCart);
      if (res.status >= 500)
        return makeFail('write', res.status, 'Перекрёсток: запись не подтверждена', lastCart);
      return null;
    }

    var linesRes = {};
    var opsLines = [];
    for (var i = 0; i < linesIn.length; i++) {
      var l = linesIn[i];
      var s = String(l.sku || '');
      if (!/^\d+$/.test(s)) {
        linesRes[s] = { retry: true };
      } else {
        opsLines.push(l);
      }
    }

    var plan = ops(lastCart, opsLines, ownAt(input, lastCart), input.want, input.drop);

    // Kept позиции
    for (var ki = 0; ki < plan.kept.length; ki++) {
      var keptSku = plan.kept[ki];
      var pIt = parsed.items && parsed.items[keptSku];
      var isGone = pIt ? pIt.gone : false;
      linesRes[keptSku] = {
        ok: !isGone,
        how: 'kept',
        put: 0,
        q: lastCart[keptSku] || 0,
        price: pIt ? pIt.price : 0,
        gone: isGone,
        retry: false,
        why: isGone ? 'нет в наличии у сети' : '',
        calls: []
      };
    }

    // Выполнение set
    for (var si = 0; si < plan.set.length; si++) {
      var op = plan.set[si];
      var sku = op.sku;
      var from = op.from;
      var to = op.to;
      var calls = [];
      var qtm = quanta[sku] || 1000;

      if (to === 0) {
        await pace(pauseMs, burst);
        var dUrl = '/api/customer/1.4.1.0/basket/item/plu' + sku;
        var dRes = await httpReq('DELETE', dUrl, headers(false));
        calls.push(formatCall('DELETE', dUrl, dRes));
        if (dRes.status === 401) return makeFail('auth', 401, 'Перекрёсток: 401', lastCart);
        if (dRes.status === 0) return makeFail('net', 0, 'Перекрёсток: обрыв сети', lastCart);
        var uncertain = perekWriteFailure(dRes);
        if (uncertain) return uncertain;
        if (dRes.status >= 400) {
          var w = errText(dRes);
          linesRes[sku] = { ok: false, how: 'request', put: 0, q: from, price: 0, gone: false, retry: false, why: 'сеть ответила ' + dRes.status + ': ' + w, calls: calls };
          continue;
        }
        if (dRes.json) {
          parsed = perekParse(dRes.json) || parsed;
          lastCart = parsed.cart;
          lastTotal = parsed.total;
        }
        linesRes[sku] = { ok: true, how: 'request', put: 0, q: 0, price: 0, gone: false, retry: false, why: '', calls: calls };
      } else if (from === 0) {
        await pace(pauseMs, burst);
        var pUrl = '/api/customer/1.4.1.0/basket/plu' + sku + '/plus';
        var pRes = await httpReq('PUT', pUrl, headers(false));
        calls.push(formatCall('PUT', pUrl, pRes));
        if (pRes.status === 401) return makeFail('auth', 401, 'Перекрёсток: 401', lastCart);
        if (pRes.status === 0) return makeFail('net', 0, 'Перекрёсток: обрыв сети', lastCart);
        var uncertain = perekWriteFailure(pRes);
        if (uncertain) return uncertain;
        if (pRes.status >= 400) {
          var wp = errText(pRes);
          var outP = wp === 'нет в наличии';
          linesRes[sku] = { ok: false, how: 'request', put: 0, q: 0, price: 0, gone: outP, retry: false, why: outP ? 'нет в наличии у сети' : 'сеть ответила ' + pRes.status + ': ' + wp, calls: calls };
          continue;
        }
        if (pRes.json) {
          parsed = perekParse(pRes.json) || parsed;
          lastCart = parsed.cart;
          lastTotal = parsed.total;
          if (parsed.items && parsed.items[sku]) qtm = parsed.items[sku].quantum || qtm;
        }
        if (to > 1) {
          await pace(pauseMs, burst);
          var aUrl = '/api/customer/1.4.1.0/basket/plu' + sku + '/amount';
          var aRes = await httpReq('PUT', aUrl, headers(true), JSON.stringify({ amount: to * qtm }));
          calls.push(formatCall('PUT', aUrl, aRes));
          if (aRes.status === 401) return makeFail('auth', 401, 'Перекрёсток: 401', lastCart);
          if (aRes.status === 0) return makeFail('net', 0, 'Перекрёсток: обрыв сети', lastCart);
          var uncertain = perekWriteFailure(aRes);
          if (uncertain) return uncertain;
          if (aRes.status >= 400) {
            var wa = errText(aRes);
            linesRes[sku] = { ok: false, how: 'request', put: 1, q: 1, price: 0, gone: false, retry: false, why: 'сеть ответила ' + aRes.status + ': ' + wa, calls: calls };
            continue;
          }
          if (aRes.json) {
            parsed = perekParse(aRes.json) || parsed;
            lastCart = parsed.cart;
            lastTotal = parsed.total;
          }
        }
        var curPIt = parsed.items && parsed.items[sku];
        var curQ = lastCart[sku] || 0;
        var itGone = curPIt ? curPIt.gone : false;
        linesRes[sku] = {
          ok: !itGone,
          how: 'request',
          put: Math.max(0, curQ - from),
          q: curQ,
          price: curPIt ? curPIt.price : 0,
          gone: itGone,
          retry: false,
          why: itGone ? 'нет в наличии у сети' : '',
          calls: calls
        };
      } else {
        await pace(pauseMs, burst);
        var uUrl = '/api/customer/1.4.1.0/basket/plu' + sku + '/amount';
        var uRes = await httpReq('PUT', uUrl, headers(true), JSON.stringify({ amount: to * qtm }));
        calls.push(formatCall('PUT', uUrl, uRes));
        if (uRes.status === 401) return makeFail('auth', 401, 'Перекрёсток: 401', lastCart);
        if (uRes.status === 0) return makeFail('net', 0, 'Перекрёсток: обрыв сети', lastCart);
        var uncertain = perekWriteFailure(uRes);
        if (uncertain) return uncertain;
        if (uRes.status >= 400) {
          var wu = errText(uRes);
          linesRes[sku] = { ok: false, how: 'request', put: 0, q: from, price: 0, gone: false, retry: false, why: 'сеть ответила ' + uRes.status + ': ' + wu, calls: calls };
          continue;
        }
        if (uRes.json) {
          parsed = perekParse(uRes.json) || parsed;
          lastCart = parsed.cart;
          lastTotal = parsed.total;
        }
        var curP = parsed.items && parsed.items[sku];
        var curQ2 = lastCart[sku] || 0;
        var gone2 = curP ? curP.gone : false;
        linesRes[sku] = {
          ok: !gone2,
          how: 'request',
          put: Math.max(0, curQ2 - from),
          q: curQ2,
          price: curP ? curP.price : 0,
          gone: gone2,
          retry: false,
          why: gone2 ? 'нет в наличии у сети' : '',
          calls: calls
        };
      }
    }

    // Выполнение drops
    var dropped = 0;
    for (var di = 0; di < plan.drops.length; di++) {
      var dOp = plan.drops[di];
      var dSku = dOp.sku;
      var dFrom = dOp.from;
      var dTo = dOp.to;
      var dQtm = quanta[dSku] || 1000;
      await pace(pauseMs, burst);

      if (dTo === 0) {
        var dropDelUrl = '/api/customer/1.4.1.0/basket/item/plu' + dSku;
        var rDel = await httpReq('DELETE', dropDelUrl, headers(false));
        if (rDel.status === 401) return makeFail('auth', 401, 'Перекрёсток: 401', lastCart);
        if (rDel.status === 0) return makeFail('net', 0, 'Перекрёсток: обрыв сети', lastCart);
        var uncertain = perekWriteFailure(rDel);
        if (uncertain) return uncertain;
        if (rDel.status < 400) {
          dropped += (dFrom - dTo);
          if (rDel.json) {
            parsed = perekParse(rDel.json) || parsed;
            lastCart = parsed.cart;
            lastTotal = parsed.total;
          }
        }
      } else {
        var dropAmtUrl = '/api/customer/1.4.1.0/basket/plu' + dSku + '/amount';
        var rAmt = await httpReq('PUT', dropAmtUrl, headers(true), JSON.stringify({ amount: dTo * dQtm }));
        if (rAmt.status === 401) return makeFail('auth', 401, 'Перекрёсток: 401', lastCart);
        if (rAmt.status === 0) return makeFail('net', 0, 'Перекрёсток: обрыв сети', lastCart);
        var uncertain = perekWriteFailure(rAmt);
        if (uncertain) return uncertain;
        if (rAmt.status < 400) {
          dropped += (dFrom - dTo);
          if (rAmt.json) {
            parsed = perekParse(rAmt.json) || parsed;
            lastCart = parsed.cart;
            lastTotal = parsed.total;
          }
        }
      }
    }

    return {
      ok: true,
      ms: Date.now() - tStart,
      lines: linesRes,
      cart: lastCart,
      dropped: dropped,
      total: lastTotal,
      meta: (parsed && parsed.meta) || {}
    };
  }

  // --- 1.6 Адаптер Пятёрочки ---
  var PYAT_ORDER = 'kz.5ka.order';
  var PYAT_ORDER_MS = 3600 * 1000;
  // Корзина, какой мы её видели в последнем ответе сети: правка по касанию идёт по ней одной записью (1.41).
  // Приложение обновляет эту память раз в 40 с, пока человек на экране корзины (peek в MainActivity).
  var PYAT_CART = 'kz.5ka.cart';
  var PYAT_CART_MS = 60 * 1000;
  // Адрес корзины сети дальше этого от адреса человека в приложении — другое место.
  var PYAT_NEAR_M = 5000;

  function pyatPoint(a) {
    if (!a) return null;
    if (Array.isArray(a) && a.length >= 2) {
      var aLat = Number(a[0]);
      var aLon = Number(a[1]);
      return aLat && aLon && Math.abs(aLat) <= 90 && Math.abs(aLon) <= 180 ? { lat: aLat, lon: aLon } : null;
    }
    if (typeof a !== 'object') return null;
    if (Array.isArray(a.coordinates)) {
      var cp = pyatPoint(a.coordinates);
      if (cp) return cp;
    }
    var lat = Number(a.lat != null ? a.lat : a.latitude);
    var lon = Number(a.lon != null ? a.lon : a.longitude);
    return lat && lon && Math.abs(lat) <= 90 && Math.abs(lon) <= 180 ? { lat: lat, lon: lon } : null;
  }

  function pyatAddress(order) {
    if (!order || typeof order !== 'object') return null;
    return pyatPoint(order.address)
      || pyatPoint(order.selectedAddress)
      || pyatPoint(order.filterData)
      || pyatPoint(order);
  }

  function pyatCleanStr(v) {
    return typeof v === 'string' ? v.replace(/^"|"$/g, '').trim() : '';
  }

  function pyatDeliveryPanel() {
    try {
      var raw = typeof localStorage !== 'undefined' ? localStorage['DeliveryPanelStore'] : null;
      return raw ? (JSON.parse(raw) || null) : null;
    } catch (e) {
      return null;
    }
  }

  var PYAT_AUTH_TTL_MS = 30 * 60 * 1000;
  var PYAT_AUTH_KEY = 'kz.5ka.auth';
  var PYAT_RETRY = 'kz.5ka.retryAfter';
  var PYAT_LOGIN_REV = 'kz.5ka.loginRev';

  // localStorage общий для видимого и фонового окон. Токены между ними не передаём.
  function pyatLoginRev() {
    try { return Number(localStorage[PYAT_LOGIN_REV]) || 0; } catch (e) { return 0; }
  }

  function pyatReadCachedAuth() {
    var w = typeof window !== 'undefined' ? window : null;
    var rev = pyatLoginRev();
    if (w && w.__kz5kaAuth && w.__kz5kaAuth.token && w.__kz5kaAuth.rev === rev) return w.__kz5kaAuth;
    try {
      var raw = typeof sessionStorage !== 'undefined' ? sessionStorage[PYAT_AUTH_KEY] : null;
      var parsed = raw ? JSON.parse(raw) : null;
      if (parsed && parsed.token && parsed.rev === rev) {
        if (w) w.__kz5kaAuth = parsed;
        return parsed;
      }
    } catch (e) { }
    return null;
  }

  function pyatClearCachedAuth() {
    try { localStorage[PYAT_LOGIN_REV] = String(pyatLoginRev() + 1); } catch (e) { }
    if (typeof window !== 'undefined') delete window.__kz5kaAuth;
    try { if (typeof sessionStorage !== 'undefined') delete sessionStorage[PYAT_AUTH_KEY]; } catch (e) { }
    // Удаляем только нашу память о заказе, саму корзину магазина не меняем.
    try { delete localStorage[PYAT_ORDER]; delete localStorage[PYAT_CART]; } catch (e) { }
  }

  async function pyatSession() {
    var ac = typeof AbortController === 'function' ? new AbortController() : null;
    var timer = ac ? setTimeout(function () { try { ac.abort(); } catch (e) { } }, 6000) : null;
    try {
      var opts = { credentials: 'include', cache: 'no-store' };
      if (ac) opts.signal = ac.signal;
      var resp = await fetch('https://5ka.ru/api/authV2/session', opts);
      if (!resp.ok) {
        var retryAt = resp.status === 401 ? 0 : retryAfterTime(resp.headers && resp.headers.get('Retry-After'));
        if (retryAt) try { localStorage[PYAT_RETRY] = String(retryAt); } catch (e) { }
        return { status: resp.status, retryAt: retryAt };
      }
      var json = await resp.json();
      var user = json && json.user;
      if (!user || user.isAnonymous === true || user.userType === 'ANONYMOUS'
          || typeof user.token !== 'string' || !user.token.trim()) {
        return { status: 200, guest: true };
      }
      return { status: 200, token: user.token.trim() };
    } catch (e) {
      return { status: 0 };
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  // В режиме входа нужна свежая проверка. WebView опрашивает её результат,
  // а запрос повторяем только по кнопке или после перехода на новую страницу.
  function pyatLoginState(manual) {
    if (location.origin !== 'https://5ka.ru') return 'unconfirmed';
    try { if (Number(localStorage[PYAT_RETRY]) > Date.now()) return 'limited'; } catch (e) { }
    var last = window.__kz5kaLogin;
    if (last && (last.state === 'pending' || !manual || Date.now() < last.next)) return last.state;
    var probe = window.__kz5kaLogin = { state: 'pending', next: Date.now() + 2000 };
    pyatSession().then(function (s) {
      if (window.__kz5kaLogin !== probe) return;
      if (s.token || s.status === 401 || s.guest) {
        pyatClearCachedAuth();
        probe.state = s.token ? 'in' : 'out';
      } else if (s.status === 403 || s.status === 429 || s.retryAt) {
        probe.state = 'limited';
        probe.next = s.retryAt || Date.now() + 90000;
      } else probe.state = 'unconfirmed';
    });
    return probe.state;
  }

  async function pyatAuthToken(checkResponse, visit) {
    if (typeof fetch !== 'function' || typeof location === 'undefined' || location.origin !== 'https://5ka.ru') return '';
    var cached = pyatReadCachedAuth();
    if (cached && Date.now() - cached.at < PYAT_AUTH_TTL_MS) return cached.token;
    var s = await pyatSession();
    // При обрыве связи используем только ещё известную этому окну сессию.
    // Новый вход, явный отказ и ошибки сервиса проверяются до обращения к заказам.
    if (!s.status && cached && cached.rev === pyatLoginRev()) return cached.token;
    checkResponse(s);
    var rec = { token: s.token, at: Date.now(), rev: pyatLoginRev(), visit: visit };
    if (typeof window !== 'undefined') window.__kz5kaAuth = rec;
    try { if (typeof sessionStorage !== 'undefined') sessionStorage[PYAT_AUTH_KEY] = JSON.stringify(rec); } catch (e) { }
    return s.token;
  }

  function pyatCartStore() {
    try { return JSON.parse(localStorage['cart-store']) || {}; }
    catch (e) { return {}; }
  }

  // Доступно и при недоступном сервисе заказов. Номер старого заказа может остаться после смены адреса.
  function pyatLocalPlace(home) {
    if (!home || !home.lat || !home.lon) return 'unknown';
    var cs = pyatCartStore();
    var csState = cs.state && typeof cs.state === 'object' ? cs.state : {};
    var order = cs.order || csState.order;
    var oid = cs.orderId || csState.orderId;
    if (order) {
      if (pyatPlaced(order) || (oid && order.id && String(oid) !== String(order.id))) return 'unknown';
      var there = pyatAddress(order);
      if (there) return samokatApart(there, home) > PYAT_NEAR_M ? 'far' : 'near';
    }
    if (typeof localStorage !== 'undefined') {
      var keys = Object.keys(localStorage);
      for (var i = 0; i < keys.length; i++) {
        var k = keys[i];
        if (!/address|delivery|location|geo|store/i.test(k) || k === 'cart-store') continue;
        try {
          var raw = JSON.parse(localStorage[k]);
          var pt = pyatAddress(raw) || (raw && raw.state && pyatAddress(raw.state));
          if (pt) return samokatApart(pt, home) > PYAT_NEAR_M ? 'far' : 'near';
        } catch (e) { }
      }
    }
    return 'unknown';
  }

  /** Корзина Пятёрочки — действующий неоплаченный заказ. Оформленный или оплаченный не трогаем никогда. */
  function pyatDraft(o) {
    return !!o && !!o.is_active && !o.payed_time && o.status === 0;
  }

  /** Ответ сети прямо говорит, что заказ уже не корзина: оплачен, оформлен или закрыт. Нет полей — не знаем. */
  function pyatPlaced(o) {
    return !!o && (!!o.payed_time || (o.status != null && o.status !== 0) || o.is_active === false);
  }

  // Для удаления нужен полный снимок именно этого черновика, а не только массив,
  // который общий разбор мог частично пропустить.
  function pyatDropSnapshot(o, oid) {
    if (!pyatDraft(o) || o.id == null || String(o.id) !== String(oid) || !o.basket
        || !Array.isArray(o.basket.items)) return false;
    var count = o.basket.items_count;
    if ((typeof count !== 'number' && typeof count !== 'string') || String(count).trim() === ''
        || !Number.isSafeInteger(Number(count)) || Number(count) !== o.basket.items.length) return false;
    var seen = Object.create(null);
    for (var item of o.basket.items) {
      if (!item || item.product_plu == null || !/^\d+$/.test(String(item.product_plu))
          || seen[String(item.product_plu)] || typeof item.uom !== 'string' || !item.uom.trim()
          || (typeof item.quantity !== 'number' && typeof item.quantity !== 'string')
          || String(item.quantity).trim() === '') return false;
      var qty = Number(item.quantity);
      if (!Number.isFinite(qty) || qty < 0 || (item.uom === 'шт' && !Number.isSafeInteger(qty))) return false;
      seen[String(item.product_plu)] = true;
    }
    return true;
  }

  class CartRunFailure extends Error {
    constructor(result) {
      super(result.why);
      this.result = result;
    }
  }

  async function runPyaterochka(input, linesIn, pauseMs, burst, tStart, makeFail) {
    var retryKey = PYAT_RETRY;
    try {
      var pendingUntil = Number(localStorage[retryKey]);
      if (pendingUntil > Date.now()) {
        return Object.assign(makeFail('wall', 429, 'Пятёрочка попросила подождать перед повтором'),
          { retryAt: pendingUntil });
      }
    } catch (e) { }
    // В обычном окне магазина человек может сменить аккаунт без кнопки «Вход».
    // Первая фоновая операция после возврата тоже требует свежей проверки.
    var visit = input.storeVisit || 0;
    if (!input.carry && (input.checkLogin || (visit && (pyatReadCachedAuth() || {}).visit !== visit))) {
      pyatClearCachedAuth();
    }
    var loginRev = pyatLoginRev();
    function checkLoginRev() {
      if (loginRev !== pyatLoginRev()) {
        throw new CartRunFailure(makeFail('verify', 0, 'Вход в Пятёрочку изменился. Проверьте корзину магазина.'));
      }
    }
    var cs = pyatCartStore();
    var csState = cs.state && typeof cs.state === 'object' ? cs.state : {};
    var csOrder = cs.order || csState.order;
    var oid = cs.orderId || csState.orderId || (!pyatPlaced(csOrder) && csOrder && csOrder.id);
    // Сайт свой номер заказа теряет, а поиск действующего — до двух секунд на каждую правку
    // (замер 11.11.2026: 1,5 с). Найденный номер помним сами.
    // shortcut: час верим запомненному; сменит человек адрес в Пятёрочке — до часа пишем в прежнюю
    // корзину. Нужен точнее — искать действующий заказ каждый раз.
    var known = false;
    if (!oid) {
      try {
        var keptOrder = JSON.parse((typeof localStorage !== 'undefined' && localStorage[PYAT_ORDER]) || 'null');
        if (keptOrder && keptOrder.id && Date.now() - keptOrder.at < PYAT_ORDER_MS) {
          oid = keptOrder.id;
          known = true;
        }
      } catch (e) { }
    }
    var dev = pyatCleanStr(typeof localStorage !== 'undefined' && (localStorage.deviceId || localStorage['x-device-id'] || localStorage['X-DEVICE-ID']));
    if (!dev) {
      return makeFail('read', 0, 'Пятёрочка: сайт ещё не подготовил корзину');
    }
    var atrs = pyatCleanStr(typeof localStorage !== 'undefined' && localStorage.atrs);
    var authToken = await pyatAuthToken(function (s) { checkResponse(s, 'session'); }, visit);
    var tzHours = 0;
    try { tzHours = Math.round(-new Date().getTimezoneOffset() / 60); } catch (e) { }
    var tzStr = (tzHours >= 0 ? '+' : '') + tzHours;

    function headers(hasBody) {
      checkLoginRev();
      var h = {
        'X-PLATFORM': 'webapp',
        'X-APP-VERSION': '0.1.1.dev',
        'X-TENANT-ID': 'TC5',
        'x-capabilities': 'tenant=ts5;clientVersion=0.1.1;timezone=' + tzStr + ';OS=webapp/;teamId=x5m;',
        'X-DEVICE-ID': dev,
        'Accept': 'application/json'
      };
      if (authToken) h['X-AUTHORIZATION'] = authToken;
      if (atrs) h['X-SESSION-ID'] = atrs;
      if (hasBody) h['Content-Type'] = 'application/json';
      return h;
    }

    var rawCart = null;
    var fresh = false;

    /**
     * «Обрыв» запроса Пятёрочки. fast — отказ защиты сети: ServicePipe отказывает протухшей куке на самый первый
     * запрос сборки, за доли секунды (на медленной связи — за секунды: предел 8 с при таймауте запроса 15 с) и при
     * живой связи. Таймаут, обрыв посреди записи (принятый запрос значит, что кука жива) и телефон без сети — не он:
     * только fast приложение лечит стиранием куки spsc (1.50). Время — самого запроса, без темпа и очереди.
     */
    function netFail(res, operation) {
      if (res.deadline || (requestDeadline && Date.now() >= requestDeadline)) {
        if (!fresh && rawCart && !input.peek) {
          try { localStorage[PYAT_CART] = rawCart; } catch (e) { }
        }
        var outDl = makeFail('deadline', 0, 'Пятёрочка: ' + (res.failure || 'истекло время сборки') + ' (' + res.ms + ' мс)');
        outDl.operation = operation;
        outDl.fast = false;
        return outDl;
      }
      var out = makeFail('net', 0, 'Пятёрочка: ' + (res.failure || 'нет HTTP-ответа') + ' (' + res.ms + ' мс)');
      out.operation = operation;
      out.fast = stats.requests === 1 && res.ms < 8000 && (typeof navigator === 'undefined' || navigator.onLine !== false);
      return out;
    }

    // Правка по касанию не перечитывает корзину, которую мы видели меньше PYAT_CART_MS назад: чтение —
    // 0,85 с из 1,5 с правки, после простоя до 3 с (замеры 12–13.11.2026). Ответ записи — корзина
    // целиком, по нему и сверяемся; не сошлось с памятью — та же сборка с чтением (reread).
    // Память берём и сразу стираем: оборванная сборка её не оставит (чтение заранее прежнюю не трогает,
    // пока не добыло новую). since — когда человек вернулся в приложение или из окна сети либо окно
    // сети уводили класть касаниями: корзину там могли поменять или оформить в заказ, памяти старше
    // веры нет. Часы телефона отскакивают и назад, поэтому abs.
    var memo = null;
    var memoAddress = null;
    try {
      rawCart = localStorage[PYAT_CART];
      if (!input.peek) delete localStorage[PYAT_CART];
      var keptCart = JSON.parse(rawCart || 'null');
      if (input.touch && keptCart && keptCart.parsed && keptCart.oid === oid
          && keptCart.at >= (input.since || 0) && Math.abs(Date.now() - keptCart.at) < PYAT_CART_MS) {
        memoAddress = keptCart.address || null;
        if (!input.place || !input.place.lat || memoAddress) memo = keptCart.parsed;
      }
    } catch (e) { }
    // Что сборка успела по памяти, повтор с чтением учитывает (carry): положенное остаётся в отчёте
    // нашим, а запись, которой сеть только что отказала, он второй раз не шлёт.
    var carry = input.carry || { lines: {}, dropped: 0 };
    function reread(sku, from) {
      input.touch = false;
      input.carry = { lines: linesRes || {}, dropped: dropped || 0, sku: sku, from: from, oid: oid };
      return runPyaterochka(input, linesIn, pauseMs, burst, tStart, makeFail);
    }
    /** Заказ уже не корзина — памяти о его корзине веры нет (чтение заранее само её не стирает). */
    function forget() {
      try { delete localStorage[PYAT_CART]; } catch (e) { }
    }
    /** Отказ записи, за которым может стоять устаревшая память: позиции уже нет, она уже есть, заказ не тот. */
    function staleBy(status) {
      return status === 400 || status === 404 || status === 409 || status === 410;
    }
    // Давние отказы сборка перепроверяет сама (again): их новый отказ — не повод не верить памяти.
    var refused = {};
    for (var ri = 0; ri < linesIn.length; ri++) {
      if (linesIn[ri] && linesIn[ri].again) refused[String(linesIn[ri].sku)] = true;
    }

    function orderUrl() {
      return 'https://5d.5ka.ru/api/orders/v10/orders/' + encodeURIComponent(oid) + '/';
    }

    var retriedRead = false;
    function canRecover() {
      return !input.peek && !newer(input) && requestDeadline > Date.now() + pauseMs + 150
        && (typeof navigator === 'undefined' || navigator.onLine !== false);
    }

    function checkResponse(res, operation) {
      checkLoginRev();
      var status = res.status;
      var failure;
      if (status === 401 || res.guest) failure = makeFail('auth', status, 'Пятёрочка просит войти заново');
      if (status === 403 || status === 429) failure = makeFail('wall', status, 'Пятёрочка временно ограничила запросы (' + status + ')');
      if (status >= 500) failure = makeFail('service', status, 'Сервис корзины Пятёрочки временно недоступен (' + status + ')');
      if (operation === 'session' && !failure && !res.token) {
        failure = makeFail('verify', status, 'Не удалось проверить вход в Пятёрочку. Повторите, когда появится связь.');
      }
      if (res.retryAt) {
        try { localStorage[retryKey] = String(res.retryAt); } catch (e) { }
        failure = Object.assign(makeFail('wall', status, 'Пятёрочка попросила подождать перед повтором (' + status + ')'),
          { retryAt: res.retryAt });
      }
      if (failure) {
        if (operation) failure.operation = operation;
        if (status === 401 || res.guest) pyatClearCachedAuth();
        else if (status === 403 || status === 429) forget();
        throw new CartRunFailure(failure);
      }
      return res;
    }

    async function read(url, retry) {
      var res = await httpReq('GET', url, headers(false), null, true);
      // A single, paced retry of an ordinary read. Never retry a refusal or a cancelled edit.
      if (retry && !retriedRead && !res.retryAt && canRecover() && (res.status === 502 || res.status === 503 || res.status === 504
          || (res.status === 0 && res.failure === 'ошибка связи'))) {
        retriedRead = true;
        await waitMs(pauseMs);
        await pace(pauseMs, burst);
        if (!newer(input)) res = await httpReq('GET', url, headers(false), null, true);
      }
      return checkResponse(res);
    }

    async function verifyWrite() {
      await pace(pauseMs, burst);
      var readBack = await read(orderUrl(), false);
      if (readBack.status < 200 || readBack.status >= 300 || !pyatDraft(readBack.json)
          || (readBack.json.id != null && String(readBack.json.id) !== String(oid)) || !pyatParse(readBack.json)) {
        forget();
        throw new CartRunFailure(makeFail('confirm', readBack.status, 'Пятёрочка не подтвердила состав корзины после изменения'));
      }
      return readBack;
    }

    async function write(method, url, body, sku, quantity) {
      if (newer(input)) throw new CartRunFailure(makeFail('superseded', 0, 'Список покупок уже изменился'));
      var res = await httpReq(method, url, headers(body != null), body, true, true);
      // A write with a lost response may have reached the store. Only read back the same cart.
      if (!res.retryAt && (res.status === 0 || res.status >= 500)) {
        if (canRecover()) {
          var verified = await verifyWrite();
          var confirmedCart = pyatParse(verified.json).cart;
          var actual = confirmedCart[sku] || 0;
          if (actual !== quantity) {
            throw new CartRunFailure(makeFail('confirm', res.status,
              'Пятёрочка подтвердила ' + actual + ' шт. после изменения до ' + quantity, confirmedCart));
          }
          return verified;
        }
        if (res.status === 0) {
          var lostWrite = netFail(res, 'write');
          lostWrite.uncertain = true;
          throw new CartRunFailure(lostWrite);
        }
      }
      return checkResponse(res);
    }

    var initRes;
    for (;;) {
      if (memo) break;
      var found = false;
      if (!oid) {
        // Сайт теряет orderId из cart-store, а корзина в сети жива (эмулятор, 09.11.2026):
        // берём действующую. Оплаченный или оформленный заказ не трогаем никогда.
        await pace(pauseMs, burst);
        var actRes = await read('https://5d.5ka.ru/api/orders/v3/orders/?in_action=true', true);
        if (actRes.status === 0) {
          return netFail(actRes, 'list_orders');
        }
        // Отказ сети — не «адрес не выбран»: шаг человека тут не нужен.
        if (actRes.status >= 400 || !actRes.json || !Array.isArray(actRes.json.items)) {
          return makeFail('read', actRes.status, 'Пятёрочка: список заказов не читается');
        }
        var drafts = actRes.json.items.filter(pyatDraft);
        var act = drafts.find(function (draft) {
          var point = pyatAddress(draft);
          return input.place && point && samokatApart(point, input.place) <= PYAT_NEAR_M;
        }) || drafts[0];
        oid = act && act.id;
        // Если действующей корзины нет совсем (новая или пустая) и есть координаты человека — создаём черновик заказа.
        var homeCreate = input.place && input.place.lat && input.place.lon ? input.place : null;
        if (!oid && !drafts.length && homeCreate && !input.peek) {
          var panel = pyatDeliveryPanel();
          var sel = panel && panel.selectedAddress;
          var selPt = pyatAddress(sel);
          var sapCode = (sel && sel.sapCode && selPt && samokatApart(selPt, homeCreate) <= PYAT_NEAR_M)
            ? String(sel.sapCode) : '';
          var userAddr = (sel && sel.value && sel.value.userAddress && selPt && samokatApart(selPt, homeCreate) <= PYAT_NEAR_M)
            ? Object.assign({}, sel.value.userAddress) : {};
          if (!sapCode) {
            await pace(pauseMs, burst);
            var storeUrl = 'https://5d.5ka.ru/api/orders/v1/orders/stores/?lon='
              + encodeURIComponent(String(homeCreate.lon)) + '&lat=' + encodeURIComponent(String(homeCreate.lat));
            var storeRes = await read(storeUrl, false);
            if (storeRes.status >= 200 && storeRes.status < 300 && storeRes.json && storeRes.json.sap_code
                && storeRes.json.has_delivery !== false) {
              sapCode = String(storeRes.json.sap_code);
            }
          }
          if (sapCode) {
            userAddr.lat = Number(homeCreate.lat);
            userAddr.lon = Number(homeCreate.lon);
            await pace(pauseMs, burst);
            var createBody = JSON.stringify({
              address: userAddr,
              is_active: true,
              type: 'delivery',
              sap_code: sapCode,
              replacement: 'delete'
            });
            var crRes = await httpReq('POST', 'https://5d.5ka.ru/api/orders/v12/orders/', headers(true), createBody, true, true);
            checkResponse(crRes);
            if (crRes.status >= 200 && crRes.status < 300 && crRes.json && crRes.json.id) {
              oid = String(crRes.json.id);
              try { localStorage[PYAT_ORDER] = JSON.stringify({ id: oid, at: Date.now() }); } catch (e) { }
            }
          }
        }
        found = true;
      }
      if (!oid) {
        forget();
        return makeFail('address', 0, 'Пятёрочка: в приложении сети не выбран адрес доставки');
      }

      await pace(pauseMs, burst);
      initRes = await read(orderUrl(), true);
      // Номер от сайта или из памяти мог устареть: заказ оформили, оплатили или его больше нет.
      // Такой не трогаем — ищем действующий. Прочие отказы сети — не про номер, его не забываем.
      var stale = initRes.status === 404 || initRes.status === 410
        || (initRes.status >= 200 && initRes.status < 300 && pyatPlaced(initRes.json));
      // После смены адреса старый номер из памяти может всё ещё отвечать успешным заказом в другом городе.
      if (known && !stale && initRes.status === 200 && input.place) {
        var cachedPoint = pyatAddress(initRes.json);
        stale = cachedPoint && samokatApart(cachedPoint, input.place) > PYAT_NEAR_M;
      }
      if (stale) forget();
      if (found || !stale) break;
      oid = '';
      known = false;
      try { delete localStorage[PYAT_ORDER]; } catch (e) { }
    }
    // Перечитывание нашло другой заказ: что писали в прежний и в чём он отказал, к этому не относится.
    if (carry.oid && carry.oid !== oid) carry = { lines: {}, dropped: 0 };
    // У другого аккаунта X5 или нового заказа может оказаться тот же артикул
    // с тем же количеством. Старая запись владельца действует лишь в своём
    // черновике. Сам идентификатор остаётся на устройстве.
    var draftKey = (typeof oid === 'string' || (Number.isSafeInteger(oid) && oid > 0))
      && /^[A-Za-z0-9_-]{1,128}$/.test(String(oid)) ? String(oid) : '';
    var sameDraft = !!draftKey && input.ledgerDraft === draftKey;
    // Даже при ручной сборке без снятия позиций есть старая запись о наших
    // товарах. Их исчезновение между двумя ответами учитываем и в этом случае.
    var needsLedgerProof = sameDraft && Object.keys(input.mine || {}).some(function (sku) {
      return Number(input.mine[sku]) > 0;
    });
    if (memo && needsLedgerProof) return reread();
    var parsed = memo;
    if (!parsed) {
      if (initRes.status === 0) {
        return netFail(initRes, 'read_cart');
      }
      if (initRes.status >= 400 || !initRes.json) {
        return makeFail('read', initRes.status, 'Пятёрочка: корзина не читается');
      }
      // Только что найденный заказ тем временем оформили: это уже не корзина, писать в него нельзя.
      if (!pyatDraft(initRes.json) || (initRes.json.id != null && String(initRes.json.id) !== String(oid))) {
        return makeFail('read', initRes.status, 'Пятёрочка не подтвердила действующую корзину');
      }

      if (needsLedgerProof && !pyatDropSnapshot(initRes.json, oid)) {
        forget();
        return makeFail('confirm', initRes.status, 'Пятёрочка не подтвердила полный состав корзины');
      }

      parsed = pyatParse(initRes.json);
      if (!parsed) {
        return makeFail('read', initRes.status, 'Пятёрочка: ответ корзины не распознан');
      }
      if (!known && pyatDraft(initRes.json)) {
        try {
          localStorage[PYAT_ORDER] = JSON.stringify({ id: oid, at: Date.now() });
        } catch (e) { }
      }
    }

    // Адрес корзины против адреса человека (1.63). Сайт Пятёрочки сам берёт адрес по умолчанию («Тверская улица, 1»
    // в Москве), когда в окне его не выбирали или данные сайта стёрлись: так было у владельца 16.11.2026 при адресе в
    // Петербурге. Цены и наличие такой корзины — чужого магазина: не пишем в неё и честно говорим, что выбрать.
    // Сам адрес в причину не пишем (она уходит в журнал сервера), только расстояние.
    var home = input.place && input.place.lat && input.place.lon ? input.place : null;
    var there = pyatAddress(initRes && initRes.json) || (memo && memoAddress);
    if (!there && cs.order && !pyatPlaced(cs.order) && String(cs.order.id || cs.orderId) === String(oid)) {
      there = pyatAddress(cs.order);
    }
    if (home && !there) {
      forget();
      return makeFail('address', 0, 'Не удалось проверить адрес доставки в Пятёрочке. Выберите свой адрес в магазине.');
    }
    if (home && there && samokatApart(there, home) > PYAT_NEAR_M) {
      forget();
      return makeFail('address', 0, 'Пятёрочка: в окне сети выбран адрес в ' + Math.round(samokatApart(there, home) / 1000)
        + ' км от адреса из приложения — откройте Пятёрочку и выберите свой адрес');
    }

    var lastCart = parsed.cart;
    var lastTotal = parsed.total;
    fresh = !memo;          // parsed — ответ сети из этой сборки, а не память
    var snapshotTrusted = !memo && pyatDropSnapshot(initRes.json, oid);
    var hot = false;            // отказ по конкретной позиции не требует перечитывать корзину
    var same = false;           // давний отказ (again) снова получил 400: корзина та же, что в памяти (1.60)
    var stop;
    var dropOwned = ownAt(input, lastCart);
    if (!sameDraft) dropOwned = {};
    var dropObserved = Object.assign({}, lastCart);

    // Уменьшение могло убрать сначала наше. Последующее увеличение считаем
    // покупательским, даже если итоговое количество вернулось к прежнему.
    function observeDropCart(cart) {
      Object.keys(dropOwned).forEach(function (sku) {
        var before = Math.max(0, Number(dropObserved[sku]) || 0);
        var now = Math.max(0, Number(cart[sku]) || 0);
        dropOwned[sku] = Math.min(now, Math.max(0, dropOwned[sku] - Math.max(0, before - now)));
      });
      dropObserved = Object.assign({}, cart);
    }

    /** Ответ удачной записи — корзина целиком. null — идём дальше; иначе итог, с которым сборка выходит. */
    async function after(json) {
      var p = json && pyatParse(json);
      if (!pyatPlaced(json) && (!p || (needsLedgerProof && !pyatDropSnapshot(json, oid)))) {
        if (json && json.id != null && String(json.id) !== String(oid)) {
          forget();
          return makeFail('confirm', 0, 'Пятёрочка вернула другую корзину');
        }
        json = (await verifyWrite()).json;
        p = pyatParse(json);
      }
      if (json && json.id != null && String(json.id) !== String(oid)) {
        forget();
        return makeFail('confirm', 0, 'Пятёрочка вернула другую корзину');
      }
      if (pyatPlaced(json)) {
        // Корзину оформили в заказ, пока мы шли по памяти или между чтением и записью: больше в него
        // не пишем, память и номер заказа забываем.
        try {
          delete localStorage[PYAT_CART];
          delete localStorage[PYAT_ORDER];
        } catch (e) { }
        return makeFail('read', 0, 'Пятёрочка: корзина сети уже оформлена в заказ', lastCart);
      }
      if (needsLedgerProof && !pyatDropSnapshot(json, oid)) {
        forget();
        return makeFail('confirm', 0, 'Пятёрочка не подтвердила полный состав корзины');
      }
      there = pyatAddress(json) || there;
      if (home && there && samokatApart(there, home) > PYAT_NEAR_M) {
        forget();
        return makeFail('address', 0, 'Пятёрочка: выберите адрес доставки в магазине');
      }
      snapshotTrusted = pyatDropSnapshot(json, oid);
      observeDropCart(p.cart);
      parsed = p;
      lastCart = p.cart;
      lastTotal = p.total;
      fresh = true;
      return null;
    }

    var linesRes = {};
    var opsLines = [];
    for (var i = 0; i < linesIn.length; i++) {
      var l = linesIn[i];
      var s = String(l.sku || '');
      if (!/^\d+$/.test(s)) {
        linesRes[s] = { retry: true };
      } else if (/^(kg|g|кг|г|гр)$/i.test(String(l.unit || '').trim())
          || (parsed.items && parsed.items[s] && parsed.items[s].weighted)) {
        // shortcut: весовые Пятёрочки кладём касаниями, пока не замерен их qty
        linesRes[s] = { retry: true };
      } else {
        opsLines.push(l);
      }
    }

    var plan = ops(lastCart, opsLines, dropOwned, input.want, input.drop);
    // Свериться с сетью можно только по ответу записи: писать нечего — читаем, как раньше. Одни давние отказы
    // пишем по памяти без чтения: их новый 400 («Нельзя добавить товар») память не опровергает, а чтение перед ним —
    // секунда-две правки (эмулятор, 15.11.2026: тронутый батон, которого Пятёрочка не берёт, — 6,3 и 7,2 с вместо
    // 3–4 с; 1.60). Другой отказ давней позиции (404, 409, 403…) идёт той же дорогой, что у остальных.
    if (memo && !plan.set.length && !plan.drops.length) return reread();

    // Выполнение set
    var dropped = carry.dropped || 0;
    var wroteAny = false;
    var staleRun = false;
    for (var si = 0; si < plan.set.length; si++) {
      if (wroteAny && newer(input)) {
        staleRun = true;
        break;
      }
      var op = plan.set[si];
      var sku = op.sku;
      // Предыдущая запись уже могла показать новое количество этой позиции.
      // Не ставим старую цель поверх товара, который покупатель успел добавить.
      var from = Math.max(0, Number(lastCart[sku]) || 0);
      var to = op.to;
      var calls = [];
      if (from !== op.from && !snapshotTrusted) {
        forget();
        return makeFail('confirm', 0, 'Пятёрочка не подтвердила состав корзины перед изменением', lastCart);
      }
      var currentItem = parsed.items && parsed.items[sku];
      if (currentItem && currentItem.weighted) {
        linesRes[sku] = { retry: true };
        continue;
      }
      if (from >= to) {
        linesRes[sku] = { ok: !(currentItem && currentItem.gone), how: 'kept', put: 0, q: from,
          price: currentItem ? currentItem.price : 0, gone: !!(currentItem && currentItem.gone),
          retry: false, why: currentItem && currentItem.gone ? 'нет в наличии у сети' : '', calls: [] };
        continue;
      }
      // Этой же записи сеть отказала мгновение назад, до перечитывания: второй раз не спрашиваем.
      if (carry.sku === sku && carry.from === from && carry.lines[sku]) {
        linesRes[sku] = carry.lines[sku];
        continue;
      }
      await pace(pauseMs, burst);

      if (to === 0) {
        var delUrl = 'https://5d.5ka.ru/api/orders/v8/orders/' + encodeURIComponent(oid) + '/item/' + encodeURIComponent(sku) + '/';
        var dRes = await write('DELETE', delUrl, null, sku, 0);
        calls.push(formatCall('DELETE', delUrl, dRes, oid));
        if (dRes.status >= 400) {
          var wd = errText(dRes);
          linesRes[sku] = { ok: false, how: 'request', put: 0, q: from, price: 0, gone: false, retry: false, why: 'сеть ответила ' + dRes.status + ': ' + wd, calls: calls };
          if (memo && !(refused[sku] && dRes.status === 400)) {
            if (staleBy(dRes.status)) return reread(sku, from);
            hot = true;
          } else if (memo) same = true;
          continue;
        }
        stop = await after(dRes.json);
        if (stop) return stop;
        wroteAny = true;
        linesRes[sku] = { ok: true, how: 'request', put: 0, q: 0, price: 0, gone: false, retry: false, why: '', calls: calls };
      } else if (from === 0) {
        var postUrl = 'https://5d.5ka.ru/api/orders/v8/orders/' + encodeURIComponent(oid) + '/item/';
        var postBody = JSON.stringify({ plu: Number(sku), qty: to, uom: 'шт' });
        var pRes = await write('POST', postUrl, postBody, sku, to);
        calls.push(formatCall('POST', postUrl, pRes, oid));
        if (pRes.status >= 400) {
          var wp = errText(pRes);
          if (pRes.status === 400 && /uom|единиц[а-я]*\s+измерен|весов/i.test(wp)) {
            linesRes[sku] = { ok: false, how: 'request', put: 0, q: 0, price: 0, gone: false, retry: true, why: 'сеть ответила ' + pRes.status + ': ' + wp, calls: calls };
            continue;
          }
          var outP = wp === 'нет в наличии';
          linesRes[sku] = { ok: false, how: 'request', put: 0, q: 0, price: 0, gone: outP, retry: false, why: outP ? 'нет в наличии у сети' : 'сеть ответила ' + pRes.status + ': ' + wp, calls: calls };
          if (memo && !(refused[sku] && pRes.status === 400)) {
            if (staleBy(pRes.status)) return reread(sku, from);
            hot = true;
          } else if (memo) same = true;
          continue;
        }
        stop = await after(pRes.json);
        if (stop) return stop;
        wroteAny = true;
        var curP = parsed.items && parsed.items[sku];
        var curQ = lastCart[sku] || 0;
        var itGone = curP ? curP.gone : false;
        linesRes[sku] = {
          ok: !itGone,
          how: 'request',
          put: Math.max(0, curQ - from),
          q: curQ,
          price: curP ? curP.price : 0,
          gone: itGone,
          retry: false,
          why: itGone ? 'нет в наличии у сети' : '',
          calls: calls
        };
      } else {
        var putUrl = 'https://5d.5ka.ru/api/orders/v8/orders/' + encodeURIComponent(oid) + '/item/' + encodeURIComponent(sku) + '/';
        var putBody = JSON.stringify({ qty: to });
        var putRes = await write('PUT', putUrl, putBody, sku, to);
        calls.push(formatCall('PUT', putUrl, putRes, oid));
        if (putRes.status >= 400) {
          var wu = errText(putRes);
          linesRes[sku] = { ok: false, how: 'request', put: 0, q: from, price: 0, gone: false, retry: false, why: 'сеть ответила ' + putRes.status + ': ' + wu, calls: calls };
          if (memo && !(refused[sku] && putRes.status === 400)) {
            if (staleBy(putRes.status)) return reread(sku, from);
            hot = true;
          } else if (memo) same = true;
          continue;
        }
        stop = await after(putRes.json);
        if (stop) return stop;
        wroteAny = true;
        var curP2 = parsed.items && parsed.items[sku];
        var curQ2 = lastCart[sku] || 0;
        var itGone2 = curP2 ? curP2.gone : false;
        linesRes[sku] = {
          ok: !itGone2,
          how: 'request',
          put: Math.max(0, curQ2 - from),
          q: curQ2,
          price: curP2 ? curP2.price : 0,
          gone: itGone2,
          retry: false,
          why: itGone2 ? 'нет в наличии у сети' : '',
          calls: calls
        };
      }
    }

    // Выполнение drops (весовые не трогаем)
    for (var di = 0; di < plan.drops.length; di++) {
      if (wroteAny && newer(input)) {
        staleRun = true;
        break;
      }
      var dOp = plan.drops[di];
      var dSku = dOp.sku;
      // Между записями состав может измениться. Снимаем только то, что ещё
      // принадлежит приложению по каждому полному ответу в этой попытке.
      var dFrom = Math.max(0, Number(lastCart[dSku]) || 0);
      var dWant = Math.max(0, Number((input.want || {})[dSku]) || 0);
      var dMine = Math.max(0, Number(dropOwned[dSku]) || 0);
      var dTo = Math.max(dWant, dFrom - dMine);
      if (!fresh || dMine <= 0 || dTo >= dFrom) continue;
      if (parsed.items && parsed.items[dSku] && parsed.items[dSku].weighted) continue;
      await pace(pauseMs, burst);

      if (dTo === 0) {
        var dropDelUrl = 'https://5d.5ka.ru/api/orders/v8/orders/' + encodeURIComponent(oid) + '/item/' + encodeURIComponent(dSku) + '/';
        var rDel = await write('DELETE', dropDelUrl, null, dSku, 0);
        if (rDel.status >= 400 && memo) {
          if (staleBy(rDel.status)) return reread();
          hot = true;
        }
        if (rDel.status >= 400) return makeFail('confirm', rDel.status, 'Пятёрочка не подтвердила удаление товара');
        stop = await after(rDel.json);
        if (stop) return stop;
        wroteAny = true;
      } else {
        var dropPutUrl = 'https://5d.5ka.ru/api/orders/v8/orders/' + encodeURIComponent(oid) + '/item/' + encodeURIComponent(dSku) + '/';
        var rPut = await write('PUT', dropPutUrl, JSON.stringify({ qty: dTo }), dSku, dTo);
        if (rPut.status >= 400 && memo) {
          if (staleBy(rPut.status)) return reread();
          hot = true;
        }
        if (rPut.status >= 400) return makeFail('confirm', rPut.status, 'Пятёрочка не подтвердила уменьшение количества');
        stop = await after(rPut.json);
        if (stop) return stop;
        wroteAny = true;
      }
      if ((lastCart[dSku] || 0) !== dTo) {
        return makeFail('confirm', 0, 'Количество в корзине Пятёрочки отличается после удаления', lastCart);
      }
      dropped += dFrom - dTo;
    }

    // Записи не вышло (весовое лишнее не снимаем) — свериться не с чем: читаем. Сеть отказывает
    // (hot) — не читаем: отчёт по памяти, и память он не продлевает. Давний отказ снова (same) — тоже по памяти.
    if (memo && !fresh && !hot && !same) return reread();
    if (memo && fresh) {
      // По памяти позиция «лежит», а в ответе записи её нет или её меньше: читаем и докладываем.
      var miss = ops(lastCart, opsLines, ownAt(input, lastCart), input.want, false).set;
      for (var mi = 0; mi < miss.length; mi++) {
        if (!linesRes[miss[mi].sku]) return reread();
      }
    }

    // Kept позиции — по самому свежему ответу сети
    for (var ki = 0; ki < plan.kept.length; ki++) {
      var keptSku = plan.kept[ki];
      var pIt = parsed.items && parsed.items[keptSku];
      var isGone = pIt ? pIt.gone : false;
      linesRes[keptSku] = {
        ok: !isGone,
        how: 'kept',
        put: 0,
        q: lastCart[keptSku] || 0,
        price: pIt ? pIt.price : 0,
        gone: isGone,
        retry: false,
        why: isGone ? 'нет в наличии у сети' : '',
        calls: []
      };
    }

    // A later response can reduce a quantity or remove a previously confirmed line.
    for (var wantedLine of opsLines) {
      var result = linesRes[wantedLine.sku];
      if (!result || !result.ok) continue;
      var entry = parsed.items[wantedLine.sku];
      var expected = Number(wantedLine.target == null ? 1 : wantedLine.target);
      result.q = lastCart[wantedLine.sku] || 0;
      if (result.q < expected || (entry && entry.gone)) {
        result.ok = false;
        result.gone = !!(entry && entry.gone);
        result.why = result.gone ? 'нет в наличии у сети' : 'Пятёрочка подтвердила ' + result.q + ' из ' + expected;
      }
      result.put = Math.min(result.put, result.q);
      result.price = entry ? entry.price : 0;
    }

    // Положенное по памяти до перечитывания остаётся в отчёте нашим.
    for (var cSku in carry.lines) {
      var was = carry.lines[cSku];
      var nowRes = linesRes[cSku];
      if (was && was.put > 0 && nowRes && nowRes.how === 'kept') {
        nowRes.how = 'request';
        nowRes.put = was.put;
        nowRes.calls = was.calls;
      }
    }

    if (fresh) {
      try {
        localStorage[PYAT_CART] = JSON.stringify({ oid: oid, at: Date.now(), parsed: parsed, address: there });
      } catch (e) { }
    } else if (memo && same && !hot) {
      // Ничего не записалось: корзина та, что в памяти, и следующей правке читать её незачем. Срок прежний (at).
      try { localStorage[PYAT_CART] = rawCart; } catch (e) { }
    }

    var outRes = {
      ok: true,
      ms: Date.now() - tStart,
      lines: linesRes,
      cart: lastCart,
      dropped: dropped,
      total: lastTotal,
      meta: (parsed && parsed.meta) || {}
    };
    // Верхняя граница только для прежнего своего. Новые подтверждённые
    // добавления учитываются отдельно через lines[sku].put.
    if (snapshotTrusted && draftKey) outRes.ledgerDraft = draftKey;
    if (needsLedgerProof) outRes.ownedRetained = dropOwned;
    if (staleRun) outRes.stale = true;
    return outRes;
  }

  // --- 1.7 Адаптер Дикси ---
  function dixyFormData(action, quantity, id) {
    var fd = new FormData();
    fd.append('sender', 'basket');
    fd.append('action', action);
    fd.append('quantity', String(quantity != null ? quantity : 0));
    fd.append('id', String(id != null ? id : 0));
    fd.append('initiator', 'listingInitiator');
    fd.append('orderData', '');
    fd.append('promocode', '');
    return fd;
  }

  // Адрес карточки и её ответ должны относиться к одному артикулу. Внутренний id
  // из data-bsk_data — другой идентификатор, сравнивать его с артикулом нельзя.
  function dixyCardUrl(raw, sku, origin) {
    try {
      var u = new URL(raw, origin), code = String(sku || '').trim().toUpperCase();
      if (u.origin !== origin || u.protocol !== 'https:' || !/^[A-Z0-9]{6,}$/.test(code)
          || /%2f|%5c/i.test(u.pathname)) return false;
      var path = u.pathname.replace(/\/+$/, '').toUpperCase();
      if (path.indexOf('/PRODUCT/') === 0) {
        var product = path.slice('/PRODUCT/'.length);
        return product.indexOf('/') < 0 && product.endsWith('-' + code) && product.length > code.length + 1;
      }
      var parts = path.split('/');
      return parts.length >= 4 && parts[1] === 'CATALOG' && parts[parts.length - 1] === code;
    } catch (e) { return false; }
  }

  // Только JSON, переданный initElementData; никакой код страницы не выполняем.
  function dixyElementData(doc) {
    var objects = [], scripts = doc.querySelectorAll('script');
    for (var i = 0; i < scripts.length; i++) {
      var text = scripts[i].textContent || '', marker = /\binitElementData\s*\(/g, hit;
      while ((hit = marker.exec(text))) {
        var start = marker.lastIndex;
        while (/\s/.test(text.charAt(start)) && start < text.length) start++;
        if (text.charAt(start) !== '{') continue;
        var depth = 0, quoted = false, escaped = false;
        for (var j = start; j < text.length; j++) {
          var ch = text.charAt(j);
          if (quoted) {
            if (escaped) escaped = false;
            else if (ch === '\\') escaped = true;
            else if (ch === '"') quoted = false;
          } else if (ch === '"') quoted = true;
          else if (ch === '{') depth++;
          else if (ch === '}' && --depth === 0) {
            try {
              var item = JSON.parse(text.slice(start, j + 1));
              if (item && typeof item === 'object') objects.push(item);
            } catch (e) { /* Не JSON: такую карточку не удостоверяем. */ }
            marker.lastIndex = j + 1;
            break;
          }
        }
      }
    }
    return objects;
  }

  function dixyCard(html, sku, origin) {
    if (typeof DOMParser === 'undefined') return null;
    try {
      var doc = new DOMParser().parseFromString(html || '', 'text/html');
      // Карусели товаров не входят в главный блок карточки. Если блоков несколько
      // и их идентификаторы расходятся, выбирать первый нельзя.
      var nodes = doc.querySelectorAll('.main-info .card-line.detail[data-template="detail-button"]');
      if (!nodes.length) return null;
      var id = '', ratio = 0, stock = 0;
      for (var i = 0; i < nodes.length; i++) {
        var node = nodes[i], fields = String(node.getAttribute('data-bsk_data') || '').trim().split(/\s+/);
        var thisId = String(node.getAttribute('data-id') || '');
        if (fields.length !== 5 || !/^\d+$/.test(fields[0]) || fields[0] !== thisId
            || !/^\d+(?:\.\d+)?$/.test(fields[1]) || !/^\d+(?:\.\d+)?$/.test(fields[2])
            || !/^\d+(?:\.\d+)?$/.test(fields[4]) || !(Number(fields[1]) > 0)) return null;
        if (id && (id !== thisId || ratio !== Number(fields[1]) || stock !== Number(fields[2]))) return null;
        id = thisId; ratio = Number(fields[1]); stock = Number(fields[2]);
      }
      var code = String(sku || '').trim().toUpperCase(), data = dixyElementData(doc), matched = false;
      for (var j = 0; j < data.length; j++) {
        var item = data[j], itemId = String(item.id == null ? '' : item.id);
        var itemSku = String(item.xml_id == null ? '' : item.xml_id).trim().toUpperCase();
        if (itemId === id) {
          if (!itemSku || itemSku !== code || (item.url && !dixyCardUrl(item.url, sku, origin))) return null;
          if (item.canBuy === false) stock = 0;
          matched = true;
        } else if (itemSku === code) {
          // Искомый товар присутствует только в чужом блоке или id не совпал.
          return null;
        }
      }
      if (!matched) {
        // Старые страницы без initElementData принимаем только с собственным
        // canonical на тот же артикул и найденным главным блоком покупки.
        var links = doc.querySelectorAll('link[rel~="canonical"]');
        if (links.length !== 1 || !dixyCardUrl(links[0].getAttribute('href'), sku, origin)) return null;
      }
      return { id: id, ratio: ratio, stock: stock };
    } catch (e) { return null; }
  }

  function dixyVerifiedId(item) {
    return !!item && (item.verified === 'cart-v1' || item.verified === 'detail-v1')
      && /^[1-9]\d*$/.test(String(item.id || '')) && Number(item.ratio) > 0
      && Number.isFinite(Number(item.ratio));
  }

  function dixyReadFailure(result, makeFail) {
    var status = result.status;
    if (status === 0) return makeFail('net', 0, 'Дикси: обрыв сети');
    if (status === 401) return makeFail('auth', status, 'Дикси: требуется вход');
    if (status === 403 || status === 429) return makeFail('wall', status, 'Дикси: сеть ограничила запросы (' + status + ')');
    if (status < 200 || status >= 300) return makeFail('read', status, 'Дикси: ошибка чтения (' + status + ')');
    return null;
  }

  var DIXY_STORE_MS = 6 * 3600 * 1000;
  // Корзина Дикси из последнего ответа сети — та же память, что у Пятёрочки (1.41): чтение корзины у
  // Дикси считает скидки и занимает от 0,3 до 1,4 с (замер 13.11.2026), а правка читала её дважды.
  var DIXY_CART = 'kz.dixy.cart';
  var DIXY_CART_MS = PYAT_CART_MS;

  async function runDixy(input, linesIn, pauseMs, burst, tStart, makeFail, proofState) {
    proofState = proofState || { usedMemo: false };
    function forgetStore() {
      try { delete localStorage['kz.dixy.store']; delete localStorage[DIXY_CART]; } catch (e) { }
    }
    // Магазин проверяем раз в DIXY_STORE_MS: сброшенный магазин выдаст и чтение корзины (showMap).
    // localStorage, а не sessionStorage (1.35): после запуска приложения окно новое, и первая правка
    // платила лишним запросом и паузой темпа (замер 12.11.2026: 6 запросов, 4,4 с из отведённых 5).
    // Метка общая с окном человека на dixy.ru и переживает перезапуск приложения.
    var storeOk = false;
    try {
      var storeAge = Date.now() - Number(localStorage['kz.dixy.store'] || 0);
      storeOk = storeAge >= 0 && storeAge < DIXY_STORE_MS;
    } catch (e) {}
    if (input.checkStore === true || !storeOk) {
      await pace(pauseMs, burst);
      var chkFd = new FormData();
      chkFd.append('action', 'isStoreDefined');
      var chkRes = await httpReq('POST', '/ajax/ajax.php', null, chkFd);
      var checkFailure = dixyReadFailure(chkRes, makeFail);
      if (checkFailure) { forgetStore(); return checkFailure; }
      var defined = chkRes.json && chkRes.json.storeDefined;
      if ([false, 0, '0', 'false'].indexOf(defined) >= 0 || (chkRes.json && chkRes.json.action === 'showMap')) {
        forgetStore();
        return makeFail('address', chkRes.status, 'Дикси: на сайте сети не выбран магазин или адрес');
      }
      if ([true, 1, '1', 'true'].indexOf(defined) < 0) {
        forgetStore();
        return makeFail('read', chkRes.status, 'Дикси: сеть не подтвердила выбор магазина');
      }
      try { localStorage['kz.dixy.store'] = String(Date.now()); } catch (e) {}
    }

    // Правка по касанию не читает корзину, которую мы видели меньше DIXY_CART_MS назад и не раньше since
    // (как у Пятёрочки): пишем по памяти и сверяемся чтением после записи. update и remove задают количество
    // целиком, add кладёт сверх лежащего — после него число ставим целиком, если сеть показала больше.
    // Чего память не знала в меньшую сторону (товар сняли, его стало меньше), покажет чтение, и сборка
    // пойдёт заново, уже с чтением (reread). Что человек за эту минуту доложил с другого устройства, запись
    // по памяти срежет до числа из нашей корзины. Память берём и сразу стираем: оборванная сборка её не
    // оставит (чтение заранее прежнюю не трогает, пока не добыло новую).
    var memo = null;
    try {
      var rawCart = localStorage[DIXY_CART];
      if (!input.peek) delete localStorage[DIXY_CART];
      var keptCart = JSON.parse(rawCart || 'null');
      if (input.touch && keptCart && keptCart.parsed && keptCart.at >= (input.since || 0)
          && Math.abs(Date.now() - keptCart.at) < DIXY_CART_MS) {
        memo = keptCart.parsed;
        proofState.usedMemo = true;
      }
    } catch (e) { }
    // shortcut: повтор с чтением не помнит первую попытку — положенное и снятое ею (put, dropped) в отчёте
    // «уже лежало», а запись, в которой сеть отказала или дала меньше, уйдёт второй раз; нужна точность —
    // переносить, как carry у Пятёрочки.
    var plainFail = makeFail;
    function reread() {
      input.touch = false;
      return runDixy(input, linesIn, pauseMs, burst, tStart, plainFail, proofState);
    }
    // Память-расчёт (1.46) — не ответ сети: отказ сборки по ней повторяется с чтением — после паузы темпа и
    // один раз (повтор памяти не берёт, его отказ — plainFail). По корзине-расчёту из отказа приложение
    // убавило бы «своё» на запись, которую сеть приняла и не выполнила, и товар остался бы в её корзине чужим.
    // Сборке старше 20 с повтор не даём: приложение ждёт сборку 45 с (CARTAPI_WAIT_MS) и потом пишет
    // касаниями. Запрос без ответа держит 15 с: после одного такого повтор успевает (начнётся к 21-й секунде,
    // его зависший запрос кончит сборку к 37-й), после двух — нет. Отказ старой сборки уходит без корзины,
    // «своё» приложение не трогает (1.47; в 1.46 порог был 10 с — зависший запрос оставался без повтора).
    if (memo && memo.reckoned) {
      makeFail = function (stage, status, why) {
        if (Math.abs(Date.now() - tStart) > 20000) return plainFail(stage, status, why);
        return waitMs(pauseMs).then(reread);
      };
    }

    var parsed = memo;
    if (!parsed) {
      await pace(pauseMs, burst);
      var initRes = await httpReq('POST', '/ajax/ajax.php', null, dixyFormData('calculateDiscounts', 0, 0));
      var cartFailure = dixyReadFailure(initRes, plainFail);
      if (cartFailure) {
        try { delete localStorage['kz.dixy.store']; delete localStorage[DIXY_CART]; } catch (e) {}
        return cartFailure;
      }
      // Магазин сброшен или корзина не читается: и памяти о корзине веры нет (чтение заранее её не стирает).
      if (initRes.json && initRes.json.action === 'showMap') {
        try { delete localStorage['kz.dixy.store']; delete localStorage[DIXY_CART]; } catch (e) {}
        return makeFail('address', initRes.status, 'Дикси: на сайте сети не выбран магазин или адрес');
      }

      parsed = dixyParse(initRes.json);
      if (!parsed) {
        // Сброшенный магазин сеть может выдать и не словом showMap: в следующий раз спросим заново.
        try { delete localStorage['kz.dixy.store']; delete localStorage[DIXY_CART]; } catch (e) {}
        return makeFail('read', initRes.status, 'Дикси: корзина не читается');
      }
    }

    var lastCart = parsed.cart;
    var lastTotal = parsed.total;
    function writeNeedsStore(result) {
      if (!result.json || result.json.action !== 'showMap') return null;
      forgetStore();
      // Не повторяем запись: ответ может означать, что магазин сменился во время запроса.
      return plainFail('address', result.status, 'Дикси: на сайте сети не выбран магазин или адрес', lastCart);
    }

    // Кэш числовых id Дикси (localStorage['kz.dixy.ids'])
    var dixyIds = {};
    try {
      if (typeof localStorage !== 'undefined' && localStorage['kz.dixy.ids']) {
        dixyIds = JSON.parse(localStorage['kz.dixy.ids']);
      }
    } catch (e) {
      dixyIds = {};
    }

    // Старая запись могла попасть сюда из первой рекомендации на чужой странице.
    // Принимаем пару из ответа реальной корзины либо подтверждённую карточкой;
    // расчёт прерванной сборки (reckoned) не является ответом сети.
    var changedCache = false;
    if (!memo || !memo.reckoned) {
      for (var k in parsed.items) {
        var oldId = dixyIds[k];
        if (!dixyVerifiedId(oldId) || String(oldId.id) !== String(parsed.items[k].id)
            || Number(oldId.ratio) !== Number(parsed.items[k].ratio)) changedCache = true;
        dixyIds[k] = { id: parsed.items[k].id, ratio: parsed.items[k].ratio, verified: 'cart-v1' };
      }
    }

    var linesRes = {};
    var opsLines = [];

    for (var i = 0; i < linesIn.length; i++) {
      var l = linesIn[i];
      var sku = String(l.sku || '');
      var known = dixyIds[sku];
      if (dixyVerifiedId(known)) {
        opsLines.push(l);
        continue;
      }
      // Поиск на карточке товара
      var urlStr = l.url || '';
      var canFetch = false;
      try {
        if (urlStr && typeof location !== 'undefined') {
          var uObj = new URL(urlStr, location.origin);
          if (uObj.origin === location.origin && dixyCardUrl(uObj.href, sku, location.origin)) canFetch = true;
        }
      } catch (e) {}

      if (!canFetch) {
        linesRes[sku] = { ok: false, how: 'request', put: 0, q: 0, price: 0, gone: false, retry: false,
          why: 'адрес карточки Дикси не подтверждает артикул', calls: [] };
        continue;
      }

      await pace(pauseMs, burst);
      var cardRes = await httpReq('GET', urlStr);
      var cCalls = [formatCall('GET', urlStr, cardRes)];
      if (cardRes.status === 0) return makeFail('net', 0, 'Дикси: обрыв сети', lastCart);

      if (cardRes.status < 200 || cardRes.status >= 300
          || !cardRes.url || !dixyCardUrl(cardRes.url, sku, location.origin)) {
        linesRes[sku] = {
          ok: false, how: 'request', put: 0, q: 0, price: 0, gone: false, retry: false,
          why: 'карточка Дикси не подтвердила товар (' + cardRes.status + ')', calls: cCalls
        };
        continue;
      }

      var detail = dixyCard(cardRes.text, sku, location.origin);
      if (!detail) {
        // retry:false: автоматические касания не должны выбирать рекомендацию с
        // неподтверждённой страницы. Не записываем пару и не меняем корзину.
        linesRes[sku] = { ok: false, how: 'request', put: 0, q: 0, price: 0, gone: false, retry: false,
          why: 'карточка Дикси не подтвердила артикул', calls: cCalls };
        continue;
      }
      var numId = detail.id;
      var numRatio = detail.ratio;
      var stock = detail.stock;
      if (stock === 0) {
        linesRes[sku] = {
          ok: false,
          how: 'request',
          put: 0,
          q: 0,
          price: 0,
          gone: true,
          retry: false,
          why: 'нет в наличии у сети',
          calls: cCalls
        };
      } else {
        dixyIds[sku] = { id: numId, ratio: numRatio, verified: 'detail-v1' };
        changedCache = true;
        opsLines.push(l);
      }
    }

    if (changedCache && typeof localStorage !== 'undefined') {
      try {
        localStorage['kz.dixy.ids'] = JSON.stringify(dixyIds);
      } catch (e) {}
    }

    var plan = ops(lastCart, opsLines, ownAt(input, lastCart), input.want, input.drop);
    // По памяти писать нечего — и сверить её не с чем: читаем, как раньше.
    if (memo && !plan.set.length && !plan.drops.length) {
      delete input._cartBefore;
      proofState.usedMemo = false;
      return reread();
    }
    // add прибавляет к корзине, а не задаёт количество: товар мог появиться после кэша.
    // До такой записи нужна свежая корзина, иначе можно положить лишнюю упаковку покупателю.
    if (memo && plan.set.some(function (op) { return op.from === 0; })) {
      delete input._cartBefore;
      proofState.usedMemo = false;
      return reread();
    }
    // Что эта сборка сама пробовала положить или снять: отказ сети по такой позиции — не расхождение с памятью.
    var tried = {}, accepted = {}, uncertainWrite = false, writeProofs = {};

    // Успех HTTP и изменение корзины сами по себе не доказывают, что товар положило приложение.
    // Для учёта своего нужен ответ именно этой записи с идентификатором товара и количеством.
    function provedQuantity(response, sku, id, ratio, before, target) {
      if (!response || response.status < 200 || response.status >= 300 || !response.json) return null;
      function hasError(value) {
        return value != null && value !== false && value !== 0 && value !== ''
          && !(Array.isArray(value) && value.length === 0);
      }
      function denied(value) {
        var hasStatus = Object.prototype.hasOwnProperty.call(value, 'status');
        var status = value.status;
        var statusOk = !hasStatus || (typeof status === 'number' && Number.isInteger(status) && status >= 200 && status < 300)
          || (typeof status === 'string' && /^(?:ok|success|2\d\d)$/i.test(status.trim()));
        return (Object.prototype.hasOwnProperty.call(value, 'success') && value.success !== true)
          || (Object.prototype.hasOwnProperty.call(value, 'ok') && value.ok !== true)
          || hasError(value.error) || hasError(value.errors) || !statusOk;
      }
      var body = response.json;
      if (denied(body) || !Array.isArray(body.changedProducts) || body.changedProducts.length !== 1) return null;
      var row = body.changedProducts[0];
      if (!row || typeof row !== 'object' || denied(row) || row.unavailability != null) return null;
      if (Object.prototype.hasOwnProperty.call(row, 'canBuy') && row.canBuy !== true) return null;
      if (Object.prototype.hasOwnProperty.call(row, 'bs-limit') && row['bs-limit'] !== false
          && row['bs-limit'] !== 0 && row['bs-limit'] !== '0'
          && !(typeof row['bs-limit'] === 'string' && row['bs-limit'].trim().toLowerCase() === 'false')) return null;
      var hasId = Object.prototype.hasOwnProperty.call(row, 'id');
      var hasSku = Object.prototype.hasOwnProperty.call(row, 'xml_id');
      if (!hasId && !hasSku) return null;
      if (hasId && (row.id == null || String(row.id).trim() !== String(id))) return null;
      if (hasSku && (row.xml_id == null || String(row.xml_id).trim().toUpperCase() !== String(sku).trim().toUpperCase())) return null;
      if (row.sku != null && String(row.sku).trim().toUpperCase() !== String(sku).trim().toUpperCase()) return null;
      if (row.quantity == null || (typeof row.quantity !== 'number' && typeof row.quantity !== 'string')) return null;
      var raw = String(row.quantity).trim();
      if (!/^\d+(?:\.\d+)?$/.test(raw)) return null;
      var packs = Number(raw) / ratio, count = Math.round(packs);
      if (!Number.isSafeInteger(count) || Math.abs(packs - count) > 1e-6 || count < before || count > target) return null;
      return count;
    }
    function contradictsProof(response, proof, sku) {
      var body = response && response.json;
      if (!body || !Object.prototype.hasOwnProperty.call(body, 'changedProducts')) return false;
      if (!Array.isArray(body.changedProducts)) return true;
      if (!body.changedProducts.length) return false;
      if (body.changedProducts.length !== 1) return true;
      var row = body.changedProducts[0];
      if (!row || typeof row !== 'object') return true;
      if (Object.prototype.hasOwnProperty.call(row, 'id')
          && (row.id == null || String(row.id).trim() !== proof.id)) return true;
      if (Object.prototype.hasOwnProperty.call(row, 'xml_id')
          && (row.xml_id == null || String(row.xml_id).trim().toUpperCase() !== String(sku).trim().toUpperCase())) return true;
      if (row.sku != null && String(row.sku).trim().toUpperCase() !== String(sku).trim().toUpperCase()) return true;
      if (Object.prototype.hasOwnProperty.call(row, 'ratio') && Number(row.ratio) !== Number(proof.ratio)) return true;
      if (Object.prototype.hasOwnProperty.call(row, 'canBuy') && row.canBuy !== true) return true;
      if (Object.prototype.hasOwnProperty.call(row, 'quantity')) {
        if (row.quantity == null || !/^\d+(?:\.\d+)?$/.test(String(row.quantity).trim())) return true;
        if (Math.abs(Number(row.quantity) / proof.ratio - proof.after) > 1e-6) return true;
      }
      return false;
    }

    // Kept позиции
    for (var ki = 0; ki < plan.kept.length; ki++) {
      var keptSku = plan.kept[ki];
      var pIt = parsed.items && parsed.items[keptSku];
      var isGone = pIt ? pIt.gone : false;
      linesRes[keptSku] = {
        ok: !isGone,
        how: 'kept',
        put: 0,
        q: lastCart[keptSku] || 0,
        price: pIt ? pIt.price : 0,
        gone: isGone,
        retry: false,
        why: isGone ? 'нет в наличии у сети' : '',
        calls: []
      };
    }

    // Выполнение set
    for (var si = 0; si < plan.set.length; si++) {
      var op = plan.set[si];
      var sSku = op.sku;
      var from = op.from;
      var to = op.to;
      tried[sSku] = true;
      var info = dixyIds[sSku];
      if (!info) {
        linesRes[sSku] = { retry: true };
        continue;
      }
      var nid = info.id;
      var ratio = info.ratio || 1;
      var calls = [];
      await pace(pauseMs, burst);

      if (to === 0) {
        var rRes = await httpReq('POST', '/ajax/ajax.php', null, dixyFormData('remove', 0, nid));
        calls.push(formatCall('POST', '/ajax/ajax.php remove', rRes));
        if (rRes.status === 0) return makeFail('net', 0, 'Дикси: обрыв сети', lastCart);
        var rAddress = writeNeedsStore(rRes);
        if (rAddress) return rAddress;
        if (rRes.status >= 400) {
          linesRes[sSku] = { ok: false, how: 'request', put: 0, q: from, price: 0, gone: false, retry: false, why: 'сеть ответила ' + rRes.status + ': ' + rRes.text.slice(0, 80), calls: calls };
          continue;
        }
        linesRes[sSku] = { ok: true, how: 'request', put: 0, q: 0, price: 0, gone: false, retry: false, why: '', calls: calls };
      } else if (from === 0) {
        var addRes = await httpReq('POST', '/ajax/ajax.php', null, dixyFormData('add', 1, nid));
        calls.push(formatCall('POST', '/ajax/ajax.php add', addRes));
        if (addRes.status === 0) return makeFail('net', 0, 'Дикси: обрыв сети', lastCart);
        var addAddress = writeNeedsStore(addRes);
        if (addAddress) return addAddress;
        if (addRes.status >= 400) {
          linesRes[sSku] = { ok: false, how: 'request', put: 0, q: 0, price: 0, gone: false, retry: false, why: 'сеть ответила ' + addRes.status + ': ' + addRes.text.slice(0, 80), calls: calls };
          continue;
        }
        var lastWriteRes = addRes;
        var addProof = !proofState.usedMemo ? provedQuantity(addRes, sSku, nid, ratio, from, to) : null;
        if (addProof === from + 1) writeProofs[sSku] = { before: from, after: addProof, id: String(nid), ratio: ratio };
        // Шли по памяти, а после add сеть показала больше, чем просили: товар уже лежал (память отстала),
        // и add лёг сверху — ставим число целиком.
        var added = addRes.json && addRes.json.changedProducts && addRes.json.changedProducts[0];
        if (to > 1 || (memo && added && (parseFloat(added.quantity) || 0) > to * ratio)) {
          await pace(pauseMs, burst);
          var upRes = await httpReq('POST', '/ajax/ajax.php', null, dixyFormData('update', to * ratio, nid));
          calls.push(formatCall('POST', '/ajax/ajax.php update', upRes));
          if (upRes.status === 0) return makeFail('net', 0, 'Дикси: обрыв сети', lastCart);
          var upAddress = writeNeedsStore(upRes);
          if (upAddress) return upAddress;
          if (upRes.status >= 400) {
            if (writeProofs[sSku] && contradictsProof(upRes, writeProofs[sSku], sSku)) delete writeProofs[sSku];
            linesRes[sSku] = { ok: false, how: 'request', put: 1, q: 1, price: 0, gone: false, retry: false, why: 'сеть ответила ' + upRes.status + ': ' + upRes.text.slice(0, 80), calls: calls };
            continue;
          }
          if (writeProofs[sSku]) {
            var upProof = provedQuantity(upRes, sSku, nid, ratio, from, to);
            if (upProof === null || upProof < writeProofs[sSku].after) delete writeProofs[sSku];
            else writeProofs[sSku].after = upProof;
          }
          lastWriteRes = upRes;
        }
        var cp = lastWriteRes.json && lastWriteRes.json.changedProducts && lastWriteRes.json.changedProducts[0];
        accepted[sSku] = { from: from };
        var cpQty = cp ? (parseFloat(cp.quantity) || 0) : 0;
        var cpAmt = cp ? (parseFloat(cp.amount) || 0) : 0;
        var bsLimit = cp && cp['bs-limit'] === true;
        if (!cp || cp.quantity == null || String(cp.quantity).trim() === ''
            || !Number.isFinite(Number(cp.quantity)) || bsLimit || cpQty < to * ratio) uncertainWrite = true;
        if (bsLimit || cpQty < to * ratio) {
          var gave = Math.round(cpQty / ratio);
          var inStock = Math.round(cpAmt / ratio);
          linesRes[sSku] = {
            ok: false,
            how: 'request',
            put: Math.max(0, gave - from),
            q: gave,
            price: 0,
            gone: false,
            retry: false,
            why: 'сеть дала ' + gave + ' из ' + to + ': в наличии ' + inStock,
            calls: calls
          };
        } else {
          linesRes[sSku] = {
            ok: true,
            how: 'request',
            put: to - from,
            q: to,
            price: 0,
            gone: false,
            retry: false,
            why: '',
            calls: calls
          };
        }
      } else {
        var uRes = await httpReq('POST', '/ajax/ajax.php', null, dixyFormData('update', to * ratio, nid));
        calls.push(formatCall('POST', '/ajax/ajax.php update', uRes));
        if (uRes.status === 0) return makeFail('net', 0, 'Дикси: обрыв сети', lastCart);
        var uAddress = writeNeedsStore(uRes);
        if (uAddress) return uAddress;
        if (uRes.status >= 400) {
          linesRes[sSku] = { ok: false, how: 'request', put: 0, q: from, price: 0, gone: false, retry: false, why: 'сеть ответила ' + uRes.status + ': ' + uRes.text.slice(0, 80), calls: calls };
          continue;
        }
        var updateProof = !proofState.usedMemo ? provedQuantity(uRes, sSku, nid, ratio, from, to) : null;
        if (updateProof !== null && updateProof > from) {
          writeProofs[sSku] = { before: from, after: updateProof, id: String(nid), ratio: ratio };
        }
        var cp2 = uRes.json && uRes.json.changedProducts && uRes.json.changedProducts[0];
        accepted[sSku] = { from: from };
        var cpQty2 = cp2 ? (parseFloat(cp2.quantity) || 0) : 0;
        var cpAmt2 = cp2 ? (parseFloat(cp2.amount) || 0) : 0;
        var bsLimit2 = cp2 && cp2['bs-limit'] === true;
        if (!cp2 || cp2.quantity == null || String(cp2.quantity).trim() === ''
            || !Number.isFinite(Number(cp2.quantity)) || bsLimit2 || cpQty2 < to * ratio) uncertainWrite = true;
        if (bsLimit2 || cpQty2 < to * ratio) {
          var gave2 = Math.round(cpQty2 / ratio);
          var inStock2 = Math.round(cpAmt2 / ratio);
          linesRes[sSku] = {
            ok: false,
            how: 'request',
            put: Math.max(0, gave2 - from),
            q: gave2,
            price: 0,
            gone: false,
            retry: false,
            why: 'сеть дала ' + gave2 + ' из ' + to + ': в наличии ' + inStock2,
            calls: calls
          };
        } else {
          linesRes[sSku] = {
            ok: true,
            how: 'request',
            put: to - from,
            q: to,
            price: 0,
            gone: false,
            retry: false,
            why: '',
            calls: calls
          };
        }
      }
    }

    // Выполнение drops для Дикси
    var dropped = 0;
    var droppedTo = {};      // сколько осталось после снятия, которое сеть приняла: для корзины расчётом (1.46)
    for (var di = 0; di < plan.drops.length; di++) {
      var dOp = plan.drops[di];
      var dSku = dOp.sku;
      var dFrom = dOp.from;
      var dTo = dOp.to;
      tried[dSku] = true;
      var dInfo = dixyIds[dSku];
      if (!dixyVerifiedId(dInfo)) continue;
      var dNid = dInfo.id;
      var dRatio = dInfo.ratio || 1;
      await pace(pauseMs, burst);

      if (dTo === 0) {
        var drRes = await httpReq('POST', '/ajax/ajax.php', null, dixyFormData('remove', 0, dNid));
        if (drRes.status === 0) return makeFail('net', 0, 'Дикси: обрыв сети', lastCart);
        var drAddress = writeNeedsStore(drRes);
        if (drAddress) return drAddress;
        if (drRes.status < 400) { dropped += (dFrom - dTo); droppedTo[dSku] = dTo; }
      } else {
        var duRes = await httpReq('POST', '/ajax/ajax.php', null, dixyFormData('update', dTo * dRatio, dNid));
        if (duRes.status === 0) return makeFail('net', 0, 'Дикси: обрыв сети', lastCart);
        var duAddress = writeNeedsStore(duRes);
        if (duAddress) return duAddress;
        if (duRes.status < 400) { dropped += (dFrom - dTo); droppedTo[dSku] = dTo; }
      }
    }

    Object.keys(linesRes).forEach(function (sku) { linesRes[sku].confirmedPut = 0; });

    // Сборку догнала следующая правка (1.46): итог этой корзины уже никому не нужен, а запрос за ним занял
    // бы место в темпе у записи следующей. Замер 13.11.2026 с телефона: 11 удалений подряд, раз в секунду —
    // каждая сборка тратила запрос на итог, очередь росла, и отчёт пришёл через 6,2 с после последнего
    // касания. Вместо чтения оставляем корзину расчётом: что лежало плюс записи, которые сеть приняла.
    // Следующая сборка пишет по ней и сверяется чтением после своих записей, как любая сборка по памяти.
    if ((plan.set.length || plan.drops.length) && newer(input) && !uncertainWrite) {
      var willCart = {};
      var willItems = {};
      for (var wSku in lastCart) willCart[wSku] = lastCart[wSku];
      for (var tSku in tried) {
        var wrote = linesRes[tSku];
        if (wrote && wrote.how === 'request' && !wrote.retry) willCart[tSku] = wrote.q;
      }
      for (var oSku in droppedTo) willCart[oSku] = droppedTo[oSku];
      for (var cSku in willCart) {
        if (!(willCart[cSku] > 0)) { delete willCart[cSku]; continue; }
        var had = parsed.items && parsed.items[cSku];
        var known = dixyIds[cSku] || {};
        willItems[cSku] = {
          sku: cSku, id: had ? had.id : known.id, q: willCart[cSku], price: had ? had.price : 0,
          gone: had ? had.gone : false, ratio: had ? had.ratio : (known.ratio || 1)
        };
      }
      try {
        localStorage[DIXY_CART] = JSON.stringify({
          at: Date.now(), parsed: { cart: willCart, items: willItems, total: null, reckoned: true }
        });
      } catch (e) { }
      return { ok: true, stale: true, ms: Date.now() - tStart, lines: linesRes, cart: willCart, dropped: dropped, total: null };
    }

    // Финальное чтение корзины и итога — только если что-то меняли: иначе итог дало первое чтение.
    var finRes = { status: 0, json: null };
    if (plan.set.length || plan.drops.length) {
      await pace(pauseMs, burst);
      finRes = await httpReq('POST', '/ajax/ajax.php', null, dixyFormData('calculateDiscounts', 0, 0));
      var finAddress = writeNeedsStore(finRes);
      if (finAddress) return finAddress;
    }
    // Корзина из ответа сети, после которого эта сборка ничего не писала: её и запомним.
    var seen = (!memo && !plan.set.length && !plan.drops.length) ? parsed : null;
    if (finRes.status && finRes.status < 400 && finRes.json) {
      var finParsed = dixyParse(finRes.json);
      if (finParsed) {
        seen = finParsed;
        lastCart = finParsed.cart;
        lastTotal = finParsed.total;
        for (var skuKey in linesRes) {
          if (!Object.prototype.hasOwnProperty.call(linesRes, skuKey)) continue;
          var itInfo = finParsed.items && finParsed.items[skuKey];
          if (tried[skuKey]) linesRes[skuKey].q = finParsed.cart[skuKey] || 0;
          if (itInfo) {
            linesRes[skuKey].price = itInfo.price;
            if (itInfo.gone) {
              linesRes[skuKey].gone = true;
              linesRes[skuKey].ok = false;
              linesRes[skuKey].why = 'нет в наличии у сети';
            }
          }
        }
      }
    }
    if (memo) {
      // Шли по памяти. Чтение после записи не вышло — итог неизвестен; вышло, а по нему осталась работа,
      // за которую эта сборка не бралась, — память разошлась с сетью. В обоих случаях заново, с чтением.
      if (!seen) return reread();
      var left = ops(lastCart, opsLines, ownAt(input, lastCart), input.want, input.drop);
      var rest = left.set.concat(left.drops);
      for (var li = 0; li < rest.length; li++) {
        if (!tried[rest[li].sku]) return reread();
      }
    }
    // Успех update/remove означает только приём запроса. Для отчёта нужна сама
    // корзина после записи, иначе нельзя ни обещать сборку, ни повторять add.
    if (!seen && (plan.set.length || plan.drops.length)) {
      try { delete localStorage[DIXY_CART]; } catch (e) { }
      return makeFail('verify', finRes.status, 'Дикси не подтвердил состав корзины. Проверьте её в магазине.', lastCart);
    }
    for (var drop of plan.drops) {
      if ((lastCart[drop.sku] || 0) !== drop.to) {
        try { delete localStorage[DIXY_CART]; } catch (e) { }
        return makeFail('verify', finRes.status, 'Дикси не подтвердил изменение количества. Проверьте корзину в магазине.', lastCart);
      }
    }
    Object.keys(writeProofs).forEach(function (sku) {
      var proof = writeProofs[sku], finalItem = seen && seen.items && seen.items[sku], line = linesRes[sku];
      if (!line || !finalItem || finalItem.gone || String(finalItem.id) !== proof.id
          || Number(finalItem.ratio) !== Number(proof.ratio) || finalItem.q !== proof.after) return;
      line.confirmedPut = Math.max(0, proof.after - proof.before);
    });
    var identityMismatch = false;
    for (var wantedLine of opsLines) {
      var result = linesRes[wantedLine.sku];
      if (!result || (!result.ok && !accepted[wantedLine.sku])) continue;
      result.q = lastCart[wantedLine.sku] || 0;
      var expected = Number(wantedLine.target == null ? 1 : wantedLine.target);
      var finalItem = seen && seen.items && seen.items[wantedLine.sku];
      var knownItem = dixyIds[wantedLine.sku];
      if (accepted[wantedLine.sku]) result.put = Math.max(0, result.q - accepted[wantedLine.sku].from);
      if (finalItem && knownItem && String(finalItem.id) !== String(knownItem.id)) {
        identityMismatch = true;
        result.ok = false;
        result.put = 0;
        result.why = 'Дикси не подтвердил артикул товара. Проверьте корзину в магазине.';
      } else if (finalItem && finalItem.gone) {
        result.ok = false;
        result.why = 'нет в наличии у сети';
      } else if (result.q !== expected) {
        result.ok = false;
        result.why = 'В корзине ' + result.q + ' шт., нужно ' + expected;
      } else if (accepted[wantedLine.sku] && finalItem) {
        // Ответ на add/update может не содержать changedProducts. Подтверждает его только итоговая корзина.
        result.ok = true;
        result.why = '';
      }
    }
    if (seen && !identityMismatch) {
      try {
        localStorage[DIXY_CART] = JSON.stringify({ at: Date.now(), parsed: seen });
      } catch (e) { }
    } else if (identityMismatch) {
      try { delete localStorage[DIXY_CART]; } catch (e) { }
    }

    return {
      ok: true,
      ms: Date.now() - tStart,
      lines: linesRes,
      cart: lastCart,
      dropped: dropped,
      total: lastTotal,
      meta: (seen && seen.meta) || {}
    };
  }

  // --- Адаптер Магнита (APK 1.26, с 1.28 без образца запроса) ---
  // Протокол — из кода сайта magnit.ru (09.11.2026) и замеров на эмуляторе 18.10 и 10.11.2026:
  // GET /webgate/v1/carts/lite — корзина (items[]: goodId, offerId, qnty);
  // PUT того же адреса {items:[{goodId, offerId, qnty}]} СТАВИТ число названным позициям,
  // прочие не трогает, в ответе корзина целиком (app/phonecart.py, QTY_SETS и FULL_CART);
  // DELETE того же адреса очищает корзину ЦЕЛИКОМ — его не зовём никогда.
  // GET /webgate/v1/checkout/preview — итог заказа. Расчёт сам правит корзину: чего в магазине нет,
  // получает qnty 0 (строка остаётся), ограниченное урезается до остатка (замер 13.11.2026).
  // Вход живёт в куке mg_at минуты три, сайт на 401 зовёт POST /_auth/refresh и повторяет.
  // Заголовки сайт собирает из своих кук, и мы так же: магазин — shopCode, устройство — mg_udi,
  // x-service — по типу магазина (x_shop_type), x-delivery-type — по nmg_dt. x-permissions-jwt
  // просит сеть приложить вход: без входа она отвечает 401, а не кладёт в корзину гостя.
  var MAGNIT_CART = '/webgate/v1/carts/lite';
  var MAGNIT_SERVICE = {
    MM: 'express', MM_MINI: 'express', MC: 'express', DARKSTORE: 'express', ZARYAD: 'express',
    GM: 'dostavka', MO: 'dostavka', ME: 'dostavka', DG: 'cosmetic', DG_DARKSTORE: 'cosmetic_darkstore'
  };
  var MAGNIT_DELIVERY = { DELIVERY_TYPE_PICKUP: 'pickup', DELIVERY_TYPE_DELIVERY: 'delivery' };
  var MAGNIT_PREVIEW = '/webgate/v1/checkout/preview';
  var MAGNIT_OUT = /unavailable|out_?of_?stock|not_?available|sold_?out/i;

  // Гостевая главная показывает «Карта Магнит Плюс» ещё до появления кнопки входа.
  // Единственное подтверждение здесь — положительный ответ самого магазина.
  function magnitLoginState(manual, hasForm) {
    if (hasForm) {
      delete window.__kzMagnitLogin;
      return 'form';
    }
    if (location.origin !== 'https://magnit.ru') return 'unconfirmed';
    var pauseKey = 'kz.magnit.loginRetryAfter';
    try { if (Number(localStorage[pauseKey]) > Date.now()) return 'limited'; } catch (e) { }
    var previous = window.__kzMagnitLogin;
    if (previous && Date.now() < previous.until) {
      if (!manual || previous.state === 'loading' || previous.state === 'limited') return previous.state;
    }

    // Поздний ответ после появления формы изменяет только прежний объект проверки.
    var check = window.__kzMagnitLogin = { state: 'loading', until: Date.now() + 10000 };
    var controller = typeof AbortController === 'function' ? new AbortController() : null;
    var timer = controller && setTimeout(function () { controller.abort(); }, 8000);
    function finish(state, ms) {
      if (timer) clearTimeout(timer);
      check.state = state;
      check.until = Date.now() + ms;
    }
    var options = {
      method: 'POST', credentials: 'include', body: '{}',
      headers: { 'x-magnit-bff': '1', 'content-type': 'application/json' }
    };
    if (controller) options.signal = controller.signal;
    fetch('/_auth/refresh', options).then(function (response) {
      if (response.status === 401) return finish('out', 30000);
      if (!response.ok) {
        var retryAt = retryAfterTime(response.headers && response.headers.get('Retry-After'));
        if (response.status === 403 || response.status === 429 || retryAt) {
          var until = retryAt || Date.now() + 90000;
          try { localStorage[pauseKey] = String(Math.max(until, Number(localStorage[pauseKey]) || 0)); } catch (e) { }
          return finish('limited', until - Date.now());
        }
        return finish('unconfirmed', 30000);
      }
      return response.json().then(function (info) {
        if (info && info.authorized === true) finish('in', 4000);
        else finish('out', 30000);
      });
    }).catch(function () { finish('unconfirmed', 30000); });
    return 'loading';
  }

  /**
   * Корзина Магнита из ответа carts/lite (чтение и запись отдают её целиком). Весовой товар
   * лежит долями (0,4 кг) — такие артикулы в frac: упаковками их не поставить.
   */
  function magnitParse(json) {
    if (!json || !Array.isArray(json.items)) return null;
    var cart = {};
    var frac = {};
    for (var i = 0; i < json.items.length; i++) {
      var it = json.items[i];
      var id = it && (it.goodId != null ? it.goodId : it.offerId);
      if (id == null || id === '') continue;
      var sku = String(id);
      var q = parseFloat(it.qnty) || 0;
      if (q !== Math.round(q)) frac[sku] = true;
      cart[sku] = (cart[sku] || 0) + (q > 0 ? Math.max(1, Math.round(q)) : 0);
    }
    return { cart: cart, frac: frac };
  }

  /**
   * Итог и наличие из оформления Магнита (checkout/preview сверен со страницей корзины
   * 17.10.2026, app/phonecart.py API_TOTALS). Суммы в копейках; доставка — строки
   * summary.prices с «доставк» в названии, остальное сверх товаров телефон покажет сборкой.
   * Позиции, которых нет в магазине, лежат под ключами вроде unavailableItems или с available: false.
   * shortcut: цен позиций не берём — prices.totalFinalPrice строки не сверен (за строку или
   * за штуку); цены Магнита серверу и так даёт каталог.
   */
  function magnitPreview(json, skus) {
    var s = json && json.summary;
    if (!s || typeof s.totalFinalPrice !== 'number') return null;
    var delivery = 0;
    var serviceFee = 0;
    var rows = [].concat(s.prices || [], s.additionalPrices || []);
    for (var i = 0; i < rows.length; i++) {
      var r = rows[i];
      if (!r || typeof r.value !== 'number') continue;
      var rt = String(r.title || '');
      if (/доставк/i.test(rt)) delivery += r.value;
      else if (/(сборк|упаковк|сервис)/i.test(rt)) serviceFee += r.value;
    }
    var meta = {};
    if (serviceFee > 0) meta.service = serviceFee / 100;
    var minM = s.minOrderPrice != null ? s.minOrderPrice : (s.minimalOrderPrice != null ? s.minimalOrderPrice : s.minOrderAmount);
    if (typeof minM === 'number' && minM > 0) meta.min_order = minM / 100;
    var freeM = s.freeDeliveryPrice != null ? s.freeDeliveryPrice : s.freeDeliveryThreshold;
    if (typeof freeM === 'number' && freeM > 0) meta.free_delivery_from = freeM / 100;
    if (typeof s.bonusesAvailable === 'number' && s.bonusesAvailable >= 0) meta.points = s.bonusesAvailable;
    var base = parseFloat(s.totalBasePrice) || 0;
    var goods = parseFloat(s.itemsTotalSalePrice) || 0;
    var gone = {};
    (function walk(o, under, d) {
      if (!o || typeof o !== 'object' || d > 8) return;
      var id = o.goodId != null ? o.goodId : o.offerId;
      if (id != null && skus[String(id)] && o.available === false) gone[String(id)] = true;
      for (var k in o) {
        if (!Object.prototype.hasOwnProperty.call(o, k)) continue;
        var v = o[k];
        if (under && (typeof v === 'string' || typeof v === 'number') && skus[String(v)]) gone[String(v)] = true;
        else if (v && typeof v === 'object') walk(v, under || MAGNIT_OUT.test(k), d + 1);
      }
    })(json, false, 0);
    return {
      total: {
        amount: s.totalFinalPrice / 100,
        goods: goods / 100,
        base: base / 100,
        discount: Math.max(0, base - goods) / 100,
        delivery: delivery / 100,
        count: parseInt(s.itemsCount, 10) || 0,
        path: MAGNIT_PREVIEW
      },
      meta: meta,
      gone: gone
    };
  }

  async function runMagnit(input, linesIn, pauseMs, burst, tStart, makeFail) {
    // Куки в кавычках JSON: shopCode=%22992301%22 (замер 20.09.2026, app/shopbrowser/point.py).
    function cookieText(name) {
      var v = getCookie(name);
      return v ? decodeURIComponent(v).replace(/^"|"$/g, '') : '';
    }
    var shop = cookieText('shopCode');
    var kind = cookieText('x_shop_type');
    var how = cookieText('nmg_dt');
    // С 1.39 наряд несёт точку, по которой приложение считает цены (place): магазин у адреса человека,
    // его формат и доставку. Сайт без неё определяет город сам и может поставить самовывоз. Переносим
    // точку теми же тремя куками, что пишет сайт (app/shopbrowser/point.py), когда магазин сайта не у
    // адреса человека (нет в near) или выбран самовывоз там, где приложение считает доставку.
    var place = input.place && input.place.shop && input.place.type ? input.place : null;
    // С 1.55: где считаем доставку, свой выбор человека принимаем только из магазинов, которые её отдают (deliver).
    // У адреса владельца из 15 магазинов Магнита доставка у одного склада, остальные — самовывоз: кука сайта с
    // «Магнитом у дома» и доставкой экспрессом не является. Перечня нет (старый наряд) — как раньше, любой из near.
    var okShops = place ? ((place.delivery && place.deliver && place.deliver.length ? place.deliver : place.near) || []) : [];
    if (place && (!kind || !MAGNIT_DELIVERY[how] || okShops.indexOf(shop) < 0
                  || (place.delivery && how !== 'DELIVERY_TYPE_DELIVERY'))) {
      shop = String(place.shop);
      kind = String(place.type);
      how = place.delivery ? 'DELIVERY_TYPE_DELIVERY' : 'DELIVERY_TYPE_PICKUP';
      var till = '; path=/; expires=' + new Date(Date.now() + 365 * 864e5).toUTCString();
      document.cookie = 'shopCode=%22' + encodeURIComponent(shop) + '%22' + till;
      document.cookie = 'x_shop_type=' + encodeURIComponent(kind) + till;
      document.cookie = 'nmg_dt=' + how + till;
    }
    var delivery = MAGNIT_DELIVERY[how];
    // Без магазина или способа получения сайт и сам не кладёт, а открывает их выбор: шаг человека.
    if (!shop || !kind || !delivery) {
      return makeFail('address', 0, 'Магнит: выберите магазин и доставку или самовывоз на сайте сети');
    }
    if (!MAGNIT_SERVICE[kind]) return makeFail('read', 0, 'Магнит: тип магазина ' + kind + ' приложению незнаком');
    var base = {
      'x-magnit-bff': '1', 'x-client-name': 'magnit', 'x-device-platform': 'Web', 'x-permissions-jwt': 'true',
      'x-store-code': shop, 'x-service': MAGNIT_SERVICE[kind], 'x-delivery-type': delivery
    };
    var udi = cookieText('mg_udi');
    if (udi) base['x-device-id'] = udi;

    function headers(hasBody) {
      var h = {};
      for (var k in base) h[k] = base[k];
      if (hasBody) h['content-type'] = 'application/json';
      return h;
    }

    // Запрос с одним обновлением входа на 401 за сборку, как делает сам сайт.
    var refreshed = false;
    async function call(method, url, body) {
      await pace(pauseMs, burst);
      var res = await httpReq(method, url, headers(body != null), body);
      if (res.status === 401 && !refreshed) {
        refreshed = true;
        await pace(pauseMs, burst);
        var rf = await httpReq('POST', '/_auth/refresh', { 'x-magnit-bff': '1', 'content-type': 'application/json' });
        if (rf.status >= 200 && rf.status < 300 && rf.json && rf.json.authorized === true) {
          await pace(pauseMs, burst);
          res = await httpReq(method, url, headers(body != null), body);
        }
      }
      return res;
    }

    var initRes = await call('GET', MAGNIT_CART);
    if (initRes.status === 401) return makeFail('auth', 401, 'Магнит: вход истёк — войдите в магазин заново');
    if (initRes.status === 0) return makeFail('net', 0, 'Магнит: обрыв сети');
    var parsed = initRes.status < 400 ? magnitParse(initRes.json) : null;
    if (!parsed) return makeFail('read', initRes.status, 'Магнит: корзина не читается');
    var lastCart = parsed.cart;

    var linesRes = {};
    var opsLines = [];
    for (var i = 0; i < linesIn.length; i++) {
      var s = String(linesIn[i].sku || '');
      // Весовой (лежит долями) — касаниями: запрос ставит число упаковок, а не вес.
      if (!/^\d+$/.test(s) || parsed.frac[s]) linesRes[s] = { retry: true };
      else opsLines.push(linesIn[i]);
    }
    var plan = ops(lastCart, opsLines, ownAt(input, lastCart), input.want, input.drop);
    for (var ki = 0; ki < plan.kept.length; ki++) {
      var kSku = plan.kept[ki];
      linesRes[kSku] = { ok: true, how: 'kept', put: 0, q: lastCart[kSku] || 0, price: 0, gone: false, retry: false, why: '', calls: [] };
    }

    // Позиции и своё лишнее — одним запросом; снятие до нуля — отдельным: что qnty 0
    // убирает строку, не замерено, и его отказ не должен сорвать остальное. Весовое
    // своё лишнее снимается только целиком: долю упаковками не поставить.
    var inSet = {};
    for (var si = 0; si < plan.set.length; si++) inSet[plan.set[si].sku] = true;
    var drops = plan.drops.filter(function (d) { return !inSet[d.sku] && !(parsed.frac[d.sku] && d.to > 0); });
    var zeroOps = drops.filter(function (d) { return d.to === 0; });
    var setOps = plan.set.concat(drops.filter(function (d) { return d.to > 0; }));

    function body(list) {
      return JSON.stringify({ items: list.map(function (op) { return { goodId: op.sku, offerId: op.sku, qnty: op.to }; }) });
    }

    // Один PUT на список; ответ — вся корзина, не разобрали его — перечитываем.
    async function put(list) {
      var r = await call('PUT', MAGNIT_CART, body(list));
      var res = { status: r.status, why: '', calls: [formatCall('PUT', MAGNIT_CART, r)] };
      if (r.status < 200 || r.status >= 300) {
        res.why = r.status ? 'сеть ответила ' + r.status + ': ' + errText(r) : 'обрыв сети';
        return res;
      }
      var p = magnitParse(r.json);
      if (!p) {
        var again = await call('GET', MAGNIT_CART);
        p = again.status >= 200 && again.status < 300 ? magnitParse(again.json) : null;
      }
      if (p) lastCart = p.cart;
      else res.why = 'ответ на запись не распознан';
      return res;
    }

    // Запись не принята — сеть не пускает или сменила запрос: дальше решает приложение
    // (касаниями после отчёта). По одной не перебираем: сайт сам шлёт корзину целиком.
    if (setOps.length) {
      var setRes = await put(setOps);
      if (setRes.why) {
        var stage = setRes.status === 401 ? 'auth' : (setRes.status ? 'write' : 'net');
        return makeFail(stage, setRes.status, 'Магнит: ' + setRes.why, lastCart);
      }
      for (var oi = 0; oi < plan.set.length; oi++) {
        var op = plan.set[oi];
        var q = lastCart[op.sku] || 0;
        var landed = q >= op.to;
        linesRes[op.sku] = {
          ok: landed, how: 'request', put: Math.max(0, q - op.from), q: q, price: 0, gone: false, retry: false,
          why: landed ? '' : (q > op.from ? 'сеть положила ' + q + ' из ' + op.to : 'сеть не положила'),
          calls: setRes.calls
        };
      }
    }
    if (zeroOps.length) await put(zeroOps);   // отказ снятия положенному не мешает
    var dropped = 0;
    for (var dj = 0; dj < drops.length; dj++) {
      dropped += Math.max(0, drops[dj].from - Math.max(drops[dj].to, lastCart[drops[dj].sku] || 0));
    }

    // Итог и наличие — из оформления; не ответило — без итога, позиции уже лежат.
    var total = null;
    var known = {};
    for (var ls in linesRes) known[ls] = true;
    for (var cs in lastCart) known[cs] = true;
    var prev = await call('GET', MAGNIT_PREVIEW);
    var prevOk = prev.status >= 200 && prev.status < 300;
    var pv = prevOk ? magnitPreview(prev.json, known) : null;
    if (pv) {
      total = pv.total;
      for (var gs in pv.gone) {
        var lr = linesRes[gs];
        if (lr && !lr.retry) {
          lr.ok = false;
          lr.gone = true;
          lr.why = 'нет в наличии у сети';
        }
      }
    }

    // Расчёт оформления сам правит корзину: позицию, которой в магазине нет, сеть оставляет строкой
    // с qnty 0, ограниченную урезает до остатка. Ответ на запись этого ещё не знает: 13.11.2026
    // отчёт был «легло 11 из 11» при четырёх нулях в корзине сети. Прибавляли — перечитываем
    // (после 20 с сборки уже нет: приложение ждёт адаптер 45 с, а запись к этому времени легла).
    // shortcut: лежавшее без прибавки не перечитываем — его пропажу покажет первое чтение следующей
    // сборки; число позиции есть и в ответе оформления (suborders[].items[].qnty), брать оттуда, если
    // четвёртый запрос станет мешать темпу.
    var after = plan.set.length && prevOk && Date.now() - tStart < 20000 ? await call('GET', MAGNIT_CART) : null;
    var left = after && after.status >= 200 && after.status < 300 ? magnitParse(after.json) : null;
    if (left) {
      lastCart = left.cart;
      // Ни одной позиции с количеством — не «всё раскупили», а пустой ответ или закрытый магазин:
      // позиции не легли, но наличие по такому ответу в базу не пишем.
      var filled = false;
      for (var lk in lastCart) if (lastCart[lk] > 0) filled = true;
      for (var ai = 0; ai < plan.set.length; ai++) {
        var was = plan.set[ai];
        var seen = linesRes[was.sku];
        var now = lastCart[was.sku] || 0;
        if (!seen || now >= was.to) continue;
        seen.q = now;
        seen.put = Math.max(0, now - was.from);
        if (!seen.ok) continue;   // причину уже назвали ответ на запись или оформление
        seen.ok = false;
        seen.gone = filled && now === 0;
        seen.why = !filled ? 'сеть обнулила корзину при расчёте заказа'
          : (now === 0 ? 'нет в наличии у сети' : 'сеть оставила ' + now + ' из ' + was.to);
        seen.calls = seen.calls.concat([formatCall('GET', MAGNIT_CART, after)]);
      }
    }

    return {
      ok: true,
      ms: Date.now() - tStart,
      lines: linesRes,
      cart: lastCart,
      dropped: dropped,
      total: total,
      meta: (pv && pv.meta) || {},
      // Сервис, формат, магазин и способ, по которым шли запросы (1.55): приложение пишет их в хронику.
      place: MAGNIT_SERVICE[kind] + '/' + kind + '/' + shop + '/' + delivery,
      tpl: false
    };
  }

  // --- METRO (APK 1.27) ---
  // Замер в эмуляторе 09.11.2026: корзина METRO — черновик заказа на supergraph.metro-cc.ru.
  // Сайт кладёт мутацией saveOrderDraft {products: [{article, quantity}]}: перечисленным ставит
  // число (0 убирает), остальные не трогает; читает запросом orderDraft. Заголовки — X-Config-Token
  // и x-store-id. Токен общий для всех посетителей (JWT до 2030 года), сайт пишет его в каждую свою
  // страницу; магазин — кука metroStoreId; вход — куки .metro-cc.ru. Без выбранного на сайте
  // самовывоза или доставки черновик не сохраняется (order_type_empty) — это шаг человека.
  var METRO_GRAPH = 'https://supergraph.metro-cc.ru/graphql';
  var METRO_TOKEN = 'kz.metro.token';
  var METRO_DRAFT = 'order_type basket { products { article quantity price } } out_of_stock { article } '
    + 'totals { total_amount products_price delivery_price products_count }';

  /**
   * Корзина, цены и итог из черновика METRO. Суммы в копейках: стейк за 1 339 ₽ — price 133900,
   * price — за штуку, products_price — товары (замер 09.11.2026). Весовое (доли) — в frac:
   * числом упаковок его не поставить.
   */
  function metroParse(draft) {
    if (!draft || typeof draft !== 'object') return null;
    var products = draft.basket && Array.isArray(draft.basket.products) ? draft.basket.products : [];
    var cart = {};
    var frac = {};
    var prices = {};
    for (var i = 0; i < products.length; i++) {
      var p = products[i];
      if (!p || p.article == null) continue;
      var sku = String(p.article);
      var q = parseFloat(p.quantity) || 0;
      if (q !== Math.round(q)) frac[sku] = true;
      cart[sku] = (cart[sku] || 0) + (q > 0 ? Math.max(1, Math.round(q)) : 0);
      if (typeof p.price === 'number' && p.price > 0) prices[sku] = p.price / 100;
    }
    var gone = {};
    var out = Array.isArray(draft.out_of_stock) ? draft.out_of_stock : [];
    for (var j = 0; j < out.length; j++) if (out[j] && out[j].article != null) gone[String(out[j].article)] = true;
    var t = draft.totals || {};
    var total = null;
    if (typeof t.total_amount === 'number') {
      total = { amount: t.total_amount / 100, goods: (parseFloat(t.products_price) || 0) / 100, base: 0, discount: 0,
                delivery: (parseFloat(t.delivery_price) || 0) / 100, count: parseInt(t.products_count, 10) || 0,
                path: '/graphql orderDraft' };
    }
    return { cart: cart, frac: frac, prices: prices, gone: gone, total: total, type: String(draft.order_type || '') };
  }

  /** Код и текст отказа supergraph: настоящая причина лежит во вложенном ответе магазина. */
  function metroError(json) {
    var e = json && Array.isArray(json.errors) ? json.errors[0] : null;
    if (!e) return null;
    var inner = e.extensions && Array.isArray(e.extensions.errors) ? e.extensions.errors[0] : null;
    return {
      code: String((inner && inner.extensions && inner.extensions.code) || (e.extensions && e.extensions.code) || ''),
      message: String((inner && inner.message) || e.message || '')
    };
  }

  /** Токен сайта: из памяти окна, а нет или истёк — из его страницы (404 — около 0,8 МБ, раз на годы). */
  async function metroToken() {
    var saved = null;
    try { saved = JSON.parse(localStorage.getItem(METRO_TOKEN) || 'null'); } catch (e) { saved = null; }
    if (saved && saved.t && saved.exp * 1000 > Date.now() + 86400000) return saved.t;
    var page = await httpReq('GET', '/kz-metro-config', null, null, true);
    var m = /marketplaceConfigToken:"(eyJ[\w-]+\.[\w-]+\.[\w-]+)"/.exec(page.text || '');
    if (!m) return '';
    var exp = 0;
    try { exp = JSON.parse(atob(m[1].split('.')[1].replace(/-/g, '+').replace(/_/g, '/'))).exp || 0; } catch (e) { exp = 0; }
    try {
      localStorage.setItem(METRO_TOKEN, JSON.stringify({ t: m[1], exp: exp || Date.now() / 1000 + 7 * 86400 }));
    } catch (e) {}
    return m[1];
  }

  async function runMetro(input, linesIn, pauseMs, burst, tStart, makeFail) {
    var store = getCookie('metroStoreId');
    if (!store) return makeFail('address', 0, 'METRO: на сайте сети не выбран магазин');
    var token = await metroToken();
    if (!token) return makeFail('read', 0, 'METRO: токен сайта не найден на его странице');

    async function gql(query, variables) {
      await pace(pauseMs, burst);
      return httpReq('POST', METRO_GRAPH, { 'content-type': 'application/json', 'x-config-token': token, 'x-store-id': store },
        JSON.stringify({ query: query, variables: variables || {} }), true);
    }
    function failOf(res, what) {
      var err = metroError(res.json);
      if (err && err.code === 'order_type_empty') {
        return makeFail('address', res.status, 'METRO: на сайте не выбран самовывоз или доставка');
      }
      if (!res.status) return makeFail('net', 0, 'METRO: обрыв сети');
      return makeFail(what, res.status, 'METRO: ' + (err ? err.message || err.code : 'сеть ответила ' + res.status));
    }

    var readRes = await gql('query kzOrderDraft { orderDraft { ' + METRO_DRAFT + ' } }');
    var data = readRes.json && readRes.json.data;
    if (readRes.status !== 200 || !data || metroError(readRes.json)) {
      // Сеть ответила отказом — токен могли отозвать: следующая сборка возьмёт новый со страницы.
      if (readRes.status) try { localStorage.removeItem(METRO_TOKEN); } catch (e) {}
      return failOf(readRes, 'read');
    }
    // Гостю без черновика сеть отвечает null — корзина пуста.
    var parsed = metroParse(data.orderDraft || {});
    var lastCart = parsed.cart;
    var gone = parsed.gone;
    var prices = parsed.prices;
    var total = parsed.total;

    var linesRes = {};
    var opsLines = [];
    for (var i = 0; i < linesIn.length; i++) {
      var s = String(linesIn[i].sku || '');
      if (!/^\d+$/.test(s) || parsed.frac[s]) linesRes[s] = { retry: true };
      else opsLines.push(linesIn[i]);
    }
    var plan = ops(lastCart, opsLines, ownAt(input, lastCart), input.want, input.drop);
    for (var ki = 0; ki < plan.kept.length; ki++) {
      var kSku = plan.kept[ki];
      linesRes[kSku] = { ok: !gone[kSku], how: 'kept', put: 0, q: lastCart[kSku] || 0, price: prices[kSku] || 0, gone: !!gone[kSku], retry: false,
                         why: gone[kSku] ? 'нет в наличии у сети' : '', calls: [] };
    }

    // Позиции и своё лишнее (до нуля тоже) — одним запросом: сайт так и пишет, число ставится.
    var inSet = {};
    for (var si = 0; si < plan.set.length; si++) inSet[plan.set[si].sku] = true;
    var drops = plan.drops.filter(function (d) { return !inSet[d.sku] && !(parsed.frac[d.sku] && d.to > 0); });
    var writeOps = plan.set.concat(drops);
    var calls = [];
    if (writeOps.length) {
      var w = await gql('mutation kzSave($input: OrderDraftInput) { saveOrderDraft(input: $input) { ' + METRO_DRAFT + ' } }',
        { input: { products: writeOps.map(function (op) { return { article: Number(op.sku), quantity: op.to }; }) } });
      calls.push(formatCall('POST', METRO_GRAPH, w) + ' saveOrderDraft');
      var saved = w.json && w.json.data && w.json.data.saveOrderDraft;
      if (w.status !== 200 || !saved || metroError(w.json)) return failOf(w, 'write');
      var after = metroParse(saved);
      lastCart = after.cart;
      gone = after.gone;
      prices = after.prices;
      total = after.total || total;
    }
    for (var oi = 0; oi < plan.set.length; oi++) {
      var op = plan.set[oi];
      var q = lastCart[op.sku] || 0;
      var landed = q >= op.to && !gone[op.sku];
      linesRes[op.sku] = {
        ok: landed, how: 'request', put: Math.max(0, q - op.from), q: q, price: prices[op.sku] || 0, gone: !!gone[op.sku], retry: false,
        why: landed ? '' : (gone[op.sku] ? 'нет в наличии у сети' : q > op.from ? 'сеть положила ' + q + ' из ' + op.to : 'сеть не положила'),
        calls: calls
      };
    }
    var dropped = 0;
    for (var dj = 0; dj < drops.length; dj++) {
      dropped += Math.max(0, drops[dj].from - Math.max(drops[dj].to, lastCart[drops[dj].sku] || 0));
    }
    return { ok: true, ms: Date.now() - tStart, lines: linesRes, cart: lastCart, dropped: dropped, total: total, tpl: false };
  }

  /**
   * Разбор ответа корзины Самоката (POST /v2/carts/get и PUT /v2/carts/<cartId>). Вид ответа снят с
   * гостевой корзины 11.11.2026. Суммы в копейках. Позиция: {productId, product: {uuid, slug, name,
   * prices, quantity — остаток витрины}, price — за штуку, totalPrice, totalDiscountAmount — к оплате,
   * type, quantity}; сборы — services[].totalPrice. Ключ позиции — слаг (наш артикул), без слага — uuid.
   * Сбор FLEXIBLE_DELIVERY — доплата до минимального заказа: в перечне она есть, а в totalPrice не входит,
   * пока человек её не включил (читаем с buyout: false). Замер под входом владельца 12.11.2026:
   * товары 399 ₽ + упаковка 39 ₽ = итог 438 ₽, доплата 181 ₽ стоит рядом.
   */
  function samokatParse(json) {
    if (!json || !json.cart) return null;
    var c = json.cart;
    var products = Array.isArray(c.products) ? c.products : [];
    var cart = {};
    var items = {};
    var count = 0;
    var goods = 0;
    var base = 0;

    for (var i = 0; i < products.length; i++) {
      var p = products[i];
      if (!p) continue;
      var pr = p.product || {};
      var uuid = p.productId || pr.uuid || '';
      var key = pr.slug || uuid;
      if (!key) continue;
      var q = parseInt(p.quantity, 10) || 0;
      var unit = p.price != null ? p.price : (pr.prices && pr.prices.current);
      cart[key] = q;
      items[key] = {
        uuid: uuid,
        q: q,
        price: (parseFloat(unit) || 0) / 100,
        gone: typeof pr.quantity === 'number' && pr.quantity <= 0,
        left: typeof pr.quantity === 'number' ? pr.quantity : null,
        name: pr.name || ''
      };
      count += q;
      var full = parseFloat(p.totalPrice) || 0;
      base += full;
      goods += p.totalDiscountAmount != null ? (parseFloat(p.totalDiscountAmount) || 0) : full;
    }

    var fees = 0;
    var packingFee = 0;
    var deliveryOnly = 0;
    var services = Array.isArray(c.services) ? c.services : [];
    for (var s = 0; s < services.length; s++) {
      var svc = services[s];
      if (!svc || svc.type === 'FLEXIBLE_DELIVERY') continue;
      var svcPrice = parseFloat(svc.totalPrice) || 0;
      fees += svcPrice;
      if (svc.type === 'PACKING' || /(сборк|упаковк|сервис)/i.test(String(svc.name || ''))) {
        packingFee += svcPrice;
      } else {
        deliveryOnly += svcPrice;
      }
    }
    var meta = {};
    if (packingFee > 0) {
      meta.service = packingFee / 100;
      meta.delivery = deliveryOnly / 100;
    }
    var minSam = c.minCartPrice != null ? c.minCartPrice : c.minOrderPrice;
    if (typeof minSam === 'number' && minSam > 0) meta.min_order = minSam / 100;

    var total = null;
    if (count > 0) {
      total = {
        amount: (parseFloat(c.totalPrice) || 0) / 100,
        goods: goods / 100,
        base: base / 100,
        discount: Math.max(0, base - goods) / 100,
        delivery: fees / 100,   // сборка, упаковка и доставка одной суммой для совместимости; раздельно — в meta
        count: count,
        path: '/v2/carts/get'
      };
    }

    return {
      cart: cart,
      items: items,
      total: total,
      meta: meta,
      cartId: c.cartId,
      version: c.version,
      promocode: c.promocode,
      raw: products
    };
  }

  // --- 1.10 Адаптер Самоката ---
  var SAMOKAT_API = 'https://api-web.samokat.ru';
  var SAMOKAT_SHOWCASE = 'kz.samokat.showcase';
  var SAMOKAT_SHOWCASE_MS = 3600 * 1000;
  var SAMOKAT_SESSION_MS = 5 * 60 * 1000;
  // Допускаем погрешность координат дома. Адрес из соседнего района нельзя выбирать автоматически.
  var SAMOKAT_NEAR_M = 200;

  /** Адрес, который человек выбрал в Самокате: кука SELECTED_ADDRESS_KEY — JSON сайта с lat и lon. */
  function samokatAddress() {
    try {
      var jar = typeof document !== 'undefined' ? String(document.cookie || '') : '';
      var m = jar.match(/(?:^|;\s*)SELECTED_ADDRESS_KEY=([^;]*)/);
      var a = m ? JSON.parse(decodeURIComponent(m[1])) : null;
      return a && a.lat && a.lon ? a : null;
    } catch (e) {
      return null;
    }
  }

  /** Метры между двумя точками {lat, lon}; на расстояниях города хватает плоской формулы. */
  function samokatApart(a, b) {
    var rad = Math.PI / 180;
    var dy = (a.lat - b.lat) * rad;
    var dx = (a.lon - b.lon) * rad * Math.cos((Number(a.lat) + Number(b.lat)) / 2 * rad);
    return 6371000 * Math.sqrt(dx * dx + dy * dy);
  }

  /**
   * Выбрать в Самокате адрес из профиля так, как это делает сайт: кука на год с его же перечнем полей
   * (бандл _app 2.88.1, модули 17423 и 19414), значение — как пишет js-cookie. Запросов сайт при этом не шлёт.
   */
  function samokatSelect(a) {
    var picked = {};
    ['id', 'region', 'city', 'settlement', 'street', 'place', 'livingArea', 'district', 'division', 'house', 'block']
      .forEach(function (k) { picked[k] = a[k]; });
    ['flat', 'entrance', 'intercom', 'floor', 'comment'].forEach(function (k) { picked[k] = a[k] == null ? '' : a[k]; });
    picked.lat = a.lat;
    picked.lon = a.lon;
    document.cookie = 'SELECTED_ADDRESS_KEY=' + encodeURIComponent(JSON.stringify(picked))
      .replace(/%(2[346BF]|3[AC-F]|40|5[BDE]|60|7[BCD])/g, decodeURIComponent)
      + '; path=/; expires=' + new Date(Date.now() + 365 * 864e5).toUTCString();
    return picked;
  }

  /** Корзина сети глазами наряда: артикул наряда — слаг, реже uuid; кладём оба ключа. */
  function samokatLive(parsed) {
    var live = {};
    for (var k in parsed.cart) {
      if (!Object.prototype.hasOwnProperty.call(parsed.cart, k)) continue;
      live[k] = parsed.cart[k];
      if (parsed.items[k].uuid) live[parsed.items[k].uuid] = parsed.cart[k];
    }
    return live;
  }

  /** Позиция корзины по артикулу наряда: по слагу, а нет — по uuid. */
  function samokatItem(parsed, sku) {
    if (parsed.items[sku]) return parsed.items[sku];
    for (var k in parsed.items) {
      if (parsed.items[k].uuid === sku) return parsed.items[k];
    }
    return null;
  }

  // Проверено на гостевой корзине 11.11.2026: запись проходит без заголовка x-creeper; на устаревшую
  // версию сеть отвечает 200 со status VERSION_MISMATCH и ничего не пишет. Под входом человека, с
  // набором, промокодом и баллами в корзине не проверено.
  async function runSamokat(input, linesIn, pauseMs, burst, tStart, makeFail) {
    var w = typeof window !== 'undefined' ? window : {};
    var calls = [];
    for (;;) {
      // 1. Сессия. Токен сайт даёт и гостю, а гостевая корзина человеку не нужна. Вход сайт узнаёт по
      // типу пользователя в токене (гость — ANONYMOUS); поле user сессии пусто и у вошедшего (замер
      // 12.11.2026). Пять минут токен живёт в памяти окна: запрос сессии — самый долгий в сборке (0,6 с).
      var kept = w.__kzSamokatSess;
      var remembered = !!kept && Date.now() - kept.at < SAMOKAT_SESSION_MS;
      var sess = remembered ? kept.sess : null;
      if (!sess) {
        await pace(pauseMs, burst);
        var sessRes = await httpReq('GET', '/api/auth/session', null, null, true);
        calls.push(formatCall('GET', '/api/auth/session', sessRes));
        if (sessRes.status !== 200 && sessRes.status !== 401) {
          return makeFail(sessRes.status === 0 || sessRes.status === 403 ? 'net' : 'read', sessRes.status,
            'Самокат: сессия не читается');
        }
        sess = sessRes.json;
        var who = '';
        try {
          who = JSON.parse(atob(sess.accessToken.split('.')[1].replace(/-/g, '+').replace(/_/g, '/'))).user.userType || '';
        } catch (e) { }
        if (sessRes.status === 401 || !who || who === 'ANONYMOUS') {
          return makeFail('auth', 401, 'Самокат: войдите в магазин под своим номером');
        }
        w.__kzSamokatSess = { sess: sess, at: Date.now() };
      }
      var out = await samokatCart(sess, calls, input, linesIn, pauseMs, burst, tStart, makeFail);
      if (out.ok || out.stage !== 'auth') return out;
      w.__kzSamokatSess = null;
      if (!remembered) return out;
      // Токен из памяти окна истёк — один раз заново, со свежей сессией.
    }
  }

  async function samokatCart(sess, calls, input, linesIn, pauseMs, burst, tStart, makeFail) {
    var w = typeof window !== 'undefined' ? window : {};
    function wall(res, what, lastCart) {
      if (res.status === 401) return makeFail('auth', 401, 'Самокат: вход истёк — войдите в магазин заново', lastCart);
      if (res.status === 0 || res.status === 403) return makeFail('net', res.status, 'Самокат: сеть не пустила (' + what + ')', lastCart);
      return makeFail('read', res.status, 'Самокат: ' + what + ' — ' + (errText(res) || ('HTTP ' + res.status)), lastCart);
    }

    var dev = '';
    try {
      dev = String((typeof localStorage !== 'undefined' && localStorage['X-Device-Uid']) || '').replace(/^"|"$/g, '');
    } catch (e) { }
    if (!dev) dev = w.__kzSamokatDev = w.__kzSamokatDev || ('kz' + Math.random().toString(36).slice(2, 14));
    function heads(hasBody) {
      var h = { 'authorization': 'Bearer ' + sess.accessToken, 'x-application-platform': 'mWeb', 'deviceid': dev };
      if (hasBody) h['content-type'] = 'application/json';
      return h;
    }

    // 2. Витрина — магазин по адресу, который выбран в Самокате (в 1.28 её брали по точке, зашитой в
    // код: корзина легла бы в чужой магазин). Помним час: запрос идёт до полутора секунд.
    // С 1.39 наряд несёт адрес человека из настроек приложения (place — его координаты): сайт сам
    // выбирает последний добавленный адрес, и у владельца это был адрес в другом городе (12.11.2026).
    // Раз в час сверяемся с профилем и выбираем в сети ближайший к человеку адрес.
    // shortcut: час верим витрине; сменит человек адрес в приложении сети — до часа кладём в прежний
    // магазин. Нужен точнее — спрашивать профиль каждый раз.
    var addr = samokatAddress();
    var home = input.place && input.place.lat && input.place.lon ? input.place : null;
    function keyOf(a) {
      return (a ? a.lat + ',' + a.lon : 'profile') + (home ? '|' + home.lat + ',' + home.lon : '');
    }
    var addrKey = keyOf(addr);
    var sid = '';
    var pick = false;   // адрес из профиля ещё надо выбрать в сети
    try {
      var keptShop = JSON.parse((typeof localStorage !== 'undefined' && localStorage[SAMOKAT_SHOWCASE]) || 'null');
      if (keptShop && keptShop.key === addrKey && Date.now() - keptShop.at < SAMOKAT_SHOWCASE_MS) sid = keptShop.sid;
    } catch (e) { }
    if (!sid) {
      if (home || !addr) {
        await pace(pauseMs, burst);
        var profRes = await httpReq('GET', SAMOKAT_API + '/users/profile', heads(false), null, true);
        calls.push(formatCall('GET', SAMOKAT_API + '/users/profile', profRes));
        if (profRes.status !== 200 || !profRes.json) return wall(profRes, 'профиль не читается');
        var known = (profRes.json.addresses || []).filter(function (a) { return a && a.lat && a.lon; });
        if (home) {
          known = known.filter(function (a) { return samokatApart(a, home) <= SAMOKAT_NEAR_M; });
          known.sort(function (a, b) { return samokatApart(a, home) - samokatApart(b, home); });
          if (!known.length) {
            return makeFail('address', 0, 'Самокат: в магазине нет адреса, который указан в приложении, — добавьте его на сайте сети');
          }
          if (!addr || addr.id !== known[0].id) {
            addr = known[0];
            addrKey = keyOf(addr);
            pick = true;
          }
        } else {
          // На этом устройстве адрес не выбран — берём последний из профиля, как сайт.
          known.sort(function (a, b) { return a.id > b.id ? -1 : 1; });
          addr = known[0] || null;
        }
      }
      if (!addr) return makeFail('address', 0, 'Самокат: в магазине не выбран адрес доставки');
      await pace(pauseMs, burst);
      var shopRes = await httpReq('GET', SAMOKAT_API + '/showcases/list?lat=' + encodeURIComponent(addr.lat)
        + '&lon=' + encodeURIComponent(addr.lon), heads(false), null, true);
      calls.push(formatCall('GET', SAMOKAT_API + '/showcases/list', shopRes));   // адрес в журнал не пишем
      if (shopRes.status !== 200) return wall(shopRes, 'витрина не читается');
      var shops = Array.isArray(shopRes.json) ? shopRes.json : [];
      var shop = null;
      var order = ['MINIMARKET', 'SUPERMARKET'];
      for (var oi = 0; oi < order.length && !shop; oi++) {
        for (var si = 0; si < shops.length && !shop; si++) {
          if (shops[si] && shops[si].type === order[oi]) shop = shops[si];
        }
      }
      sid = (shop || shops[0] || {}).showcaseId || '';
      if (!sid) {
        return makeFail('address', 0, 'Самокат: по ' + (pick ? 'адресу из приложения' : 'выбранному адресу') + ' сеть не доставляет');
      }
      // Выбираем адрес в сети, только когда она по нему доставляет: иначе человек остался бы на сайте
      // с адресом без магазина.
      if (pick) samokatSelect(addr);
      try {
        localStorage[SAMOKAT_SHOWCASE] = JSON.stringify({ key: addrKey, sid: sid, at: Date.now() });
      } catch (e) { }
    }

    // 3. Корзина
    async function readCart() {
      await pace(pauseMs, burst);
      var res = await httpReq('POST', SAMOKAT_API + '/v2/carts/get', heads(true), JSON.stringify({
        showcaseId: sid, buyout: false, offerCode: 'BASIC_OFFER', deliveryOption: 'DELIVERY', embedProductsToResponse: true
      }), true);
      calls.push(formatCall('POST', SAMOKAT_API + '/v2/carts/get', res));
      return res;
    }
    var cRes = await readCart();
    if (cRes.status !== 200 || !cRes.json || !cRes.json.cart) return wall(cRes, 'корзина не читается');
    var parsed = samokatParse(cRes.json);
    var before = samokatLive(parsed);
    var live = before;
    var plan = ops(live, linesIn, ownAt(input, live), input.want, input.drop);
    var firstPlan = plan;

    var uuids = w.__kzSamokatSlugs = w.__kzSamokatSlugs || {};
    var gone = {};

    // 4. Запись. Сеть принимает весь список разом: чужие позиции переносим как есть, а корзину с
    // набором, незнакомой позицией или промокодом незнакомого вида запросом не трогаем — пересобрать
    // их нечем, пропали бы. Такую корзину дособерут касания.
    for (var attempt = 0; plan.set.length || plan.drops.length; attempt++) {
      var list = [];
      var byId = {};
      for (var ri = 0; ri < parsed.raw.length; ri++) {
        var entry = parsed.raw[ri];
        var kind = entry && entry.type;
        // Товар, лежащий дважды, и количество не числом — тоже незнакомое: перезаписали бы не то.
        if (!entry || !entry.productId || byId[entry.productId] || typeof entry.quantity !== 'number'
            || (kind !== 'PRODUCT' && kind !== 'IMPULSE_PRODUCT' && kind !== 'CUTLERY')) {
          return makeFail('write', 0, 'Самокат: в корзине набор или незнакомая позиция, запросом её не правлю', live);
        }
        byId[entry.productId] = { productId: entry.productId, quantity: entry.quantity, type: kind };
        list.push(byId[entry.productId]);
      }
      if (parsed.promocode && typeof parsed.promocode !== 'string') {
        return makeFail('write', 0, 'Самокат: в корзине промокод незнакомого вида, запросом её не правлю', live);
      }

      var touched = false;
      for (var di = 0; di < plan.drops.length; di++) {
        var dropOp = plan.drops[di];
        var dropItem = samokatItem(parsed, dropOp.sku);
        if (dropItem && byId[dropItem.uuid]) {
          byId[dropItem.uuid].quantity = dropOp.to;
          touched = true;
        }
      }
      for (var wi = 0; wi < plan.set.length; wi++) {
        var op = plan.set[wi];
        var sku = String(op.sku);
        if (gone[sku]) continue;
        var inCart = samokatItem(parsed, sku);
        var uuid = (inCart && inCart.uuid) || uuids[sku] || '';
        if (!uuid) {
          await pace(pauseMs, burst);
          var prRes = await httpReq('GET', SAMOKAT_API + '/v2/showcases/' + encodeURIComponent(sid) + '/products/'
            + encodeURIComponent(sku), heads(false), null, true);
          calls.push(formatCall('GET', SAMOKAT_API + '/v2/showcases/{sid}/products/' + sku, prRes));
          if (prRes.status === 400 || prRes.status === 404) {
            gone[sku] = true;      // на этой витрине такого товара нет
            continue;
          }
          if (prRes.status !== 200 || !prRes.json || !prRes.json.uuid) return wall(prRes, 'товар не читается', live);
          if (typeof prRes.json.quantity === 'number' && prRes.json.quantity <= 0) {
            gone[sku] = true;      // остаток витрины — ноль
            continue;
          }
          uuid = uuids[sku] = prRes.json.uuid;
        }
        if (byId[uuid]) {
          byId[uuid].quantity = op.to;
        } else {
          byId[uuid] = { productId: uuid, quantity: op.to, type: 'PRODUCT' };
          list.push(byId[uuid]);
        }
        touched = true;
      }
      if (!touched) break;

      await pace(pauseMs, burst);
      var body = {
        version: parsed.version,
        products: list.filter(function (it) { return it.quantity > 0; }),
        showcaseId: sid,
        offerCode: 'BASIC_OFFER',
        embedProductsToResponse: true
      };
      if (parsed.promocode) body.promocode = parsed.promocode;
      var putRes = await httpReq('PUT', SAMOKAT_API + '/v2/carts/' + encodeURIComponent(parsed.cartId), heads(true),
        JSON.stringify(body), true);
      calls.push(formatCall('PUT', SAMOKAT_API + '/v2/carts/{cart}', putRes));
      if (putRes.status !== 200 || !putRes.json || !putRes.json.cart) return wall(putRes, 'запись не прошла', live);
      if (putRes.json.status === 'ACTUAL') {
        parsed = samokatParse(putRes.json);
        live = samokatLive(parsed);
        break;
      }
      // VERSION_MISMATCH: корзину тем временем поменяли (человек в приложении сети) — читаем и пишем ещё раз.
      if (attempt >= 1) {
        return makeFail('write', 200, 'Самокат: сеть не приняла запись (' + String(putRes.json.status || '').slice(0, 40) + ')', live);
      }
      cRes = await readCart();
      if (cRes.status !== 200 || !cRes.json || !cRes.json.cart) return wall(cRes, 'корзина не читается', live);
      parsed = samokatParse(cRes.json);
      live = samokatLive(parsed);
      plan = ops(live, linesIn, ownAt(input, live), input.want, input.drop);
      before = live;        // что человек успел положить сам, нам не засчитывается
      firstPlan = plan;
    }

    // 5. Итог по строкам наряда — по корзине после записи
    var linesRes = {};
    for (var li = 0; li < linesIn.length; li++) {
      var lineSku = String(linesIn[li].sku);
      var want = Math.max(1, parseInt(linesIn[li].target, 10) || 1);
      var was = before[lineSku] || 0;
      var q = live[lineSku] || 0;
      var info = samokatItem(parsed, lineSku) || {};
      var isGone = !!gone[lineSku] || !!info.gone;
      var landed = q >= want && !isGone;
      // Больше остатка витрины сеть не кладёт и об этом молчит (12.11.2026: просили 4, легло 3 при остатке 3).
      var short = info.left != null && info.left < want && q >= info.left;
      linesRes[lineSku] = {
        ok: landed,
        how: was >= want ? 'kept' : 'request',
        put: Math.max(0, q - was),
        q: q,
        price: info.price || 0,
        gone: isGone,
        retry: false,
        why: landed ? '' : (isGone ? 'нет в наличии у сети' : short ? 'у сети осталось ' + info.left
          : q > was ? 'сеть положила ' + q + ' из ' + want : 'сеть не положила'),
        calls: calls
      };
    }

    var dropped = 0;
    for (var dj = 0; dj < firstPlan.drops.length; dj++) {
      var dOp = firstPlan.drops[dj];
      dropped += Math.max(0, dOp.from - Math.max(dOp.to, live[dOp.sku] || 0));
    }

    return { ok: true, ms: Date.now() - tStart, lines: linesRes, cart: live, dropped: dropped, total: parsed.total, meta: parsed.meta || {}, tpl: false };
  }

  return {
    ops: ops,
    ownAt: ownAt,
    run: run,
    pyatLocalPlace: pyatLocalPlace,
    pyatLoginState: pyatLoginState,
    magnitLoginState: magnitLoginState,
    parse: {
      perekrestok: perekParse,
      pyaterochka: pyatParse,
      dixy: dixyParse,
      dixyCard: dixyCard,
      magnit: magnitParse,
      magnitPreview: magnitPreview,
      metro: metroParse,
      samokat: samokatParse
    }
  };
})();

if (typeof module !== 'undefined') {
  module.exports = KZ_CARTAPI;
}
