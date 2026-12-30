package ru.moyakorzina.app;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Handler;
import android.os.SystemClock;
import android.util.Log;
import android.webkit.CookieManager;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLDecoder;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Нативный HTTP-движок живого зеркалирования корзин для сетей без JS-антибота:
 * Магнит, METRO, Перекрёсток, Самокат.
 *
 * Работает напрямую через HttpURLConnection + CookieManager в выделенном пуле потоков
 * без создания скрытых Chromium WebView (0 рендера DOM/JS, параллельность без фризов).
 * Контракт входа и выхода полностью совпадает с cartapi.js (MainActivity.handleCartApiResult).
 */
final class NativeCartEngine {

    interface Callback {
        void onResult(JSONObject result);
    }

    private static final String TAG = "KorzinaNative";
    private static final String PREFS = "korzina_native_cart";
    private static final int CONNECT_TIMEOUT_MS = 10_000;
    private static final int MAX_READ_TIMEOUT_MS = 15_000;

    private static final Set<String> SUPPORTED = new HashSet<>();
    static {
        SUPPORTED.add("magnit");
        SUPPORTED.add("metro");
        SUPPORTED.add("perekrestok");
        SUPPORTED.add("samokat");
    }

    private static final Pattern MAGNIT_OUT = Pattern.compile("unavail|out_of_stock|not_available|sold_out", Pattern.CASE_INSENSITIVE);
    private static final Pattern DELIVERY_TITLE = Pattern.compile("доставк", Pattern.CASE_INSENSITIVE);
    private static final Pattern SERVICE_TITLE = Pattern.compile("сборк|упаковк|сервис", Pattern.CASE_INSENSITIVE);
    private static final Pattern METRO_TOKEN_RE = Pattern.compile("\"marketplaceConfigToken\"\\s*:\\s*\"([^\"]+)\"");
    private static final Pattern SAMOKAT_SLUG_RE = Pattern.compile("/product/([^/?#]+)");

    private static final String METRO_GRAPH = "https://supergraph.metro-cc.ru/graphql";
    private static final String METRO_DRAFT =
            "order_type basket { products { article quantity price } } out_of_stock { article } "
          + "totals { total_amount products_price delivery_price products_count }";
    private static final String SAMOKAT_API = "https://api-web.samokat.ru";
    // Погрешность точки дома, а не радиус зоны доставки: соседний район не подходит.
    private static final int SAMOKAT_NEAR_M = 200;

    private final SharedPreferences prefs;
    private final Handler mainHandler;
    private final ExecutorService pool = Executors.newFixedThreadPool(5);
    private final ConcurrentHashMap<String, Pacer> pacers = new ConcurrentHashMap<>();
    private final Set<String> supersededKeys = Collections.newSetFromMap(new ConcurrentHashMap<>());
    private final ConcurrentHashMap<String, String> samokatSlugs = new ConcurrentHashMap<>();

    NativeCartEngine(Context context, Handler mainHandler) {
        this.prefs = context.getApplicationContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        this.mainHandler = mainHandler;
    }

    static boolean supports(String chain) {
        return chain != null && SUPPORTED.contains(chain);
    }

    void markSuperseded(String key) {
        if (key != null && !key.isEmpty()) {
            supersededKeys.add(key);
        }
    }

    void shutdown() {
        pool.shutdownNow();
    }

    void execute(final JSONObject input, final String userAgent, final Callback callback) {
        pool.execute(() -> {
            JSONObject result = runSync(input, userAgent);
            mainHandler.post(() -> callback.onResult(result));
        });
    }

    private boolean isSuperseded(String key) {
        return key != null && !key.isEmpty() && supersededKeys.contains(key);
    }

    // ── Rate limiter (monotone token bucket per chain) ──

    private static final class Pacer {
        double tokens;
        long atMs;

        Pacer(int burst) {
            this.tokens = burst;
            this.atMs = SystemClock.uptimeMillis();
        }
    }

    private long pace(String chain, int pauseMs, int burst, long deadlineMs) {
        Pacer p = pacers.computeIfAbsent(chain, k -> new Pacer(burst));
        long delay;
        synchronized (p) {
            long now = SystemClock.uptimeMillis();
            if (p.atMs - now > 60_000L) {
                p.tokens = burst;
                p.atMs = now;
            }
            p.tokens = Math.min(burst, p.tokens + (double) (now - p.atMs) / Math.max(1, pauseMs));
            p.atMs = now;
            if (p.tokens < 1.0) {
                delay = (long) Math.ceil((1.0 - p.tokens) * pauseMs);
                p.tokens = 0.0;
                p.atMs = now + delay;
            } else {
                p.tokens -= 1.0;
                delay = 0;
            }
        }
        if (delay > 0) {
            long left = deadlineMs > 0 ? deadlineMs - SystemClock.uptimeMillis() : delay;
            if (left <= 0) return 0;
            try {
                Thread.sleep(Math.min(delay, left));
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        }
        return delay;
    }

    // ── Pure ops() diff matching cartapi.js ──

    private static final class Op {
        final String sku;
        final int from;
        final int to;

        Op(String sku, int from, int to) {
            this.sku = sku;
            this.from = from;
            this.to = to;
        }
    }

    private static final class Plan {
        final List<Op> set = new ArrayList<>();
        final List<String> kept = new ArrayList<>();
        final List<Op> drops = new ArrayList<>();
    }

    private static int ownedAt(int owned, int lastSeen, int live) {
        if (lastSeen < 0) return 0;
        return Math.min(Math.max(0, live), Math.max(0, owned - Math.max(0, lastSeen - live)));
    }

    private static final class UnknownQuantity extends RuntimeException { }

    private static int packs(JSONObject item, String field, int quantum) {
        double value = item.optDouble(field, Double.NaN) / quantum;
        if (!(value >= 0 && value <= Integer.MAX_VALUE)) throw new UnknownQuantity();
        // Не округляем чужой весовой товар до целой упаковки.
        return value == Math.rint(value) ? (int) value : -1;
    }

    private static JSONObject ownAt(JSONObject input, Map<String, Integer> live) throws Exception {
        JSONObject want = input.optJSONObject("want"), saved = input.optJSONObject("mine");
        for (Map.Entry<String, Integer> e : live.entrySet()) {
            if (e.getValue() < 0 && ((want != null && want.has(e.getKey())) || (saved != null && saved.has(e.getKey()))))
                throw new UnknownQuantity();
        }
        if (!input.has("_cartBefore")) input.put("_cartBefore", mapToJson(live));
        JSONObject mine = input.optJSONObject("mine"), seen = input.optJSONObject("seen"), out = new JSONObject();
        if (mine == null || seen == null) return out;
        Iterator<String> keys = mine.keys();
        while (keys.hasNext()) {
            String sku = keys.next();
            if (!seen.has(sku)) continue;
            out.put(sku, ownedAt(mine.optInt(sku, 0), seen.optInt(sku, -1), live.getOrDefault(sku, 0)));
        }
        return out;
    }

    private static Plan computeOps(Map<String, Integer> live, List<JSONObject> lines,
                                   JSONObject mine, JSONObject want, boolean drop) {
        Plan plan = new Plan();
        LinkedHashMap<String, Integer> distinct = new LinkedHashMap<>();
        for (JSONObject item : lines) {
            if (item == null) continue;
            String sku = item.optString("sku", "");
            if (sku.isEmpty()) continue;
            int target = Math.max(1, item.optInt("target", 1));
            Integer prev = distinct.get(sku);
            if (prev == null || target > prev) distinct.put(sku, target);
        }
        for (Map.Entry<String, Integer> e : distinct.entrySet()) {
            String sku = e.getKey();
            int target = e.getValue();
            int have = live.containsKey(sku) ? live.get(sku) : 0;
            if (have >= target) {
                plan.kept.add(sku);
            } else {
                plan.set.add(new Op(sku, have, target));
            }
        }
        if (drop && mine != null) {
            Iterator<String> it = mine.keys();
            while (it.hasNext()) {
                String mSku = it.next();
                int mVal = mine.optInt(mSku, 0);
                if (mVal <= 0) continue;
                int w = want != null ? want.optInt(mSku, 0) : 0;
                int lHave = live.containsKey(mSku) ? live.get(mSku) : 0;
                if (lHave > w) {
                    int to = Math.max(w, lHave - mVal);
                    if (to < lHave) plan.drops.add(new Op(mSku, lHave, to));
                }
            }
        }
        return plan;
    }

    // ── HTTP transport with CookieManager bidirectional sync ──

    private static final class HttpRes {
        final int status;
        final long ms;
        final String text;
        final JSONObject json;
        final boolean deadline;

        HttpRes(int status, long ms, String text, JSONObject json, boolean deadline) {
            this.status = status;
            this.ms = ms;
            this.text = text;
            this.json = json;
            this.deadline = deadline;
        }
    }

    private static final class RunCtx {
        final String chain;
        final String key;
        final String userAgent;
        final int pauseMs;
        final int burst;
        final long startedAt;
        final long deadlineAt;
        int requests = 0;
        boolean skippedSuperseded;
        boolean writeAttempted;
        long pacedMs = 0;

        RunCtx(String chain, String key, String userAgent, int pauseMs, int burst, long budgetMs) {
            this.chain = chain;
            this.key = key;
            this.userAgent = userAgent;
            this.pauseMs = pauseMs;
            this.burst = burst;
            this.startedAt = SystemClock.uptimeMillis();
            this.deadlineAt = budgetMs > 0 ? this.startedAt + budgetMs : 0;
        }

        long elapsed() {
            return SystemClock.uptimeMillis() - startedAt;
        }
    }

    private HttpRes httpReq(RunCtx ctx, String method, String urlStr,
                            Map<String, String> headers, String body, boolean withCookies) {
        long left = ctx.deadlineAt > 0 ? ctx.deadlineAt - SystemClock.uptimeMillis() : MAX_READ_TIMEOUT_MS;
        ctx.skippedSuperseded = isSuperseded(ctx.key);
        if (left <= 0 || ctx.skippedSuperseded) {
            return new HttpRes(0, 0, "", null, true);
        }
        // Даже при исключении разбора мы знаем, успела ли начаться запись.
        if ("PUT".equals(method) || "DELETE".equals(method)) ctx.writeAttempted = true;
        ctx.requests++;
        long t0 = SystemClock.uptimeMillis();
        HttpURLConnection conn = null;
        try {
            URL url = new URL(urlStr);
            conn = (HttpURLConnection) url.openConnection();
            conn.setRequestMethod(method);
            conn.setInstanceFollowRedirects(true);
            int readTimeout = "GET".equals(method)
                    ? (int) Math.min(MAX_READ_TIMEOUT_MS, Math.max(1000, left))
                    : MAX_READ_TIMEOUT_MS;
            conn.setConnectTimeout((int) Math.min(CONNECT_TIMEOUT_MS, Math.max(1000, left)));
            conn.setReadTimeout(readTimeout);
            conn.setRequestProperty("User-Agent", ctx.userAgent);
            conn.setRequestProperty("Accept-Language", "ru-RU,ru;q=0.9");
            if (withCookies) {
                String cookie = CookieManager.getInstance().getCookie(urlStr);
                if (cookie != null && !cookie.isEmpty()) {
                    conn.setRequestProperty("Cookie", cookie);
                }
            }
            if (headers != null) {
                for (Map.Entry<String, String> h : headers.entrySet()) {
                    if (h.getKey() != null && h.getValue() != null) {
                        conn.setRequestProperty(h.getKey(), h.getValue());
                    }
                }
            }
            if (body != null) {
                conn.setDoOutput(true);
                byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
                try (OutputStream os = conn.getOutputStream()) {
                    os.write(bytes);
                }
            }
            int code = conn.getResponseCode();
            if (withCookies) {
                syncResponseCookies(urlStr, conn);
            }
            InputStream is = code >= 400 ? conn.getErrorStream() : conn.getInputStream();
            String text = "";
            if (is != null) {
                try (InputStream in = is; ByteArrayOutputStream out = new ByteArrayOutputStream()) {
                    byte[] buf = new byte[4096];
                    int n;
                    while ((n = in.read(buf)) != -1) out.write(buf, 0, n);
                    text = new String(out.toByteArray(), StandardCharsets.UTF_8);
                }
            }
            JSONObject json = null;
            if (!text.isEmpty() && (text.startsWith("{") || text.trim().startsWith("{"))) {
                try {
                    json = new JSONObject(text);
                } catch (Exception ignored) { }
            }
            return new HttpRes(code, SystemClock.uptimeMillis() - t0, text, json, false);
        } catch (Exception e) {
            boolean hit = ctx.deadlineAt > 0 && SystemClock.uptimeMillis() >= ctx.deadlineAt;
            return new HttpRes(0, SystemClock.uptimeMillis() - t0, "", null, hit);
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private static void syncResponseCookies(String urlStr, HttpURLConnection conn) {
        try {
            Map<String, List<String>> hdrs = conn.getHeaderFields();
            if (hdrs == null) return;
            CookieManager cm = CookieManager.getInstance();
            boolean changed = false;
            for (Map.Entry<String, List<String>> entry : hdrs.entrySet()) {
                if (entry.getKey() != null && entry.getKey().equalsIgnoreCase("Set-Cookie") && entry.getValue() != null) {
                    for (String c : entry.getValue()) {
                        if (c != null && !c.isEmpty()) {
                            cm.setCookie(urlStr, c);
                            changed = true;
                        }
                    }
                }
            }
            if (changed) cm.flush();
        } catch (Exception ignored) { }
    }

    private static String getCookie(String urlStr, String name) {
        String raw = CookieManager.getInstance().getCookie(urlStr);
        if (raw == null || raw.isEmpty()) return null;
        for (String part : raw.split(";")) {
            String p = part.trim();
            if (p.startsWith(name + "=")) {
                return p.substring(name.length() + 1);
            }
        }
        return null;
    }

    private static String formatCall(String method, String urlStr, HttpRes res) {
        String path = urlStr;
        try {
            path = new URL(urlStr).getPath();
        } catch (Exception ignored) { }
        return method + " " + path + " " + res.status + " " + res.ms + "ms";
    }

    private static String errText(HttpRes res) {
        if (res.json != null) {
            JSONObject e = res.json.optJSONObject("error");
            if (e != null) {
                if ("OUT_OF_STOCK".equals(e.optString("code"))) return "нет в наличии";
                String m = e.optString("message", "");
                if (!m.isEmpty()) return m;
                String c = e.optString("code", "");
                if (!c.isEmpty()) return c;
            }
            JSONObject d = res.json.optJSONObject("detail");
            if (d != null && !d.optString("message", "").isEmpty()) return d.optString("message");
            String msg = res.json.optString("message", "");
            if (!msg.isEmpty()) return msg;
        }
        return res.text != null ? res.text.substring(0, Math.min(80, res.text.length())) : "";
    }

    private static JSONObject makeFail(RunCtx ctx, String stage, int status, String why, Map<String, Integer> cart) {
        JSONObject out = new JSONObject();
        try {
            out.put("ok", false);
            out.put("stage", stage);
            out.put("status", status);
            out.put("why", why != null ? why : "");
            out.put("ms", ctx.elapsed());
            out.put("requests", ctx.requests);
            out.put("paced_ms", ctx.pacedMs);
            out.put("native", true);
            if (ctx.writeAttempted && "perekrestok".equals(ctx.chain)) out.put("writeAttempted", true);
            if (cart != null) out.put("cart", mapToJson(cart));
        } catch (Exception ignored) { }
        return out;
    }

    private static JSONObject mapToJson(Map<String, Integer> map) {
        JSONObject obj = new JSONObject();
        if (map != null) {
            for (Map.Entry<String, Integer> e : map.entrySet()) {
                try { obj.put(e.getKey(), e.getValue()); } catch (Exception ignored) { }
            }
        }
        return obj;
    }

    private static JSONObject lineObj(boolean ok, String how, int put, int q, double price,
                                      boolean gone, boolean retry, String why, List<String> calls) {
        JSONObject o = new JSONObject();
        try {
            o.put("ok", ok);
            o.put("how", how);
            o.put("put", put);
            o.put("q", q);
            o.put("price", price);
            o.put("gone", gone);
            o.put("retry", retry);
            o.put("why", why != null ? why : "");
            JSONArray arr = new JSONArray();
            if (calls != null) for (String c : calls) arr.put(c);
            o.put("calls", arr);
        } catch (Exception ignored) { }
        return o;
    }

    // HTTP 200 ещё не подтверждает снятие. Магазин может вернуть прежнюю
    // корзину или изменить количество. Сверяемся с остатком, включая ноль.
    private static boolean confirmedDrops(List<Op> drops, Map<String, Integer> cart) {
        for (Op d : drops) {
            if (cart.getOrDefault(d.sku, 0) != d.to) return false;
        }
        return true;
    }

    private static JSONObject unconfirmed(RunCtx ctx, Map<String, Integer> cart) {
        return makeFail(ctx, "verify", 0, "Магазин не подтвердил изменения. Проверьте количество в корзине.", cart);
    }

    // Запись уже подтверждённых строк не теряем при правке списка. Этот
    // результат обновляет только учёт на телефоне и не подтверждает заказ.
    private static JSONObject interruptedCart(RunCtx ctx, Map<String, Integer> cart, JSONObject lines) throws Exception {
        return new JSONObject().put("ok", true).put("superseded", true).put("ms", ctx.elapsed())
                .put("cart", mapToJson(cart)).put("lines", lines);
    }

    private JSONObject runSync(JSONObject input, String userAgent) {
        String chain = input.optString("chain", "");
        String key = input.optString("key", "");
        int pauseMs = Math.max(300, input.optInt("pause_ms", 1000));
        int burst = Math.max(1, input.optInt("burst", 3));
        long budgetMs = Math.max(0, Math.min(45_000L, input.optLong("budget_ms", 0)));
        RunCtx ctx = new RunCtx(chain, key, userAgent, pauseMs, burst, budgetMs);

        List<JSONObject> linesIn = new ArrayList<>();
        JSONArray arr = input.optJSONArray("lines");
        if (arr != null) {
            for (int i = 0; i < arr.length(); i++) {
                JSONObject it = arr.optJSONObject(i);
                if (it != null) linesIn.add(it);
            }
        }

        try {
            JSONObject res;
            if ("magnit".equals(chain)) res = runMagnit(ctx, input, linesIn);
            else if ("metro".equals(chain)) res = runMetro(ctx, input, linesIn);
            else if ("perekrestok".equals(chain)) res = runPerekrestok(ctx, input, linesIn);
            else if ("samokat".equals(chain)) res = runSamokat(ctx, input, linesIn);
            else res = makeFail(ctx, "chain", 0, "неизвестная сеть " + chain, null);

            if (isSuperseded(ctx.key)) res.put("superseded", true);
            res.put("requests", ctx.requests);
            res.put("paced_ms", ctx.pacedMs);
            res.put("native", true);
            if (input.has("_cartBefore")) res.put("before", input.getJSONObject("_cartBefore"));
            return res;
        } catch (UnknownQuantity badCount) {
            return makeFail(ctx, "verify", 0, "Магазин не подтвердил точное количество. Проверьте вес и число упаковок.", null);
        } catch (Exception e) {
            Log.w(TAG, chain + ": native error", e);
            return makeFail(ctx, "js", 0, "NativeCartEngine: " + e.getMessage(), null);
        } finally {
            if (!key.isEmpty()) supersededKeys.remove(key);
        }
    }

    // ═══════════════════════════════════════════════════════════════
    // 1. МАГНИТ (пакетный PUT /webgate/v1/carts/lite + checkout/preview)
    // ═══════════════════════════════════════════════════════════════

    private JSONObject runMagnit(RunCtx ctx, JSONObject input, List<JSONObject> linesIn) throws Exception {
        String origin = "https://magnit.ru";
        String cartUrl = origin + "/webgate/v1/carts/lite";
        String previewUrl = origin + "/webgate/v1/checkout/preview";
        String refreshUrl = origin + "/_auth/refresh";

        String shop = unquoteCookie(getCookie(origin, "shopCode"));
        String kind = unquoteCookie(getCookie(origin, "x_shop_type"));
        String how = unquoteCookie(getCookie(origin, "nmg_dt"));
        JSONObject place = input.optJSONObject("place");
        if (place != null) {
            boolean wantDelivery = place.optBoolean("delivery", true);
            JSONArray okShops = wantDelivery && place.optJSONArray("deliver") != null && place.optJSONArray("deliver").length() > 0
                    ? place.optJSONArray("deliver") : place.optJSONArray("near");
            boolean shopOk = shop != null && !shop.isEmpty() && jsonArrayContains(okShops, shop);
            if (!shopOk || (wantDelivery && !"DELIVERY_TYPE_DELIVERY".equals(how))) {
                String targetShop = place.optString("shop", "");
                String targetKind = place.optString("type", "");
                if (!targetShop.isEmpty() && !targetKind.isEmpty()) {
                    shop = targetShop;
                    kind = targetKind;
                    how = wantDelivery ? "DELIVERY_TYPE_DELIVERY" : "DELIVERY_TYPE_PICKUP";
                    CookieManager cm = CookieManager.getInstance();
                    cm.setCookie(origin, "shopCode=" + URLEncoder.encode("\"" + shop + "\"", "UTF-8") + "; path=/");
                    cm.setCookie(origin, "x_shop_type=" + URLEncoder.encode("\"" + kind + "\"", "UTF-8") + "; path=/");
                    cm.setCookie(origin, "nmg_dt=" + URLEncoder.encode("\"" + how + "\"", "UTF-8") + "; path=/");
                    cm.flush();
                }
            }
        }
        String service = magnitService(kind);
        String deliveryType = "DELIVERY_TYPE_PICKUP".equals(how) ? "pickup" : ("DELIVERY_TYPE_DELIVERY".equals(how) ? "delivery" : null);
        if (shop == null || shop.isEmpty() || service == null || deliveryType == null) {
            return makeFail(ctx, "address", 0, "Магнит: выберите магазин или адрес доставки на сайте сети", null);
        }

        final String fShop = shop, fService = service, fDelivery = deliveryType;
        boolean[] refreshed = {false};

        java.util.function.BiFunction<String, String, HttpRes> callMagnit = (methodAndUrl, body) -> {
            int sp = methodAndUrl.indexOf(' ');
            String m = methodAndUrl.substring(0, sp);
            String u = methodAndUrl.substring(sp + 1);
            ctx.pacedMs += pace(ctx.chain, ctx.pauseMs, ctx.burst, ctx.deadlineAt);
            Map<String, String> h = new HashMap<>();
            h.put("Accept", "application/json, text/plain, */*");
            h.put("Origin", origin);
            h.put("Referer", origin + "/");
            h.put("x-magnit-bff", "1");
            h.put("x-store-code", fShop);
            h.put("x-service", fService);
            h.put("x-delivery-type", fDelivery);
            String udi = getCookie(origin, "mg_udi");
            if (udi != null && !udi.isEmpty()) h.put("x-device-id", udi);
            if (body != null) h.put("Content-Type", "application/json");
            HttpRes res = httpReq(ctx, m, u, h, body, true);
            if (res.status == 401 && !refreshed[0]) {
                refreshed[0] = true;
                Map<String, String> rh = new HashMap<>();
                rh.put("Accept", "application/json");
                rh.put("Origin", origin);
                rh.put("Referer", origin + "/");
                rh.put("x-magnit-bff", "1");
                rh.put("Content-Type", "application/json");
                HttpRes rf = httpReq(ctx, "POST", refreshUrl, rh, "{}", true);
                if (rf.status >= 200 && rf.status < 300) {
                    res = httpReq(ctx, m, u, h, body, true);
                }
            }
            return res;
        };

        HttpRes readRes = callMagnit.apply("GET " + cartUrl, null);
        if (readRes.status == 0) return makeFail(ctx, "net", 0, "Магнит: обрыв сети", null);
        if (readRes.status == 401 || readRes.status == 403) return makeFail(ctx, "auth", readRes.status, "Магнит: нет входа на сайте сети (" + readRes.status + ")", null);
        if (readRes.status != 200 || readRes.json == null || readRes.json.optJSONArray("items") == null)
            return makeFail(ctx, "read", readRes.status, "Магнит не вернул состав корзины", null);

        Map<String, Integer> lastCart = new HashMap<>();
        Map<String, String> offers = new HashMap<>();
        parseMagnitCart(readRes.json, lastCart, offers);

        JSONObject linesRes = new JSONObject();
        List<JSONObject> opsLines = new ArrayList<>();
        for (JSONObject ln : linesIn) {
            String sku = ln.optString("sku", "");
            if (sku.matches("^\\d+$")) opsLines.add(ln);
            else {
                JSONObject r = new JSONObject(); r.put("retry", true);
                linesRes.put(sku, r);
            }
        }
        Plan plan = computeOps(lastCart, opsLines, ownAt(input, lastCart), input.optJSONObject("want"), input.optBoolean("drop", false));
        for (String kSku : plan.kept) {
            linesRes.put(kSku, lineObj(true, "kept", 0, lastCart.getOrDefault(kSku, 0), 0, false, false, "", null));
        }

        Set<String> inSet = new HashSet<>();
        for (Op op : plan.set) inSet.add(op.sku);
        List<Op> drops = new ArrayList<>();
        List<Op> zeroOps = new ArrayList<>();
        List<Op> setOps = new ArrayList<>(plan.set);
        for (Op d : plan.drops) {
            if (inSet.contains(d.sku)) continue;
            drops.add(d);
            if (d.to == 0) zeroOps.add(d);
            else setOps.add(d);
        }

        if (!setOps.isEmpty()) {
            JSONArray bodyItems = new JSONArray();
            for (Op op : setOps) {
                JSONObject it = new JSONObject();
                it.put("goodId", op.sku);
                it.put("offerId", offers.getOrDefault(op.sku, op.sku));
                it.put("qnty", op.to);
                bodyItems.put(it);
            }
            JSONObject body = new JSONObject();
            body.put("items", bodyItems);
            HttpRes wr = callMagnit.apply("PUT " + cartUrl, body.toString());
            if (wr.status == 0) return makeFail(ctx, "net", 0, "Магнит: обрыв сети", lastCart);
            if (wr.status == 401 || wr.status == 403) return makeFail(ctx, "auth", wr.status, "Магнит: нет входа (" + wr.status + ")", lastCart);
            if (wr.status >= 300 || wr.json == null || wr.json.optJSONArray("items") == null)
                return unconfirmed(ctx, lastCart);
            lastCart.clear();
            parseMagnitCart(wr.json, lastCart, offers);
            List<String> calls = Collections.singletonList(formatCall("PUT", cartUrl, wr));
            for (Op op : plan.set) {
                int q = lastCart.getOrDefault(op.sku, 0);
                boolean landed = q >= op.to;
                linesRes.put(op.sku, lineObj(landed, "request", Math.max(0, q - op.from), q, 0, false, false,
                        landed ? "" : (q > op.from ? "сеть положила " + q + " из " + op.to : "сеть не положила"), calls));
            }
        }
        if (!zeroOps.isEmpty() && !isSuperseded(ctx.key)) {
            JSONArray bodyItems = new JSONArray();
            for (Op op : zeroOps) {
                JSONObject it = new JSONObject();
                it.put("goodId", op.sku);
                it.put("offerId", offers.getOrDefault(op.sku, op.sku));
                it.put("qnty", 0);
                bodyItems.put(it);
            }
            JSONObject body = new JSONObject();
            body.put("items", bodyItems);
            HttpRes zr = callMagnit.apply("PUT " + cartUrl, body.toString());
            if (ctx.skippedSuperseded) return interruptedCart(ctx, lastCart, linesRes);
            if (zr.status == 401 || zr.status == 403)
                return makeFail(ctx, "auth", zr.status, "Магнит: войдите в магазин заново", lastCart);
            if (zr.status < 200 || zr.status >= 300 || zr.json == null || zr.json.optJSONArray("items") == null)
                return unconfirmed(ctx, lastCart);
            lastCart.clear();
            parseMagnitCart(zr.json, lastCart, offers);
        }

        if (isSuperseded(ctx.key)) return interruptedCart(ctx, lastCart, linesRes);

        // Preview для итога, доставки, сборки, минималки и наличия
        JSONObject total = null;
        JSONObject meta = new JSONObject();
        HttpRes prev = callMagnit.apply("GET " + previewUrl, null);
        boolean prevOk = prev.status >= 200 && prev.status < 300 && prev.json != null;
        if (prevOk) {
            JSONObject s = prev.json.optJSONObject("summary");
            if (s != null && s.has("totalFinalPrice")) {
                double delivery = 0, serviceFee = 0;
                for (String keyArr : new String[]{"prices", "additionalPrices"}) {
                    JSONArray pr = s.optJSONArray(keyArr);
                    if (pr == null) continue;
                    for (int i = 0; i < pr.length(); i++) {
                        JSONObject r = pr.optJSONObject(i);
                        if (r == null || !r.has("value")) continue;
                        String title = r.optString("title", "");
                        double v = r.optDouble("value", 0);
                        if (DELIVERY_TITLE.matcher(title).find()) delivery += v;
                        else if (SERVICE_TITLE.matcher(title).find()) serviceFee += v;
                    }
                }
                double base = s.optDouble("totalBasePrice", 0);
                double goods = s.optDouble("itemsTotalSalePrice", 0);
                total = new JSONObject();
                total.put("amount", s.optDouble("totalFinalPrice", 0) / 100.0);
                total.put("goods", goods / 100.0);
                total.put("base", base / 100.0);
                total.put("discount", Math.max(0, base - goods) / 100.0);
                total.put("delivery", delivery / 100.0);
                total.put("count", s.optInt("itemsCount", 0));
                total.put("path", "/webgate/v1/checkout/preview");
                if (serviceFee > 0) meta.put("service", serviceFee / 100.0);
                double minM = s.has("minOrderPrice") ? s.optDouble("minOrderPrice", 0)
                        : (s.has("minimalOrderPrice") ? s.optDouble("minimalOrderPrice", 0) : s.optDouble("minOrderAmount", 0));
                if (minM > 0) meta.put("min_order", minM / 100.0);
                double freeM = s.has("freeDeliveryPrice") ? s.optDouble("freeDeliveryPrice", 0) : s.optDouble("freeDeliveryThreshold", 0);
                if (freeM > 0) meta.put("free_delivery_from", freeM / 100.0);
                if (s.has("bonusesAvailable") && s.optDouble("bonusesAvailable", -1) >= 0) {
                    meta.put("points", s.optDouble("bonusesAvailable"));
                }
            }
            Set<String> known = new HashSet<>(lastCart.keySet());
            Iterator<String> lk = linesRes.keys();
            while (lk.hasNext()) known.add(lk.next());
            Set<String> gone = new HashSet<>();
            walkMagnitGone(prev.json, known, gone, false, 0);
            for (String gs : gone) {
                JSONObject lr = linesRes.optJSONObject(gs);
                if (lr != null && !lr.optBoolean("retry", false)) {
                    lr.put("ok", false);
                    lr.put("gone", true);
                    lr.put("why", "нет в наличии у сети");
                }
            }
        }

        // Сверка наличия после preview (если клали позиции)
        if (!plan.set.isEmpty() && prevOk && ctx.elapsed() < 20_000L) {
            HttpRes after = callMagnit.apply("GET " + cartUrl, null);
            if (after.status >= 200 && after.status < 300 && after.json != null && after.json.optJSONArray("items") != null) {
                lastCart.clear();
                parseMagnitCart(after.json, lastCart, offers);
                boolean filled = false;
                for (Integer v : lastCart.values()) if (v != null && v > 0) { filled = true; break; }
                for (Op was : plan.set) {
                    JSONObject seen = linesRes.optJSONObject(was.sku);
                    int now = lastCart.getOrDefault(was.sku, 0);
                    if (seen == null || now >= was.to) continue;
                    seen.put("q", now);
                    seen.put("put", Math.max(0, now - was.from));
                    if (!seen.optBoolean("ok", false)) continue;
                    seen.put("ok", false);
                    seen.put("gone", filled && now == 0);
                    seen.put("why", !filled ? "сеть обнулила корзину при расчёте заказа"
                            : (now == 0 ? "нет в наличии у сети" : "сеть оставила " + now + " из " + was.to));
                }
            }
        }

        if (!confirmedDrops(drops, lastCart)) return unconfirmed(ctx, lastCart);
        int dropped = 0;
        for (Op d : drops) dropped += d.from - d.to;
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("ms", ctx.elapsed());
        out.put("lines", linesRes);
        out.put("cart", mapToJson(lastCart));
        out.put("dropped", dropped);
        if (total != null) out.put("total", total);
        out.put("meta", meta);
        out.put("place", service + "/" + kind + "/" + shop + "/" + deliveryType);
        out.put("tpl", false);
        return out;
    }

    private static String magnitService(String kind) {
        if ("MM".equals(kind) || "MM_MINI".equals(kind)) return "express";
        if ("DARKSTORE".equals(kind)) return "express";
        if ("GM".equals(kind)) return "hyper";
        if ("MK".equals(kind)) return "cosmetic";
        return null;
    }

    private static void parseMagnitCart(JSONObject json, Map<String, Integer> cart, Map<String, String> offers) {
        JSONArray items = json.optJSONArray("items");
        if (items == null) return;
        for (int i = 0; i < items.length(); i++) {
            JSONObject it = items.optJSONObject(i);
            if (it == null) continue;
            String id = it.has("goodId") && !it.isNull("goodId") ? String.valueOf(it.opt("goodId"))
                    : (it.has("offerId") && !it.isNull("offerId") ? String.valueOf(it.opt("offerId")) : "");
            if (id.isEmpty()) continue;
            int q = packs(it, "qnty", 1);
            if (q != 0) cart.put(id, q);
            String offer = it.has("offerId") && !it.isNull("offerId") ? String.valueOf(it.opt("offerId")) : id;
            offers.put(id, offer);
        }
    }

    private static void walkMagnitGone(Object node, Set<String> skus, Set<String> gone, boolean under, int depth) {
        if (node == null || depth > 8) return;
        if (node instanceof JSONObject) {
            JSONObject o = (JSONObject) node;
            String id = o.has("goodId") && !o.isNull("goodId") ? String.valueOf(o.opt("goodId"))
                    : (o.has("offerId") && !o.isNull("offerId") ? String.valueOf(o.opt("offerId")) : null);
            if (id != null && skus.contains(id) && o.has("available") && !o.optBoolean("available", true)) {
                gone.add(id);
            }
            Iterator<String> it = o.keys();
            while (it.hasNext()) {
                String k = it.next();
                Object v = o.opt(k);
                if (under && (v instanceof String || v instanceof Number) && skus.contains(String.valueOf(v))) {
                    gone.add(String.valueOf(v));
                } else if (v instanceof JSONObject || v instanceof JSONArray) {
                    walkMagnitGone(v, skus, gone, under || MAGNIT_OUT.matcher(k).find(), depth + 1);
                }
            }
        } else if (node instanceof JSONArray) {
            JSONArray a = (JSONArray) node;
            for (int i = 0; i < a.length(); i++) {
                Object v = a.opt(i);
                if (under && (v instanceof String || v instanceof Number) && skus.contains(String.valueOf(v))) {
                    gone.add(String.valueOf(v));
                } else {
                    walkMagnitGone(v, skus, gone, under, depth + 1);
                }
            }
        }
    }

    // ═══════════════════════════════════════════════════════════════
    // 2. METRO (GraphQL orderDraft / saveOrderDraft)
    // ═══════════════════════════════════════════════════════════════

    private JSONObject runMetro(RunCtx ctx, JSONObject input, List<JSONObject> linesIn) throws Exception {
        String origin = "https://online.metro-cc.ru";
        String storeId = unquoteCookie(getCookie(origin, "metroStoreId"));
        if (storeId == null || !storeId.matches("^\\d+$")) {
            return makeFail(ctx, "address", 0, "METRO: выберите торговый центр на сайте сети", null);
        }
        String token = prefs.getString("metro_token", "");
        if (token.isEmpty()) {
            token = fetchMetroToken(ctx, origin);
            if (token.isEmpty()) return makeFail(ctx, "auth", 0, "METRO: не удалось получить токен витрины", null);
            prefs.edit().putString("metro_token", token).apply();
        }

        final String fStore = storeId;
        String[] tokRef = {token};

        java.util.function.Function<JSONObject, HttpRes> gql = (payload) -> {
            ctx.pacedMs += pace(ctx.chain, ctx.pauseMs, ctx.burst, ctx.deadlineAt);
            Map<String, String> h = new HashMap<>();
            h.put("Accept", "application/json");
            h.put("Content-Type", "application/json");
            h.put("Origin", origin);
            h.put("Referer", origin + "/");
            h.put("X-Config-Token", tokRef[0]);
            h.put("x-store-id", fStore);
            HttpRes r = httpReq(ctx, "POST", METRO_GRAPH, h, payload.toString(), true);
            if (r.status == 401 || r.status == 403) {
                String fresh = fetchMetroToken(ctx, origin);
                if (!fresh.isEmpty() && !fresh.equals(tokRef[0])) {
                    tokRef[0] = fresh;
                    prefs.edit().putString("metro_token", fresh).apply();
                    h.put("X-Config-Token", fresh);
                    r = httpReq(ctx, "POST", METRO_GRAPH, h, payload.toString(), true);
                }
            }
            return r;
        };

        JSONObject readBody = new JSONObject();
        readBody.put("query", "query { orderDraft { " + METRO_DRAFT + " } }");
        HttpRes rr = gql.apply(readBody);
        if (rr.status == 0) return makeFail(ctx, "net", 0, "METRO: обрыв сети", null);
        if (rr.status == 401 || rr.status == 403) return makeFail(ctx, "auth", rr.status, "METRO: нет входа (" + rr.status + ")", null);
        JSONObject draft = rr.json != null && rr.json.optJSONObject("data") != null
                ? rr.json.optJSONObject("data").optJSONObject("orderDraft") : null;
        if (rr.status != 200 || !metroDraftReady(rr.json, draft))
            return makeFail(ctx, "read", rr.status, "METRO не вернул состав корзины", null);

        Map<String, Integer> lastCart = new HashMap<>();
        Map<String, Double> prices = new HashMap<>();
        Set<String> gone = new HashSet<>();
        JSONObject total = parseMetroDraft(draft, lastCart, prices, gone);

        JSONObject linesRes = new JSONObject();
        List<JSONObject> opsLines = new ArrayList<>();
        for (JSONObject ln : linesIn) {
            String sku = ln.optString("sku", "");
            if (sku.matches("^\\d+$")) opsLines.add(ln);
            else {
                JSONObject r = new JSONObject(); r.put("retry", true);
                linesRes.put(sku, r);
            }
        }
        Plan plan = computeOps(lastCart, opsLines, ownAt(input, lastCart), input.optJSONObject("want"), input.optBoolean("drop", false));
        for (String kSku : plan.kept) {
            linesRes.put(kSku, lineObj(!gone.contains(kSku), "kept", 0, lastCart.getOrDefault(kSku, 0),
                    prices.getOrDefault(kSku, 0.0), gone.contains(kSku), false,
                    gone.contains(kSku) ? "нет в наличии у сети" : "", null));
        }

        Set<String> inSet = new HashSet<>();
        for (Op op : plan.set) inSet.add(op.sku);
        List<Op> drops = new ArrayList<>();
        List<Op> writeOps = new ArrayList<>(plan.set);
        for (Op d : plan.drops) {
            if (!inSet.contains(d.sku)) {
                drops.add(d);
                writeOps.add(d);
            }
        }

        if (!writeOps.isEmpty()) {
            JSONArray prods = new JSONArray();
            for (Op op : writeOps) {
                JSONObject p = new JSONObject();
                p.put("article", Integer.parseInt(op.sku));
                p.put("quantity", op.to);
                prods.put(p);
            }
            JSONObject vars = new JSONObject();
            vars.put("input", new JSONObject().put("products", prods));
            JSONObject mut = new JSONObject();
            mut.put("query", "mutation kzSave($input: OrderDraftInput) { saveOrderDraft(input: $input) { " + METRO_DRAFT + " } }");
            mut.put("variables", vars);
            HttpRes wr = gql.apply(mut);
            if (wr.status == 0) return makeFail(ctx, "net", 0, "METRO: обрыв сети", lastCart);
            if (wr.status == 401 || wr.status == 403) return makeFail(ctx, "auth", wr.status, "METRO: нет входа (" + wr.status + ")", lastCart);
            if (wr.text != null && wr.text.contains("order_type_empty")) {
                return makeFail(ctx, "address", wr.status, "METRO: выберите доставку или самовывоз на сайте сети", lastCart);
            }
            JSONObject nextDraft = wr.json != null && wr.json.optJSONObject("data") != null
                    ? wr.json.optJSONObject("data").optJSONObject("saveOrderDraft") : null;
            if (wr.status != 200 || !metroDraftReady(wr.json, nextDraft)) return unconfirmed(ctx, lastCart);
            lastCart.clear(); prices.clear(); gone.clear();
            total = parseMetroDraft(nextDraft, lastCart, prices, gone);
            List<String> calls = Collections.singletonList(formatCall("POST", METRO_GRAPH, wr));
            for (Op op : plan.set) {
                int q = lastCart.getOrDefault(op.sku, 0);
                boolean isGone = gone.contains(op.sku);
                boolean landed = q >= op.to && !isGone;
                linesRes.put(op.sku, lineObj(landed, "request", Math.max(0, q - op.from), q,
                        prices.getOrDefault(op.sku, 0.0), isGone, false,
                        landed ? "" : (isGone ? "нет в наличии у сети" : (q > op.from ? "сеть положила " + q + " из " + op.to : "сеть не положила")),
                        calls));
            }
        }
        int dropped = 0;
        if (!confirmedDrops(drops, lastCart)) return unconfirmed(ctx, lastCart);
        for (Op d : drops) dropped += d.from - d.to;

        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("ms", ctx.elapsed());
        out.put("lines", linesRes);
        out.put("cart", mapToJson(lastCart));
        out.put("dropped", dropped);
        if (total != null) out.put("total", total);
        out.put("tpl", false);
        return out;
    }

    private String fetchMetroToken(RunCtx ctx, String origin) {
        HttpRes r = httpReq(ctx, "GET", origin + "/kz-metro-config", null, null, true);
        if (r.text == null || r.text.isEmpty()) return "";
        Matcher m = METRO_TOKEN_RE.matcher(r.text);
        return m.find() ? m.group(1) : "";
    }

    private static boolean metroDraftReady(JSONObject body, JSONObject draft) {
        if (body == null || draft == null) return false;
        JSONArray errors = body.optJSONArray("errors");
        JSONObject basket = draft.optJSONObject("basket");
        return (errors == null || errors.length() == 0) && basket != null && basket.optJSONArray("products") != null;
    }

    private static JSONObject parseMetroDraft(JSONObject draft, Map<String, Integer> cart,
                                              Map<String, Double> prices, Set<String> gone) throws Exception {
        JSONObject basket = draft.optJSONObject("basket");
        if (basket != null) {
            JSONArray prods = basket.optJSONArray("products");
            if (prods != null) {
                for (int i = 0; i < prods.length(); i++) {
                    JSONObject p = prods.optJSONObject(i);
                    if (p == null || !p.has("article")) continue;
                    String sku = String.valueOf(p.opt("article"));
                    int q = packs(p, "quantity", 1);
                    if (q != 0) cart.put(sku, q);
                    double pr = p.optDouble("price", 0);
                    if (pr > 0) prices.put(sku, pr / 100.0);
                }
            }
        }
        JSONArray oos = draft.optJSONArray("out_of_stock");
        if (oos != null) {
            for (int i = 0; i < oos.length(); i++) {
                JSONObject o = oos.optJSONObject(i);
                if (o != null && o.has("article")) gone.add(String.valueOf(o.opt("article")));
            }
        }
        JSONObject t = draft.optJSONObject("totals");
        if (t != null && t.optInt("products_count", 0) > 0) {
            JSONObject tot = new JSONObject();
            tot.put("amount", t.optDouble("total_amount", 0) / 100.0);
            tot.put("goods", t.optDouble("products_price", 0) / 100.0);
            tot.put("base", 0);
            tot.put("discount", 0);
            tot.put("delivery", t.optDouble("delivery_price", 0) / 100.0);
            tot.put("count", t.optInt("products_count", 0));
            tot.put("path", "/graphql");
            return tot;
        }
        return null;
    }

    // ═══════════════════════════════════════════════════════════════
    // 3. ПЕРЕКРЁСТОК (/api/customer/1.4.1.0/basket)
    // ═══════════════════════════════════════════════════════════════

    private JSONObject runPerekrestok(RunCtx ctx, JSONObject input, List<JSONObject> linesIn) throws Exception {
        String origin = "https://www.perekrestok.ru";
        String rawSession = getCookie(origin, "session");
        if (rawSession == null || rawSession.isEmpty()) {
            return makeFail(ctx, "auth", 0, "Перекрёсток: нет входа на сайте сети", null);
        }
        JSONObject sess;
        try {
            sess = new JSONObject(URLDecoder.decode(rawSession, "UTF-8"));
        } catch (Exception e) {
            return makeFail(ctx, "auth", 0, "Перекрёсток: нет входа на сайте сети", null);
        }
        String token = sess.optString("accessToken", "");
        String dev = sess.optJSONObject("device") != null ? sess.optJSONObject("device").optString("uuid", "") : "";
        if (token.isEmpty()) return makeFail(ctx, "auth", 0, "Перекрёсток: нет входа на сайте сети", null);

        java.util.function.Function<Boolean, Map<String, String>> hdrs = (hasBody) -> {
            Map<String, String> h = new HashMap<>();
            h.put("Accept", "application/json, text/plain, */*");
            h.put("Authorization", "Bearer " + token);
            h.put("Origin", origin);
            h.put("Referer", origin + "/");
            if (!dev.isEmpty()) h.put("X-Device-Id", dev);
            if (hasBody) h.put("Content-Type", "application/json");
            return h;
        };

        String baseUrl = origin + "/api/customer/1.4.1.0/basket";
        ctx.pacedMs += pace(ctx.chain, ctx.pauseMs, ctx.burst, ctx.deadlineAt);
        HttpRes rr = httpReq(ctx, "GET", baseUrl, hdrs.apply(false), null, true);
        if (rr.status == 0) return makeFail(ctx, "net", 0, "Перекрёсток: обрыв сети", null);
        if (rr.status == 401) return makeFail(ctx, "auth", 401, "Перекрёсток: 401", null);
        if (rr.status == 403 || rr.status == 429) return makeFail(ctx, "wall", rr.status, "Перекрёсток: защита сети (" + rr.status + ")", null);
        if (rr.status >= 400 || rr.json == null) return makeFail(ctx, "read", rr.status, "Перекрёсток: " + errText(rr), null);

        Map<String, Integer> lastCart = new HashMap<>();
        Map<String, Double> prices = new HashMap<>();
        Map<String, Integer> quantums = new HashMap<>();
        Set<String> gone = new HashSet<>();
        JSONObject meta = new JSONObject();
        JSONObject lastTotal = parsePerek(rr.json, lastCart, prices, quantums, gone, meta);
        if (!perekBasket(rr)) {
            return makeFail(ctx, "read", rr.status, "Перекрёсток: ответ не корзина", null);
        }

        Plan plan = computeOps(lastCart, linesIn, ownAt(input, lastCart), input.optJSONObject("want"), input.optBoolean("drop", false));
        JSONObject linesRes = new JSONObject();
        for (String kSku : plan.kept) {
            boolean isGone = gone.contains(kSku);
            linesRes.put(kSku, lineObj(!isGone, "kept", 0, lastCart.getOrDefault(kSku, 0),
                    prices.getOrDefault(kSku, 0.0), isGone, false, isGone ? "нет в наличии у сети" : "", null));
        }

        for (Op op : plan.set) {
            if (isSuperseded(ctx.key)) return interruptedCart(ctx, lastCart, linesRes);
            List<String> calls = new ArrayList<>();
            int have = op.from;
            if (have == 0) {
                ctx.pacedMs += pace(ctx.chain, ctx.pauseMs, ctx.burst, ctx.deadlineAt);
                String plusUrl = baseUrl + "/plu" + op.sku + "/plus";
                HttpRes pr = httpReq(ctx, "PUT", plusUrl, hdrs.apply(true), "{}", true);
                if (ctx.skippedSuperseded) return interruptedCart(ctx, lastCart, linesRes);
                calls.add(formatCall("PUT", plusUrl, pr));
                if (pr.status == 401) return makeFail(ctx, "auth", 401, "Перекрёсток: 401", lastCart);
                if (pr.status == 0) return makeFail(ctx, "net", 0, "Перекрёсток: обрыв сети", lastCart);
                if (pr.status == 403 || pr.status == 429) return makeFail(ctx, "wall", pr.status, "Перекрёсток: защита (" + pr.status + ")", lastCart);
                if (pr.status >= 500) return makeFail(ctx, "write", pr.status, "Перекрёсток: запись не подтверждена", lastCart);
                if (pr.status >= 400) {
                    String why = errText(pr);
                    linesRes.put(op.sku, lineObj(false, "request", 0, 0, 0, "нет в наличии".equals(why), false, why, calls));
                    continue;
                }
                if (!perekBasket(pr)) return unconfirmed(ctx, lastCart);
                lastCart.clear(); prices.clear(); quantums.clear(); gone.clear();
                lastTotal = parsePerek(pr.json, lastCart, prices, quantums, gone, meta);
                have = lastCart.getOrDefault(op.sku, 0);
                if (have <= 0) {
                    linesRes.put(op.sku, lineObj(false, "request", 0, 0, 0, true, false, "магазин не добавил товар", calls));
                    continue;
                }
                linesRes.put(op.sku, lineObj(true, "request", have, have, prices.getOrDefault(op.sku, 0.0),
                        false, false, "", calls));
            }
            if (op.to > have) {
                int qtm = quantums.getOrDefault(op.sku, 1000);
                ctx.pacedMs += pace(ctx.chain, ctx.pauseMs, ctx.burst, ctx.deadlineAt);
                String amtUrl = baseUrl + "/plu" + op.sku + "/amount";
                JSONObject b = new JSONObject(); b.put("amount", op.to * qtm);
                HttpRes ar = httpReq(ctx, "PUT", amtUrl, hdrs.apply(true), b.toString(), true);
                if (ctx.skippedSuperseded) return interruptedCart(ctx, lastCart, linesRes);
                calls.add(formatCall("PUT", amtUrl, ar));
                if (ar.status == 401) return makeFail(ctx, "auth", 401, "Перекрёсток: 401", lastCart);
                if (ar.status == 0) return makeFail(ctx, "net", 0, "Перекрёсток: обрыв сети", lastCart);
                if (ar.status == 403 || ar.status == 429) return makeFail(ctx, "wall", ar.status, "Перекрёсток: защита (" + ar.status + ")", lastCart);
                if (ar.status >= 500) return makeFail(ctx, "write", ar.status, "Перекрёсток: запись не подтверждена", lastCart);
                if (ar.status < 400) {
                    if (!perekBasket(ar)) return unconfirmed(ctx, lastCart);
                    lastCart.clear(); prices.clear(); quantums.clear(); gone.clear();
                    lastTotal = parsePerek(ar.json, lastCart, prices, quantums, gone, meta);
                }
            }
            int q = lastCart.getOrDefault(op.sku, 0);
            boolean isGone = gone.contains(op.sku);
            boolean landed = q >= op.to && !isGone;
            linesRes.put(op.sku, lineObj(landed, "request", Math.max(0, q - op.from), q,
                    prices.getOrDefault(op.sku, 0.0), isGone, false,
                    landed ? "" : (isGone ? "нет в наличии" : "сеть положила " + q + " из " + op.to), calls));
        }

        int dropped = 0;
        for (Op d : plan.drops) {
            if (isSuperseded(ctx.key)) return interruptedCart(ctx, lastCart, linesRes);
            ctx.pacedMs += pace(ctx.chain, ctx.pauseMs, ctx.burst, ctx.deadlineAt);
            HttpRes changed;
            if (d.to == 0) {
                changed = httpReq(ctx, "DELETE", baseUrl + "/item/plu" + d.sku, hdrs.apply(false), null, true);
            } else {
                int qtm = quantums.getOrDefault(d.sku, 1000);
                JSONObject b = new JSONObject().put("amount", d.to * qtm);
                changed = httpReq(ctx, "PUT", baseUrl + "/plu" + d.sku + "/amount", hdrs.apply(true), b.toString(), true);
            }
            if (ctx.skippedSuperseded) return interruptedCart(ctx, lastCart, linesRes);
            if (changed.status == 401)
                return makeFail(ctx, "auth", 401, "Перекрёсток: войдите в магазин заново", lastCart);
            if (changed.status == 403 || changed.status == 429) return makeFail(ctx, "wall", changed.status, "Перекрёсток: защита (" + changed.status + ")", lastCart);
            if (changed.status >= 500) return makeFail(ctx, "write", changed.status, "Перекрёсток: запись не подтверждена", lastCart);
            if (changed.status < 200 || changed.status >= 300) return unconfirmed(ctx, lastCart);
            // Успешный DELETE без тела не говорит о количестве. Один раз читаем корзину.
            if (!perekBasket(changed)) {
                ctx.pacedMs += pace(ctx.chain, ctx.pauseMs, ctx.burst, ctx.deadlineAt);
                changed = httpReq(ctx, "GET", baseUrl, hdrs.apply(false), null, true);
                if (changed.status == 403 || changed.status == 429) return makeFail(ctx, "wall", changed.status, "Перекрёсток: защита (" + changed.status + ")", lastCart);
                if (changed.status >= 500) return makeFail(ctx, "write", changed.status, "Перекрёсток: запись не подтверждена", lastCart);
                if (!perekBasket(changed)) return unconfirmed(ctx, lastCart);
            }
            lastCart.clear(); prices.clear(); quantums.clear(); gone.clear();
            lastTotal = parsePerek(changed.json, lastCart, prices, quantums, gone, meta);
            if (lastCart.getOrDefault(d.sku, 0) != d.to) return unconfirmed(ctx, lastCart);
            dropped += d.from - d.to;
        }
        if (!confirmedDrops(plan.drops, lastCart)) return unconfirmed(ctx, lastCart);

        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("ms", ctx.elapsed());
        out.put("lines", linesRes);
        out.put("cart", mapToJson(lastCart));
        out.put("dropped", dropped);
        if (lastTotal != null) out.put("total", lastTotal);
        out.put("meta", meta);
        return out;
    }

    private static boolean perekBasket(HttpRes res) {
        JSONObject content = res.json == null ? null : res.json.optJSONObject("content");
        return res.status >= 200 && res.status < 300 && content != null && content.optJSONArray("items") != null;
    }

    private static JSONObject parsePerek(JSONObject json, Map<String, Integer> cart, Map<String, Double> prices,
                                         Map<String, Integer> quantums, Set<String> gone, JSONObject meta) throws Exception {
        // При новом ответе прежняя плата не подтверждена, пока её строка не найдена снова.
        meta.remove("service");
        JSONObject c = json.optJSONObject("content");
        if (c == null) return null;
        JSONArray list = c.optJSONArray("items");
        if (list != null) {
            for (int i = 0; i < list.length(); i++) {
                JSONObject it = list.optJSONObject(i);
                if (it == null) continue;
                JSONObject prod = it.optJSONObject("product");
                JSONObject md = prod != null ? prod.optJSONObject("masterData") : null;
                if (md == null || !md.has("plu")) continue;
                String sku = String.valueOf(md.opt("plu"));
                int qtm = Math.max(1, md.optInt("quantum", 1000));
                int q = packs(it, "amount", qtm);
                double price = q > 0 ? (it.optDouble("cost", 0) / q / 100.0) : 0;
                cart.put(sku, q);
                prices.put(sku, price);
                quantums.put(sku, qtm);
                if (!"ok".equals(it.optString("state", "ok"))) gone.add(sku);
            }
        }
        JSONObject inv = c.optJSONObject("invoice");
        if (inv != null) {
            double minRaw = c.has("minimalOrderAmount") ? c.optDouble("minimalOrderAmount", 0) : inv.optDouble("minimalOrderAmount", 0);
            if (minRaw > 0) meta.put("min_order", minRaw / 100.0);
            double freeRaw = inv.has("freeDeliveryThreshold") ? inv.optDouble("freeDeliveryThreshold", 0) : c.optDouble("freeDeliveryAmount", 0);
            if (freeRaw > 0) meta.put("free_delivery_from", freeRaw / 100.0);
            int count = inv.optInt("itemNumber", 0);
            if (count > 0) {
                // Сумма уже входит в paymentAmount; разбивку берём только из одной подписанной строки.
                JSONArray details = inv.optJSONArray("details");
                int packingRows = 0;
                double packingKopecks = 0;
                if (details != null) for (int i = 0; i < details.length(); i++) {
                    JSONObject line = details.optJSONObject(i);
                    if (line == null || !"Сборка и упаковка".equalsIgnoreCase(line.optString("title", "").trim())) continue;
                    packingRows++;
                    Object value = line.opt("value");
                    packingKopecks = value instanceof Number ? ((Number) value).doubleValue() : 0;
                }
                if (packingRows == 1 && Double.isFinite(packingKopecks) && packingKopecks > 0)
                    meta.put("service", packingKopecks / 100.0);
                JSONObject tot = new JSONObject();
                tot.put("amount", inv.optDouble("paymentAmount", 0) / 100.0);
                tot.put("goods", inv.optDouble("cost", 0) / 100.0);
                tot.put("base", inv.optDouble("grossCost", 0) / 100.0);
                tot.put("discount", inv.optDouble("discountValue", 0) / 100.0);
                tot.put("delivery", inv.optDouble("deliveryCost", 0) / 100.0);
                tot.put("count", count);
                tot.put("path", "/api/customer/1.4.1.0/basket");
                return tot;
            }
        }
        return null;
    }

    // ═══════════════════════════════════════════════════════════════
    // 4. САМОКАТ (api-web.samokat.ru + /api/auth/session JWT)
    // ═══════════════════════════════════════════════════════════════

    private static boolean samokatCustomer(String token) {
        // Только отличаем гостя от покупателя. Действительность сессии проверяет сама сеть.
        try {
            String[] parts = token.split("\\.");
            if (parts.length != 3) return false;
            byte[] data = android.util.Base64.decode(parts[1], android.util.Base64.URL_SAFE | android.util.Base64.NO_WRAP);
            JSONObject user = new JSONObject(new String(data, StandardCharsets.UTF_8)).optJSONObject("user");
            if (user == null || user.isNull("userType")) return false;
            String type = user.optString("userType", "").trim();
            return !type.isEmpty() && !"ANONYMOUS".equalsIgnoreCase(type);
        } catch (Exception ignored) {
            return false;
        }
    }

    private static JSONObject samokatPoint(JSONObject addr) throws Exception {
        if (addr == null) return null;
        JSONObject nested = addr.optJSONObject("coordinates");
        double lat = addr.optDouble("lat", nested == null ? 0 : nested.optDouble("latitude", 0));
        double lon = addr.optDouble("lon", nested == null ? 0 : nested.optDouble("longitude", 0));
        if (!(Math.abs(lat) <= 90 && Math.abs(lon) <= 180) || lat == 0 || lon == 0) return null;
        return addr.put("lat", lat).put("lon", lon);
    }

    private static double samokatDistance(JSONObject a, JSONObject b) throws Exception {
        double dy = Math.toRadians(a.getDouble("lat") - b.getDouble("lat"));
        double dx = Math.toRadians(a.getDouble("lon") - b.getDouble("lon"))
                * Math.cos(Math.toRadians((a.getDouble("lat") + b.getDouble("lat")) / 2));
        return 6371000 * Math.hypot(dx, dy);
    }

    private static String samokatShop(HttpRes response) {
        JSONArray shops = response.json == null ? null : response.json.optJSONArray("showcases");
        if (shops == null) {
            try { shops = new JSONArray(response.text); }
            catch (Exception ignored) { return ""; }
        }
        for (String type : new String[]{"MINIMARKET", "SUPERMARKET", ""}) {
            for (int i = 0; i < shops.length(); i++) {
                JSONObject shop = shops.optJSONObject(i);
                if (shop == null || (!type.isEmpty() && !type.equals(shop.optString("type")))) continue;
                String field = shop.isNull("showcaseId") ? "id" : "showcaseId";
                if (!shop.isNull(field) && !shop.optString(field, "").isEmpty()) return shop.optString(field);
            }
        }
        return "";
    }

    private static void selectSamokatAddress(String origin, JSONObject address) throws Exception {
        JSONObject picked = new JSONObject();
        for (String key : new String[]{"id", "region", "city", "settlement", "street", "place", "livingArea",
                "district", "division", "house", "block", "lat", "lon"}) picked.put(key, address.opt(key));
        for (String key : new String[]{"flat", "entrance", "intercom", "floor", "comment"})
            picked.put(key, address.isNull(key) ? "" : address.opt(key));
        CookieManager cm = CookieManager.getInstance();
        cm.setCookie(origin, "SELECTED_ADDRESS_KEY=" + URLEncoder.encode(picked.toString(), "UTF-8").replace("+", "%20")
                + "; path=/; max-age=31536000; secure");
        cm.flush();
    }

    private JSONObject runSamokat(RunCtx ctx, JSONObject input, List<JSONObject> linesIn) throws Exception {
        String origin = "https://samokat.ru";
        // Вход и адрес могут поменяться в окне магазина между двумя сборками.
        // Витрина из настроек старой версии к покупателю и адресу не привязана.
        ctx.pacedMs += pace(ctx.chain, ctx.pauseMs, ctx.burst, ctx.deadlineAt);
        HttpRes sr = httpReq(ctx, "GET", origin + "/api/auth/session", null, null, true);
        if (sr.status != 200 && sr.status != 401)
            return makeFail(ctx, "net", sr.status, "Самокат: не удалось проверить вход", null);
        String token = sr.json == null ? "" : sr.json.optString("accessToken", "");
        if (sr.status == 401 || !samokatCustomer(token))
            return makeFail(ctx, "auth", 401, "Самокат: войдите в магазин под своим номером", null);
        String devId = prefs.getString("samokat_device_id", "");
        if (devId.isEmpty()) {
            devId = UUID.randomUUID().toString();
            prefs.edit().putString("samokat_device_id", devId).apply();
        }
        final String fTok = token, fDev = devId;

        java.util.function.Function<Boolean, Map<String, String>> hdrs = (hasBody) -> {
            Map<String, String> h = new HashMap<>();
            h.put("Accept", "application/json");
            h.put("Authorization", "Bearer " + fTok);
            h.put("Origin", origin);
            h.put("Referer", origin + "/");
            h.put("X-Application-Platform", "mWeb");
            h.put("deviceid", fDev);
            h.put("X-Device-Uid", fDev);
            if (hasBody) h.put("Content-Type", "application/json");
            return h;
        };

        String selectedKey = unquoteCookie(getCookie(origin, "SELECTED_ADDRESS_KEY"));
        JSONObject selected = null;
        if (selectedKey != null && selectedKey.startsWith("{")) {
            try {
                JSONObject saved = new JSONObject(selectedKey);
                selectedKey = saved.optString("id", "");
                selected = samokatPoint(saved);
            } catch (Exception ignored) { selectedKey = ""; }
        }
        JSONObject home = samokatPoint(input.optJSONObject("place"));
        JSONObject addr = selected;
        if (home != null || selected == null) {
            ctx.pacedMs += pace(ctx.chain, ctx.pauseMs, ctx.burst, ctx.deadlineAt);
            HttpRes prof = httpReq(ctx, "GET", SAMOKAT_API + "/users/profile", hdrs.apply(false), null, false);
            if (prof.status == 401) return makeFail(ctx, "auth", 401, "Самокат: войдите в магазин заново", null);
            if (prof.status != 200 || prof.json == null)
                return makeFail(ctx, "net", prof.status, "Самокат: не удалось прочитать адреса", null);
            JSONArray addrs = prof.json.optJSONArray("addresses");
            boolean byId = selectedKey != null && !selectedKey.isEmpty();
            addr = null;
            double nearest = SAMOKAT_NEAR_M;
            for (int i = 0; addrs != null && i < addrs.length(); i++) {
                JSONObject a = samokatPoint(addrs.optJSONObject(i));
                if (a == null) continue;
                if (home != null) {
                    double distance = samokatDistance(home, a);
                    if (distance <= nearest) { addr = a; nearest = distance; }
                } else if (byId) {
                    if (selectedKey.equals(a.optString("id", ""))) { addr = a; break; }
                } else if (addr == null || a.optLong("id", 0) > addr.optLong("id", 0)) {
                    addr = a;
                }
            }
        }
        if (addr == null) return makeFail(ctx, "address", 0, home == null
                ? "Самокат: выберите адрес доставки в магазине"
                : "Самокат: добавьте в магазине адрес, указанный в приложении", null);
        ctx.pacedMs += pace(ctx.chain, ctx.pauseMs, ctx.burst, ctx.deadlineAt);
        HttpRes sh = httpReq(ctx, "GET", String.format(Locale.US, SAMOKAT_API + "/showcases/list?lat=%.6f&lon=%.6f",
                addr.getDouble("lat"), addr.getDouble("lon")), hdrs.apply(false), null, false);
        if (sh.status == 401) return makeFail(ctx, "auth", 401, "Самокат: войдите в магазин заново", null);
        if (sh.status != 200) return makeFail(ctx, "net", sh.status, "Самокат: не удалось проверить зону доставки", null);
        String showcaseId = samokatShop(sh);
        if (showcaseId.isEmpty()) return makeFail(ctx, "address", sh.status, "Самокат не доставляет по выбранному адресу", null);
        if (home != null && !isSuperseded(ctx.key) && (selected == null || samokatDistance(addr, selected) > 1
                || !addr.optString("id").equals(selected.optString("id")))) selectSamokatAddress(origin, addr);

        // Read cart
        JSONObject getBody = new JSONObject();
        getBody.put("showcaseId", showcaseId);
        getBody.put("buyout", false);
        getBody.put("offerCode", "BASIC_OFFER");
        getBody.put("deliveryOption", "DELIVERY");
        getBody.put("embedProductsToResponse", true);
        ctx.pacedMs += pace(ctx.chain, ctx.pauseMs, ctx.burst, ctx.deadlineAt);
        HttpRes rr = httpReq(ctx, "POST", SAMOKAT_API + "/v2/carts/get", hdrs.apply(true), getBody.toString(), false);
        if (rr.status == 0) return makeFail(ctx, "net", 0, "Самокат: обрыв сети", null);
        if (rr.status == 401 || rr.status == 403) {
            return makeFail(ctx, "auth", rr.status, "Самокат: нет входа (" + rr.status + ")", null);
        }
        if (rr.status >= 400 || rr.json == null || rr.json.optJSONObject("cart") == null) {
            return makeFail(ctx, "read", rr.status, "Самокат: " + errText(rr), null);
        }

        Map<String, Integer> live = new HashMap<>();
        Map<String, String> keyToUuid = new HashMap<>();
        Map<String, Double> prices = new HashMap<>();
        Map<String, Integer> leftMap = new HashMap<>();
        Set<String> gone = new HashSet<>();
        JSONObject meta = new JSONObject();
        JSONObject cartJson = rr.json.optJSONObject("cart");
        if (cartJson.optJSONArray("products") == null)
            return makeFail(ctx, "verify", rr.status, "Самокат не вернул состав корзины. Проверьте её в магазине.", null);
        JSONObject total = parseSamokatCart(cartJson, live, keyToUuid, prices, leftMap, gone, meta);
        String cartId = cartJson.optString("cartId", "");
        int version = cartJson.optInt("version", 0);

        Plan plan = computeOps(live, linesIn, ownAt(input, live), input.optJSONObject("want"), input.optBoolean("drop", false));
        JSONObject linesRes = new JSONObject();
        for (String kSku : plan.kept) {
            boolean isGone = gone.contains(kSku);
            linesRes.put(kSku, lineObj(!isGone, "kept", 0, live.getOrDefault(kSku, 0),
                    prices.getOrDefault(kSku, 0.0), isGone, false, isGone ? "нет в наличии" : "", null));
        }

        // Resolve product UUIDs for new SKUs
        Map<String, String> lineUrls = new HashMap<>();
        for (JSONObject ln : linesIn) lineUrls.put(ln.optString("sku", ""), ln.optString("url", ""));
        List<Op> toWrite = new ArrayList<>();
        for (Op op : plan.set) {
            String uuid = keyToUuid.get(op.sku);
            String cacheKey = showcaseId + "/" + op.sku;
            if (uuid == null) uuid = samokatSlugs.get(cacheKey);
            if (uuid == null) {
                String slug = op.sku;
                String u = lineUrls.get(op.sku);
                if (u != null) {
                    Matcher m = SAMOKAT_SLUG_RE.matcher(u);
                    if (m.find()) slug = m.group(1);
                }
                ctx.pacedMs += pace(ctx.chain, ctx.pauseMs, ctx.burst, ctx.deadlineAt);
                HttpRes pr = httpReq(ctx, "GET", SAMOKAT_API + "/v2/showcases/" + showcaseId + "/products/" + slug,
                        hdrs.apply(false), null, false);
                if (pr.status >= 200 && pr.status < 300 && pr.json != null) {
                    uuid = pr.json.optString("uuid", pr.json.optString("id", ""));
                    if (pr.json.has("quantity") && pr.json.optInt("quantity", -1) == 0) uuid = "";
                    if (!uuid.isEmpty()) samokatSlugs.put(cacheKey, uuid);
                }
            }
            if (uuid == null || uuid.isEmpty()) {
                linesRes.put(op.sku, lineObj(false, "request", 0, 0, 0, true, false, "товар не найден в витрине Самоката", null));
            } else {
                keyToUuid.put(op.sku, uuid);
                toWrite.add(op);
            }
        }

        Set<String> inSet = new HashSet<>();
        for (Op op : toWrite) inSet.add(op.sku);
        List<Op> drops = new ArrayList<>();
        for (Op d : plan.drops) {
            if (!inSet.contains(d.sku) && keyToUuid.containsKey(d.sku)) drops.add(d);
        }

        if (!toWrite.isEmpty() || !drops.isEmpty()) {
            // Самокат записывает всю корзину за один раз. Не перезаписываем наборы,
            // дубли и непривычные позиции, которые нельзя перенести без потерь.
            if (cartId.isEmpty() || cartJson.isNull("version")) return unconfirmed(ctx, live);
            Map<String, JSONObject> desired = new LinkedHashMap<>();
            JSONArray rawProds = cartJson.getJSONArray("products");
            for (int i = 0; i < rawProds.length(); i++) {
                JSONObject p = rawProds.optJSONObject(i);
                if (p == null || p.isNull("productId")) return unconfirmed(ctx, live);
                String pid = p.optString("productId", "");
                String kind = p.optString("type", "");
                if (pid.isEmpty() || desired.containsKey(pid) || !(p.opt("quantity") instanceof Number)
                        || p.optInt("quantity", 0) <= 0 || p.optInt("quantity") != p.optDouble("quantity")
                        || !("PRODUCT".equals(kind) || "IMPULSE_PRODUCT".equals(kind) || "CUTLERY".equals(kind)))
                    return makeFail(ctx, "verify", 0, "В корзине Самоката есть набор или другая особая позиция. Проверьте её в магазине.", live);
                desired.put(pid, new JSONObject().put("productId", pid).put("quantity", p.getInt("quantity")).put("type", kind));
            }
            if (!cartJson.isNull("promocode") && !(cartJson.opt("promocode") instanceof String))
                return makeFail(ctx, "verify", 0, "Проверьте промокод в корзине Самоката.", live);
            for (Op op : toWrite) {
                String pid = keyToUuid.get(op.sku);
                JSONObject item = desired.get(pid);
                if (item == null) item = new JSONObject().put("productId", pid).put("type", "PRODUCT");
                else if (item.getInt("quantity") != op.from) return unconfirmed(ctx, live);
                desired.put(pid, item.put("quantity", op.to));
            }
            for (Op d : drops) {
                String pid = keyToUuid.get(d.sku);
                if (!desired.containsKey(pid)) return unconfirmed(ctx, live);
                if (d.to <= 0) desired.remove(pid);
                else desired.get(pid).put("quantity", d.to);
            }
            JSONArray outProds = new JSONArray();
            for (JSONObject p : desired.values()) outProds.put(p);
            JSONObject putBody = new JSONObject();
            putBody.put("showcaseId", showcaseId);
            putBody.put("version", version);
            if (!cartJson.isNull("promocode")) putBody.put("promocode", cartJson.getString("promocode"));
            putBody.put("products", outProds);
            putBody.put("buyout", false);
            putBody.put("offerCode", "BASIC_OFFER");
            putBody.put("deliveryOption", "DELIVERY");
            putBody.put("embedProductsToResponse", true);
            ctx.pacedMs += pace(ctx.chain, ctx.pauseMs, ctx.burst, ctx.deadlineAt);
            HttpRes wr = httpReq(ctx, "PUT", SAMOKAT_API + "/v2/carts/" + cartId, hdrs.apply(true), putBody.toString(), false);
            if (wr.status == 401) return makeFail(ctx, "auth", 401, "Самокат: войдите в магазин заново", live);
            if (wr.status != 200 || wr.json == null) return unconfirmed(ctx, live);
            if ("VERSION_MISMATCH".equals(wr.json.optString("status", ""))) {
                // На другом устройстве могла поменяться любая строка. Один повтор
                // с новым чтением и планом, никогда не повторяем прежний PUT.
                if (!input.optBoolean("_retried") && !isSuperseded(ctx.key)) {
                    input.put("_retried", true);
                    input.remove("_cartBefore");
                    return runSamokat(ctx, input, linesIn);
                }
                return makeFail(ctx, "verify", 200, "Корзина Самоката изменилась. Проверьте её в магазине.", live);
            }
            JSONObject updated = wr.json.optJSONObject("cart");
            if (!"ACTUAL".equals(wr.json.optString("status")) || updated == null || updated.optJSONArray("products") == null)
                return unconfirmed(ctx, live);
            live.clear(); prices.clear(); leftMap.clear(); gone.clear(); meta = new JSONObject();
            total = parseSamokatCart(wr.json.optJSONObject("cart"), live, keyToUuid, prices, leftMap, gone, meta);
            List<String> calls = Collections.singletonList(formatCall("PUT", SAMOKAT_API + "/v2/carts/" + cartId, wr));
            for (Op op : toWrite) {
                int q = live.getOrDefault(op.sku, 0);
                boolean isGone = gone.contains(op.sku);
                boolean landed = q >= op.to && !isGone;
                Integer left = leftMap.get(op.sku);
                linesRes.put(op.sku, lineObj(landed, "request", Math.max(0, q - op.from), q,
                        prices.getOrDefault(op.sku, 0.0), isGone, false,
                        landed ? "" : (left != null && left < op.to ? "у сети осталось " + left : "сеть не положила"), calls));
            }
        }

        int dropped = 0;
        if (!confirmedDrops(plan.drops, live)) return unconfirmed(ctx, live);
        for (Op d : drops) dropped += d.from - d.to;

        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("ms", ctx.elapsed());
        out.put("lines", linesRes);
        out.put("cart", mapToJson(live));
        out.put("dropped", dropped);
        if (total != null) out.put("total", total);
        out.put("meta", meta);
        out.put("tpl", false);
        return out;
    }

    private static JSONObject parseSamokatCart(JSONObject c, Map<String, Integer> live, Map<String, String> keyToUuid,
                                               Map<String, Double> prices, Map<String, Integer> leftMap,
                                               Set<String> gone, JSONObject meta) throws Exception {
        JSONArray products = c.optJSONArray("products");
        int count = 0;
        double goods = 0, base = 0;
        if (products != null) {
            for (int i = 0; i < products.length(); i++) {
                JSONObject p = products.optJSONObject(i);
                if (p == null) continue;
                JSONObject pr = p.optJSONObject("product");
                String uuid = p.optString("productId", pr != null ? pr.optString("uuid", "") : "");
                String key = (pr != null && !pr.optString("slug", "").isEmpty()) ? pr.optString("slug") : uuid;
                if (key.isEmpty()) continue;
                int q = packs(p, "quantity", 1);
                double unit = p.has("price") ? p.optDouble("price", 0)
                        : (pr != null && pr.optJSONObject("prices") != null ? pr.optJSONObject("prices").optDouble("current", 0) : 0);
                live.put(key, q);
                if (!uuid.isEmpty()) keyToUuid.put(key, uuid);
                prices.put(key, unit / 100.0);
                if (pr != null && pr.has("quantity")) {
                    int rem = pr.optInt("quantity", 0);
                    leftMap.put(key, rem);
                    if (rem <= 0) gone.add(key);
                }
                count += Math.max(0, q);
                double full = p.optDouble("totalPrice", 0);
                base += full;
                goods += p.has("totalDiscountAmount") && !p.isNull("totalDiscountAmount") ? p.optDouble("totalDiscountAmount", full) : full;
            }
        }
        double fees = 0, packing = 0, deliveryOnly = 0;
        JSONArray svcs = c.optJSONArray("services");
        if (svcs != null) {
            for (int i = 0; i < svcs.length(); i++) {
                JSONObject s = svcs.optJSONObject(i);
                if (s == null || "FLEXIBLE_DELIVERY".equals(s.optString("type"))) continue;
                double v = s.optDouble("totalPrice", 0);
                fees += v;
                if ("PACKING".equals(s.optString("type")) || SERVICE_TITLE.matcher(s.optString("name", "")).find()) {
                    packing += v;
                } else {
                    deliveryOnly += v;
                }
            }
        }
        if (packing > 0) {
            meta.put("service", packing / 100.0);
            meta.put("delivery", deliveryOnly / 100.0);
        }
        double minSam = c.has("minCartPrice") ? c.optDouble("minCartPrice", 0) : c.optDouble("minOrderPrice", 0);
        if (minSam > 0) meta.put("min_order", minSam / 100.0);
        if (count > 0) {
            JSONObject tot = new JSONObject();
            tot.put("amount", c.optDouble("totalPrice", 0) / 100.0);
            tot.put("goods", goods / 100.0);
            tot.put("base", base / 100.0);
            tot.put("discount", Math.max(0, base - goods) / 100.0);
            tot.put("delivery", fees / 100.0);
            tot.put("count", count);
            tot.put("path", "/v2/carts/get");
            return tot;
        }
        return null;
    }

    // ── Small cookie/JSON helpers ──

    private static String unquoteCookie(String raw) {
        if (raw == null) return null;
        String s = raw;
        try { s = URLDecoder.decode(raw, "UTF-8"); } catch (Exception ignored) { }
        s = s.trim();
        if (s.length() >= 2 && s.startsWith("\"") && s.endsWith("\"")) {
            s = s.substring(1, s.length() - 1);
        }
        return s;
    }

    private static boolean jsonArrayContains(JSONArray arr, String val) {
        if (arr == null || val == null) return false;
        for (int i = 0; i < arr.length(); i++) {
            if (val.equals(arr.optString(i, ""))) return true;
        }
        return false;
    }
}
