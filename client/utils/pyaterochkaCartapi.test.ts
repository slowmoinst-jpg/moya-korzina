import test from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const cartapiPath = path.resolve(process.cwd(), 'android/app/app/src/main/assets/cartapi.js');
const api = require(cartapiPath);

function makeOrder(items: Array<{ sku: number; qty: number; uom?: string; price?: number }> = []) {
  return {
    id: 'live-order',
    is_active: true,
    payed_time: null,
    status: 0,
    basket: {
      items: items.map((it) => ({
        product_plu: it.sku,
        quantity: it.qty,
        uom: it.uom || 'шт',
        total: (it.price || 100) * it.qty,
      })),
      items_count: items.length,
      total_sum: String(items.reduce((s, it) => s + (it.price || 100) * it.qty, 0)),
      total_discount: '0',
      final_sum: String(items.reduce((s, it) => s + (it.price || 100) * it.qty, 0)),
      delivery_cost: '0',
    },
  };
}

test('Pyaterochka deadline timeout is stage=deadline (never net/fast) and preserves fresh cart memo', async () => {
  const g = globalThis as unknown as Record<string, unknown>;
  const storage: Record<string, string> = {
    deviceId: 'dev-1',
    'cart-store': JSON.stringify({ order: { id: 'live-order' } }),
  };
  g.window = {};
  g.localStorage = storage;
  Object.defineProperty(g, 'navigator', { value: { onLine: true }, configurable: true });

  const calls: string[] = [];
  g.XMLHttpRequest = class {
    method = '';
    url = '';
    status = 0;
    responseText = '';
    timeout = 0;
    onload: (() => void) | null = null;
    ontimeout: (() => void) | null = null;
    onerror: (() => void) | null = null;
    open(m: string, u: string) {
      this.method = m;
      this.url = u;
      calls.push(`${m} ${u}`);
    }
    setRequestHeader() {}
    send() {
      // Simulate GET timing out because budget_ms clamped xhr.timeout < 15000
      setTimeout(() => {
        this.ontimeout?.();
      }, 5);
    }
  };

  const res = await api.run({
    chain: 'pyaterochka',
    lines: [{ sku: '101', target: 1 }],
    mine: {},
    want: {},
    drop: false,
    budget_ms: 800,
    pause_ms: 300,
    burst: 10,
  });

  assert.equal(res.ok, false);
  assert.equal(res.stage, 'deadline');
  assert.notEqual(res.fast, true);
  // Used cart-store.order.id directly without extra /v3/orders/ search
  assert.equal(calls.length, 1);
  assert.ok(calls[0].includes('/api/orders/v10/orders/live-order/'));
});

test('Pyaterochka budget_ms > 5000 is respected (not capped at 5s)', async () => {
  const g = globalThis as unknown as Record<string, unknown>;
  const storage: Record<string, string> = {
    deviceId: 'dev-1',
    'cart-store': JSON.stringify({ orderId: 'live-order' }),
  };
  g.window = {};
  g.localStorage = storage;

  let observedTimeout = 0;
  g.XMLHttpRequest = class {
    status = 200;
    responseText = JSON.stringify(makeOrder([{ sku: 101, qty: 1 }]));
    timeout = 0;
    onload: (() => void) | null = null;
    open() {}
    setRequestHeader() {}
    send() {
      observedTimeout = this.timeout;
      setTimeout(() => this.onload?.(), 0);
    }
  };

  const res = await api.run({
    chain: 'pyaterochka',
    lines: [{ sku: '101', target: 1 }],
    mine: {},
    want: {},
    drop: false,
    budget_ms: 25000,
    pause_ms: 300,
    burst: 10,
  });

  assert.equal(res.ok, true);
  // With 25000 budget, GET timeout is 15000 (not 5000)
  assert.equal(observedTimeout, 15000);
});

test('Pyaterochka routes weighted lines (unit=kg or 400 UOM) to retry instead of permanent failure', async () => {
  const g = globalThis as unknown as Record<string, unknown>;
  const storage: Record<string, string> = {
    'x-device-id': 'dev-fallback',
    'cart-store': JSON.stringify({ state: { orderId: 'live-order' } }),
  };
  g.window = {};
  g.localStorage = storage;

  const postedPlu: number[] = [];
  g.XMLHttpRequest = class {
    method = '';
    url = '';
    status = 200;
    responseText = '';
    onload: (() => void) | null = null;
    open(m: string, u: string) {
      this.method = m;
      this.url = u;
    }
    setRequestHeader() {}
    send(body: string | null) {
      if (this.method === 'GET') {
        this.status = 200;
        this.responseText = JSON.stringify(makeOrder([]));
      } else if (this.method === 'POST') {
        const parsed = JSON.parse(body || '{}');
        postedPlu.push(parsed.plu);
        if (parsed.plu === 202) {
          this.status = 400;
          this.responseText = JSON.stringify({ detail: { message: 'Недопустимая единица измерения (uom)' } });
        } else {
          this.status = 200;
          this.responseText = JSON.stringify(makeOrder([{ sku: parsed.plu, qty: parsed.qty }]));
        }
      }
      setTimeout(() => this.onload?.(), 0);
    }
  };

  const res = await api.run({
    chain: 'pyaterochka',
    lines: [
      { sku: '101', target: 1, unit: 'kg' },
      { sku: '202', target: 1 },
      { sku: '303', target: 2, unit: 'pcs' },
    ],
    mine: {},
    want: {},
    drop: false,
    pause_ms: 300,
    burst: 10,
  });

  assert.equal(res.ok, true);
  // 101 was pre-filtered by unit=kg before any POST
  assert.deepEqual(postedPlu, [202, 303]);
  assert.equal(res.lines['101'].retry, true);
  assert.equal(res.lines['202'].retry, true);
  assert.equal(res.lines['303'].ok, true);
  assert.equal(res.lines['303'].q, 2);
});

test('Pyaterochka stops remaining writes immediately when superseded by newer(input)', async () => {
  const g = globalThis as unknown as Record<string, unknown>;
  const storage: Record<string, string> = {
    deviceId: 'dev-1',
    'cart-store': JSON.stringify({ orderId: 'live-order' }),
  };
  const win: Record<string, unknown> = {};
  g.window = win;
  g.localStorage = storage;

  const postedPlu: number[] = [];
  g.XMLHttpRequest = class {
    method = '';
    status = 200;
    responseText = '';
    onload: (() => void) | null = null;
    open(m: string) {
      this.method = m;
    }
    setRequestHeader() {}
    send(body: string | null) {
      if (this.method === 'GET') {
        this.responseText = JSON.stringify(makeOrder([]));
      } else if (this.method === 'POST') {
        const parsed = JSON.parse(body || '{}');
        postedPlu.push(parsed.plu);
        // After first item is written, simulate user tapping "+" again
        win.__kzNewer = 'run-key-1';
        this.responseText = JSON.stringify(makeOrder([{ sku: parsed.plu, qty: parsed.qty }]));
      }
      setTimeout(() => this.onload?.(), 0);
    }
  };

  const res = await api.run({
    key: 'run-key-1',
    chain: 'pyaterochka',
    lines: [
      { sku: '101', target: 1 },
      { sku: '202', target: 1 },
      { sku: '303', target: 1 },
    ],
    mine: {},
    want: {},
    drop: false,
    pause_ms: 300,
    burst: 10,
  });

  assert.equal(res.ok, true);
  assert.equal(res.stale, true);
  assert.deepEqual(postedPlu, [101]);
  assert.ok(storage['kz.5ka.cart'], 'fresh cart after item 1 should be cached');
});

test('Pyaterochka sends X-AUTHORIZATION from /api/authV2/session, X-SESSION-ID from atrs, and parses live min_order/free_delivery_from', async () => {
  const g = globalThis as unknown as Record<string, unknown>;
  const prevLocation = g.location;
  const prevFetch = g.fetch;
  const storage: Record<string, string> = {
    deviceId: '"dev-quoted"',
    atrs: '"sess-123"',
    'cart-store': JSON.stringify({ orderId: 'live-order' }),
  };
  g.window = {};
  g.localStorage = storage;
  g.location = { origin: 'https://5ka.ru', href: 'https://5ka.ru/robots.txt' };
  g.fetch = async (url: string) => {
    assert.equal(url, 'https://5ka.ru/api/authV2/session');
    return {
      ok: true,
      json: async () => ({ user: { token: 'jwt-5ka-token' } }),
    };
  };

  const sentHeaders: Record<string, string>[] = [];
  g.XMLHttpRequest = class {
    status = 200;
    responseText = '';
    hdrs: Record<string, string> = {};
    onload: (() => void) | null = null;
    open() {}
    setRequestHeader(k: string, v: string) {
      this.hdrs[k] = v;
    }
    send() {
      sentHeaders.push(this.hdrs);
      const order = makeOrder([{ sku: 3328528, qty: 1, price: 99.99 }]) as Record<string, unknown>;
      (order.basket as Record<string, unknown>).minimal_items_price = 900;
      order.delivery_by_basket_amount = [
        { min_basket_amount: 900, max_basket_amount: 1400, delivery_price: 99 },
        { min_basket_amount: 1900, max_basket_amount: null, delivery_price: 0 },
      ];
      this.responseText = JSON.stringify(order);
      setTimeout(() => this.onload?.(), 0);
    }
  };

  try {
    const res = await api.run({
      chain: 'pyaterochka',
      lines: [{ sku: '3328528', target: 1 }],
      mine: {},
      want: {},
      drop: false,
      pause_ms: 300,
      burst: 10,
    });

    assert.equal(res.ok, true);
    assert.equal(sentHeaders[0]['X-AUTHORIZATION'], 'jwt-5ka-token');
    assert.equal(sentHeaders[0]['X-SESSION-ID'], 'sess-123');
    assert.equal(sentHeaders[0]['X-DEVICE-ID'], 'dev-quoted');
    assert.equal(res.meta.min_order, 900);
    assert.equal(res.meta.free_delivery_from, 1900);

    // If a subsequent authV2/session refresh fails after TTL expiry, keep using the cached JWT token
    (g.window as Record<string, { token: string; at: number }>).__kz5kaAuth.at = 0;
    g.fetch = async () => { throw new Error('timeout'); };
    const res2 = await api.run({
      chain: 'pyaterochka',
      lines: [{ sku: '3328528', target: 1 }],
      mine: {},
      want: {},
      drop: false,
      pause_ms: 300,
      burst: 10,
    });
    assert.equal(res2.ok, true);
    assert.equal(sentHeaders[1]['X-AUTHORIZATION'], 'jwt-5ka-token');
  } finally {
    if (prevLocation === undefined) delete g.location;
    else g.location = prevLocation;
    if (prevFetch === undefined) delete g.fetch;
    else g.fetch = prevFetch;
  }
});

test('Pyaterochka auto-creates a draft order via v1/orders/stores and v12/orders when cart is empty and place is known', async () => {
  const g = globalThis as unknown as Record<string, unknown>;
  const storage: Record<string, string> = {
    deviceId: 'dev-1',
    DeliveryPanelStore: JSON.stringify({
      selectedAddress: {
        coordinates: [60.0116795, 30.274411],
        sapCode: '',
        value: { userAddress: { city: 'Санкт-Петербург', street: 'проспект Королёва', house: '20к1', lat: 0, lon: 0 } },
      },
    }),
  };
  g.window = {};
  g.localStorage = storage;

  assert.equal(api.pyatLocalPlace({ lat: 60.01158, lon: 30.274364 }), 'near');
  assert.equal(api.pyatLocalPlace({ lat: 55.7558, lon: 37.6173 }), 'far');

  const calls: string[] = [];
  g.XMLHttpRequest = class {
    method = '';
    url = '';
    status = 200;
    responseText = '';
    onload: (() => void) | null = null;
    open(m: string, u: string) {
      this.method = m;
      this.url = u;
      calls.push(`${m} ${u}`);
    }
    setRequestHeader() {}
    send(body: string | null) {
      if (this.url.includes('/v3/orders/?in_action=true')) {
        this.responseText = JSON.stringify({ items: [] });
      } else if (this.url.includes('/v1/orders/stores/')) {
        this.responseText = JSON.stringify({ sap_code: '5538', has_delivery: true });
      } else if (this.method === 'POST' && this.url.endsWith('/v12/orders/')) {
        const parsed = JSON.parse(body || '{}');
        assert.equal(parsed.sap_code, '5538');
        assert.equal(parsed.address.lat, 60.01158);
        assert.equal(parsed.address.lon, 30.274364);
        this.responseText = JSON.stringify({ id: 'created-oid' });
      } else if (this.method === 'GET' && this.url.includes('/v10/orders/created-oid/')) {
        const order = makeOrder([]) as Record<string, unknown>;
        order.id = 'created-oid';
        order.address = { lat: 60.01158, lon: 30.274364 };
        this.responseText = JSON.stringify(order);
      } else if (this.method === 'POST' && this.url.includes('/v8/orders/created-oid/item/')) {
        const order = makeOrder([{ sku: 3328528, qty: 2 }]) as Record<string, unknown>;
        order.id = 'created-oid';
        order.address = { lat: 60.01158, lon: 30.274364 };
        this.responseText = JSON.stringify(order);
      }
      setTimeout(() => this.onload?.(), 0);
    }
  };

  const res = await api.run({
    chain: 'pyaterochka',
    place: { lat: 60.01158, lon: 30.274364 },
    lines: [{ sku: '3328528', target: 2 }],
    mine: {},
    want: {},
    drop: false,
    pause_ms: 300,
    burst: 10,
  });

  assert.equal(res.ok, true);
  assert.equal(res.cart['3328528'], 2);
  assert.ok(calls.some((c) => c.includes('/v1/orders/stores/')));
  assert.ok(calls.some((c) => c.startsWith('POST ') && c.endsWith('/v12/orders/')));
});
