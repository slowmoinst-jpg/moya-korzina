"""Проверки методов телефона без Android и без запросов к магазинам."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MAIN = ROOT / "android/app/app/src/main/java/ru/moyakorzina/app/MainActivity.java"
NATIVE = ROOT / "android/app/app/src/main/java/ru/moyakorzina/app/NativeCartEngine.java"
SCRIPT = ROOT / "android/app/app/src/main/assets/cartapi.js"


def test_connection_retry_is_bounded_and_stays_with_current_login(tmp_path):
    main = MAIN.read_text(encoding="utf-8")
    retry = method(main, "private static boolean canRetryConnection(")
    persist = method(main, "private void saveConnection(")
    login = method(main, "private void saveLogin(")
    assert "saveConnection(idx, attempt, body," in login
    assert 'remove("done.pyaterochka")' in login
    assert 'putString("checkout.review.pyaterochka", "*")' in login
    run_java(tmp_path, f"""import java.util.concurrent.atomic.AtomicLong;
public class MainActivity {{
  enum Sign {{ GOING }}
  static class JSONObject {{}}
  interface Reply {{ void got(int code, String body); }}
  static class Handler {{
    Runnable pending;
    void postDelayed(Runnable job, long delay) {{
      check(delay > 0 && pending == null);
      pending = job;
    }}
  }}
  AtomicLong PROFILE_EPOCH = new AtomicLong();
  int currentChain = 2, loginAttempt = 4, calls, replies, status;
  boolean loginSaving = true, destroyed;
  Handler handler = new Handler();
  JSONObject body = new JSONObject();
  boolean isFinishing() {{ return false; }}
  boolean isDestroyed() {{ return destroyed; }}
  void say(Sign sign, String key, String msg) {{}}
  void call(String path, JSONObject data, Reply reply) {{
    check("/api/device/connected".equals(path) && data == body);
    calls++;
    reply.got(status, "");
  }}
  void begin(int code) {{
    status = code;
    saveConnection(2, 4, body, (s,t) -> {{ check(s == status); replies++; }});
  }}
  void fire() {{
    Runnable job = handler.pending;
    handler.pending = null;
    job.run();
  }}
  static void check(boolean ok) {{ if (!ok) throw new AssertionError(); }}
  {retry}
  {persist}
  public static void main(String[] args) {{
    for (int code : new int[] {{200, 302, 401, 403, 429, 500}}) {{
      MainActivity a = new MainActivity();
      a.begin(code);
      check(a.calls == 1 && a.replies == 1 && a.handler.pending == null);
    }}
    for (int code : new int[] {{0, 502, 503, 504}}) {{
      MainActivity a = new MainActivity();
      a.begin(code);
      check(a.calls == 1 && a.replies == 0);
      if (code == 0) a.status = 200;
      a.fire();
      check(a.calls == 2 && a.replies == 1 && a.handler.pending == null);
    }}
    for (int change = 0; change < 5; change++) {{
      MainActivity a = new MainActivity();
      a.begin(0);
      if (change == 0) a.PROFILE_EPOCH.incrementAndGet();
      if (change == 1) a.loginAttempt++;
      if (change == 2) a.currentChain = 3;
      if (change == 3) a.loginSaving = false;
      if (change == 4) a.destroyed = true;
      a.fire();
      check(a.calls == 1 && a.replies == 0);
    }}
  }}
}}""")


def method(source: str, signature: str) -> str:
    start = source.index(signature)
    opening = source.index("{", start)
    depth = 1
    at = opening + 1
    while depth:
        depth += (source[at] == "{") - (source[at] == "}")
        at += 1
    return source[start:at]


def jdk():
    javac = shutil.which("javac")
    if not javac:
        candidates = sorted(Path("C:/Program Files/Eclipse Adoptium").glob("jdk*/bin/javac.exe"))
        javac = str(candidates[-1]) if candidates else None
    if not javac:
        pytest.skip("для проверки методов телефона нужен JDK")
    return javac, str(Path(javac).with_name("java.exe" if Path(javac).suffix else "java"))


def run_java(tmp_path: Path, source: str):
    javac, java = jdk()
    target = tmp_path / "MainActivity.java"
    target.write_text(source, encoding="utf-8")
    subprocess.run([javac, "-encoding", "UTF-8", "-d", str(tmp_path), str(target)],
                   check=True, capture_output=True, text=True, encoding="utf-8", timeout=60)
    subprocess.run([java, "-cp", str(tmp_path), "MainActivity"], check=True,
                   capture_output=True, text=True, encoding="utf-8", timeout=30)


def test_owned_quantities_keep_the_buyers_original_and_conservative_external_edits(tmp_path):
    main = MAIN.read_text(encoding="utf-8")
    native = NATIVE.read_text(encoding="utf-8")
    owned = method(main, "private static int ownedAt(")
    after = method(main, "private static int ownedAfter(")
    snapshots = method(main, "private static int afterCartSnapshots(")
    confirmed = method(main, "private static int confirmedApiPut(")
    success = method(main, "private static boolean shouldRememberSuccess(")
    quantity_note = method(main, "private static String apiQuantityNote(")
    receipt = method(main, "private void handleCartApiResult(")
    assert 'confirmedApiPut(r.code, resultLine)' in receipt
    assert 'res.optJSONObject("ownedRetained")' in receipt
    assert 'afterCartSnapshots(r.cart.optInt' in receipt
    assert 'apiQuantityNote(target, resCart == null ? -1 : resCart.optInt(s, 0))' in receipt
    native_owned = method(native, "private static int ownedAt(")
    run_java(tmp_path, f"""public class MainActivity {{
{owned}
{after}
{snapshots}
static class JSONObject {{
    boolean success;
    String how = "request";
    Object confirmed;
    Object opt(String key) {{ return "confirmedPut".equals(key) ? confirmed : null; }}
    boolean optBoolean(String key, boolean def) {{ return "ok".equals(key) ? success : def; }}
    String optString(String key, String def) {{ return "how".equals(key) ? how : def; }}
    int optInt(String key, int def) {{ return "put".equals(key) ? 2 : def; }}
}}
{confirmed}
{success}
{quantity_note}
static class Native {{ {native_owned} }}
static void check(boolean ok) {{ if (!ok) throw new AssertionError(); }}
public static void main(String[] args) {{
    check(ownedAfter(0, -1, 5, 5, 1, 0) == 0);
    check(ownedAfter(0, -1, 1, 4, 4, 3) == 3);
    check(ownedAfter(3, 4, 4, 1, 0, 0) == 0);
    check(afterCartSnapshots(1, 1, 1, 1, 0, 0, 0) == 0); // removed, then added by the shopper
    check(afterCartSnapshots(1, 1, 1, 2, 2, 1, 0) == 1); // only our new confirmed unit
    check(afterCartSnapshots(1, 1, 1, 2, 2, 1, 1) == 2);
    check(afterCartSnapshots(2, 2, 2, 5, 2, 0, 1) == 1);
    check(afterCartSnapshots(2, 2, 2, 5, 2, 0, -1) == 2);
    JSONObject partial = new JSONObject();
    partial.confirmed = 1;
    int credited = confirmedApiPut("dixy", partial);
    check(credited == 1 && confirmedApiPut("pyaterochka", partial) == 0);
    int mine = ownedAfter(0, -1, 0, 1, 2, credited);
    check(mine == 1 && ownedAt(mine, 1, 2) == 1); // later buyer addition stays
    check(ownedAfter(mine, 1, 2, 1, 0, 0) == 0);
    check(ownedAfter(0, -1, 1, 1, 2, credited) == 0);
    partial.success = true;
    check(confirmedApiPut("pyaterochka", partial) == 2);
    partial.how = "kept";
    check(confirmedApiPut("dixy", partial) == 0);
    partial.how = "request";
    for (Object bad : new Object[] {{null, false, "1", -1, 0, 1.5, Double.NaN, Double.POSITIVE_INFINITY}})
        {{ partial.confirmed = bad; check(confirmedApiPut("dixy", partial) == 0); }}
    check(ownedAt(3, 4, 3) == 2);
    // Buyer already had three. Our fourth pack was dropped by the shop.
    check(ownedAt(1, 4, 3) == 0);
    check(ownedAt(3, 4, 6) == 3);
    check(ownedAt(5, -1, 5) == 0);
    check(apiQuantityNote(4, 4).isEmpty());
    check(apiQuantityNote(4, 5).contains("уже 5 шт., нужно 4"));
    check(apiQuantityNote(4, 3).contains("3 шт., нужно 4"));
    check(!apiQuantityNote(4, 0).isEmpty());
    check(!apiQuantityNote(4, -1).isEmpty());
    check(shouldRememberSuccess(2, false, false)); // all items succeeded
    check(!shouldRememberSuccess(2, true, false)); // partial or complete failure
    check(shouldRememberSuccess(0, false, false)); // nothing to put or remove
    check(!shouldRememberSuccess(0, false, true)); // removal remains
    for (int own = 0; own <= 5; own++)
        for (int seen = -1; seen <= 7; seen++)
            for (int now = 0; now <= 7; now++)
                check(ownedAt(own, seen, now) == Native.ownedAt(own, seen, now));
}}
}}""")


def test_js_reconciles_store_changes_before_drop():
    node = shutil.which("node")
    if not node:
        pytest.skip("нужен Node.js")
    script = f"""
const fs = require('fs'), assert = require('assert');
const m = {{exports: {{}}}};
new Function('module','exports',fs.readFileSync({json.dumps(str(SCRIPT))},'utf8'))(m,m.exports);
const api = m.exports;
function drop(live, mine, seen) {{
  const input = {{mine: {{a: mine}}, seen: seen == null ? {{}} : {{a: seen}}}};
  const own = api.ownAt(input, {{a: live}});
  return {{plan: api.ops({{a: live}}, [], own, {{}}, true), before: input._cartBefore}};
}}
assert.deepStrictEqual(drop(5, 0, null).plan.drops, []);
assert.deepStrictEqual(drop(4, 3, 4).plan.drops, [{{sku:'a',from:4,to:1}}]);
assert.deepStrictEqual(drop(3, 3, 4).plan.drops, [{{sku:'a',from:3,to:1}}]);
assert.deepStrictEqual(drop(6, 3, 4).plan.drops, [{{sku:'a',from:6,to:3}}]);
assert.deepStrictEqual(drop(5, 5, null).plan.drops, []);
assert.deepStrictEqual(drop(4, 3, 4).before, {{a:4}});
"""
    subprocess.run([node, "-e", script], check=True, capture_output=True, text=True, timeout=30)


def test_profile_reset_and_out_of_order_token_callbacks(tmp_path):
    source = MAIN.read_text(encoding="utf-8")
    reset = method(source, "private void resetProfile(")
    warn = method(source, "private void warnRetiredWrite(")
    alive = method(source, "private boolean alive(")
    writing = method(source, "private static boolean writing(")
    set_token = method(source, "public void setAuthToken(")
    leave = method(source, "public void leaveReceiptProfile(")
    run_java(tmp_path, f"""import java.util.*;
import java.util.concurrent.atomic.AtomicLong;
public class MainActivity {{
static final Object AUTH_LOCK = new Object();
static final AtomicLong PROFILE_EPOCH = new AtomicLong();
static String apiBearerToken = "";
int currentChain = -1; long collectDeadline = 0; Object lastCollect = new Object();
final Handler handler = new Handler(); final Runnable peekLoop = () -> {{}};
final Map<String,Object> prefetchedPlans = new HashMap<>(), prefetchedPlanAt = new HashMap<>(),
    prefetchInFlight = new HashMap<>(), prefetchWaiters = new HashMap<>();
final Map<String,Slot> slots = new HashMap<>();
final Map<String,CartRun> endingManual = new HashMap<>();
int storeActionPage = 4;
final SharedPreferences prefs = new SharedPreferences();
NativeEngine nativeEngine = new NativeEngine(); CartRun cartRun;
final long CARTAPI_WAIT_MS = 45000;
boolean bridgeAllowed() {{ return true; }}
SharedPreferences memory() {{ return prefs; }}
void stopBackground(Slot s, boolean x) {{ s.run = null; }}
void pollRetiredProfileWrite(CartRun r) {{}}
void touchBusy() {{}}
static class Handler {{
  List<Runnable> jobs = new ArrayList<>();
  void post(Runnable r) {{ jobs.add(r); }}
  void postDelayed(Runnable r,long d) {{ jobs.add(r); }}
  void removeCallbacks(Runnable r) {{}}
}}
static class CartRun {{ long profileEpoch; boolean stopped, retiredProfileWrite, apiOver; long apiAt;
  String name="Магнит"; boolean retiredWriteTimedOut, retiredWriteWarned;
  String apiKey="old", code="magnit"; Slot slot; }}
static class View {{
  String url = "https://shop.invalid/robots.txt";
  String getUrl() {{ return url; }}
  void loadUrl(String u) {{ url = u; }}
}}
static class Slot {{
  Runnable soon,keepAlive,sleep; String pending="old"; long planAsked,changedAt; int changedPid; CartRun run;
  CartRun last = new CartRun(); long peekStartedAt = 1; boolean peekOwed = true; View view = new View();
}}
boolean healing(Slot s) {{ return false; }}
static class NativeCartEngine {{ static boolean supports(String code) {{ return true; }} }}
static class NativeEngine {{ boolean marked; void markSuperseded(String key) {{ marked = true; }} }}
static class ReceiptSync {{ static void logout(MainActivity a) {{}} }}
static class Toast {{ static final int LENGTH_LONG = 1;
  static int count; static Toast makeText(MainActivity a,String s,int n) {{ return new Toast(); }} void show() {{count++;}} }}
static class CookieManager {{ static CookieManager getInstance() {{ return new CookieManager(); }} void flush() {{}} }}
static class JSONObject {{
  static JSONObject item; Map<String,JSONObject> entries = new HashMap<>(); boolean productId = true;
  JSONObject(String s) {{ if (s.equals("ledger")) entries.put("sku", item); }}
  Iterator<String> keys() {{ return entries.keySet().iterator(); }}
  JSONObject optJSONObject(String key) {{ return entries.get(key); }}
  void remove(String key) {{ if (key.equals("p")) productId = false; }}
  public String toString() {{ return "preserved"; }}
}}
static class SharedPreferences {{
  Map<String,Object> values = new HashMap<>();
  Map<String,Object> getAll() {{ return new HashMap<>(values); }}
  String getString(String k,String d) {{ Object v=values.get(k); return v==null?d:v.toString(); }}
  Editor edit() {{ return new Editor(this); }}
  static class Editor {{ SharedPreferences p; Map<String,String> puts = new HashMap<>(); Set<String> removes = new HashSet<>();
    Editor(SharedPreferences p) {{ this.p=p; }}
    Editor remove(String k) {{ removes.add(k); return this; }}
    Editor putString(String k,String v) {{ puts.put(k,v); return this; }}
    void apply() {{ for (String k:removes) p.values.remove(k); p.values.putAll(puts); }}
  }}
}}
{alive}
{writing}
{warn}
{method(source, "private void resetStoreLookups(")}
{reset}
{set_token}
{leave}
static void check(boolean ok) {{ if (!ok) throw new AssertionError(); }}
public static void main(String[] args) {{
  MainActivity a = new MainActivity();
  a.prefs.values.put("auth.bearer", "old"); a.prefs.values.put("order.current", "old");
  a.prefs.values.put("done.magnit", "old"); a.prefs.values.put("plan.magnit", "old");
  a.prefs.values.put("checkout.review.magnit", "old");
  a.prefs.values.put("planAt.magnit", "old"); a.prefs.values.put("failed.magnit", "old");
  a.prefs.values.put("apifail.magnit", "old"); a.prefs.values.put("in.magnit", "keep");
  a.prefs.values.put("ledger.magnit", "ledger"); JSONObject.item = new JSONObject("");
  a.prefs.values.put("ledger.pyaterochka", "ledger"); a.prefs.values.put("pyat.draft", "A");
  Slot slot = new Slot(); CartRun old = new CartRun(); old.slot=slot; old.apiAt=1; slot.run=old;
  Slot pending = new Slot(); a.slots.put("pyaterochka",pending);
  a.slots.put("magnit",slot); a.prefetchedPlans.put("old", new Object());
  a.endingManual.put("dixy", new CartRun()); // callback of the old profile will be discarded
  a.setAuthToken("A");
  a.leaveReceiptProfile();
  a.setAuthToken("B");
  a.handler.jobs.get(2).run(); // B persisted before delayed logout cleanup
  a.handler.jobs.get(1).run();
  a.handler.jobs.get(0).run(); // late A token must not restore itself
  check("B".equals(a.prefs.values.get("auth.bearer")) && "B".equals(apiBearerToken));
  check(!a.prefs.values.containsKey("order.current") && !a.prefs.values.containsKey("done.magnit"));
  check(!a.prefs.values.containsKey("checkout.review.magnit"));
  check(!a.prefs.values.containsKey("plan.magnit") && !a.prefs.values.containsKey("planAt.magnit"));
  check(!a.prefs.values.containsKey("failed.magnit") && !a.prefs.values.containsKey("apifail.magnit"));
  check("keep".equals(a.prefs.values.get("in.magnit")) && !JSONObject.item.productId);
  check(!a.prefs.values.containsKey("ledger.pyaterochka") && !a.prefs.values.containsKey("pyat.draft"));
  check(a.lastCollect == null && a.prefetchedPlans.isEmpty() && slot.run == old && old.retiredProfileWrite);
  check(a.endingManual.isEmpty() && a.storeActionPage == -1);
  check(pending.last == null && pending.peekStartedAt == 0 && !pending.peekOwed);
  check(pending.view.getUrl().equals("about:blank"));
  check(slot.last == null && slot.view.getUrl().equals("https://shop.invalid/robots.txt"));
  check(a.nativeEngine.marked && !a.alive(old));
  a.handler.jobs.get(3).run(); // old write timed out before the next login finished
  check(old.retiredWriteTimedOut && Toast.count == 0);
  a.lastCollect = new Object();
  a.warnRetiredWrite(old);
  a.warnRetiredWrite(old);
  check(Toast.count == 1 && slot.run == old && old.retiredProfileWrite);
}}
}}""")


def test_request_captures_one_profile_identity_and_filters_late_replies():
    source = MAIN.read_text(encoding="utf-8")
    call = method(source, "private void call(String path,")
    assert 'bearer.isEmpty() ? CookieManager.getInstance().getCookie(SERVER) : null' in call
    assert 'if (epoch == PROFILE_EPOCH.get()) reply.got(status, text)' in call
    plan = method(source, "private void prefetchBatchPlans(")
    assert 'call("/api/device/cartplans"' in plan
    assert 'profileEpoch != PROFILE_EPOCH.get()' in method(source, "private boolean alive(")
    receipt = method(source, "static void requestApp(String session,")
    assert 'requestAppWithAuth(session, "", path, body, reply)' in receipt


def test_unrequested_skus_never_become_owned_and_late_matches_are_not_extra(tmp_path):
    source = MAIN.read_text(encoding="utf-8")
    receipt = method(source, "private void handleCartApiResult(")
    finish = method(source, "private void finishRun(")
    assert "if (resCart != null && !reckoned)" in receipt
    assert 'if (res.optBoolean("ok", false)) observeShopItems(r, resCart);' in receipt
    assert "hasUnmatchedItems(r)" in finish and 'put("unmatched", true)' in finish
    assert 'remember(r, !extra && shouldRememberSuccess(' in finish
    observe = method(source, "private static void observeShopItems(")
    unmatched = method(source, "private static boolean hasUnmatchedItems(")
    run_java(tmp_path, """import java.util.*;
public class MainActivity {
    static class JSONObject extends HashMap<String,Object> {
        Iterator<String> keys(){ return keySet().iterator(); }
        double optDouble(String k,double d){ return containsKey(k)?((Number)get(k)).doubleValue():d; }
        int optInt(String k,int d){ return (int)optDouble(k,d); }
        String optString(String k,String d){ return (String)getOrDefault(k,d); }
    }
    static class JSONArray extends ArrayList<JSONObject> {
        int length(){return size();}
        JSONObject optJSONObject(int i){return get(i);}
    }
    static class CartRun {
        final Set<String> unmatched = new HashSet<>();
        JSONObject want=new JSONObject(), cart=new JSONObject(), names=new JSONObject();
        JSONArray items=new JSONArray();
    }
    """ + observe + unmatched + """
    static void check(boolean ok){if(!ok)throw new AssertionError();}
    public static void main(String[] args) {
        CartRun r = new CartRun();
        r.want.put("a",1);
        r.items.add(new JSONObject());
        JSONObject live = new JSONObject();
        live.put("a",1); live.put("other",0);
        observeShopItems(r, live);
        check(!hasUnmatchedItems(r));
        live.put("other",0.5);
        observeShopItems(r, live);
        check(hasUnmatchedItems(r));
        check(r.cart.isEmpty() && r.names.isEmpty() && r.want.size()==1);
        JSONObject found = new JSONObject();
        found.put("sku","other"); r.items.add(found);
        check(!hasUnmatchedItems(r));
        r.items.remove(found);
        live.remove("other"); observeShopItems(r, live);
        check(!hasUnmatchedItems(r));
    }
}""")


def test_shop_sums_distinguish_subtotal_and_payable_and_keep_unknown_fees_absent(tmp_path):
    source = MAIN.read_text(encoding="utf-8")
    rows = method(source, "private static JSONObject shopSums(")
    assert "shopSums(totalObj, metaObj, totals)" in method(source, "private void handleCartApiResult(")
    run_java(tmp_path, """import java.util.*;
public class MainActivity {
    static class JSONObject {
        Map<String,Object> fields=new HashMap<>();
        JSONObject put(String k,Object v){fields.put(k,v);return this;}
        double optDouble(String k,double d){Object n=fields.get(k);return n instanceof Number?((Number)n).doubleValue():d;}
        boolean has(String k){return fields.containsKey(k);}
    }
    static class JSONArray {
        Map<String,JSONObject> byKind=new LinkedHashMap<>();
        void put(JSONObject value){String key=(String)value.fields.get("kind");
            if(byKind.put(key,value)!=null)throw new AssertionError(key);}
        String text(String key){return (String)byKind.get(key).fields.get("row");}
    }
    static String money(double n){return String.valueOf(n);}
    """ + rows + """
    static void check(boolean ok){if(!ok)throw new AssertionError();}
    public static void main(String[] args) throws Exception {
        JSONObject total=new JSONObject().put("amount",297.99).put("goods",169.99)
            .put("base",189.99).put("delivery",99).put("discount",20);
        JSONObject meta=new JSONObject().put("cart_subtotal",198.99).put("service",29).put("shortfall",830.01);
        JSONArray shown=new JSONArray();
        JSONObject api=shopSums(total,meta,shown);
        check(shown.text("total").contains("с доставкой") && shown.text("total").contains("297.99"));
        check(shown.text("subtotal").contains("без доставки") && shown.text("subtotal").contains("198.99"));
        check(shown.text("service").contains("29.0") && shown.text("shortfall").contains("830.01"));
        check(api.optDouble("service",-1)==29 && api.optDouble("amount",-1)==297.99);
        shown=new JSONArray();
        api=shopSums(new JSONObject().put("amount",198.99).put("goods",169.99),null,shown);
        check(!shown.byKind.containsKey("delivery") && !shown.byKind.containsKey("service"));
        check(!api.has("delivery") && !api.has("service"));
        shown=new JSONArray();
        api=shopSums(new JSONObject().put("amount",198.99).put("delivery",0),null,shown);
        check(!api.has("goods") && !api.has("service") && !shown.byKind.containsKey("goods"));
        check(shown.text("delivery").contains("бесплатно") && api.optDouble("delivery",-1)==0);
        shown=new JSONArray();
        api=shopSums(new JSONObject().put("amount",198.99).put("delivery",-1).put("goods",169.99),null,shown);
        check(!api.has("delivery") && !api.has("service"));
    }
}""")


def test_manual_dixy_uses_the_current_cart_before_adding_or_offering_a_retry():
    source = MAIN.read_text(encoding="utf-8")
    manual = source[source.index("Runnable start = () -> withPyatAddress"):][:1400]
    assert '"dixy".equals(r.code)' in manual and 'cartApi(r);' in manual
    payload = method(source, "private void runCartApiPayload(")
    assert 'input.put("checkStore", true)' in payload
    receipt = method(source, "private void handleCartApiResult(")
    assert 'pauseDixy(r, stage, why)' in receipt
    assert 'pauseDixy(' in method(source, "private void apiGaveUp(")
    assert "Открыть корзину" in method(source, "private void finishRun(")


def test_shop_login_error_can_be_viewed_and_clears_after_navigation(tmp_path):
    source = MAIN.read_text(encoding="utf-8")
    toggle = method(source, "private void setLoginBlocked(")
    assert 'setLoginBlocked(true)' in method(source, "private void showCheckoutFailure(")
    assert 'setLoginBlocked(blocked)' in method(source, "private void checkLoginOnce(")
    assert 'hideShopErrorPanel()' in method(source, "private void stopLogin(")
    assert 'if (loginBlocked) setLoginBlocked(false)' in source
    run_java(tmp_path, f"""public class MainActivity {{
  boolean loginBlocked, loginFromBasket, panel, list;
  int displayed;
  MainActivity loginDoneBtn = this;
  String text;
  void setText(String s) {{ text = s; }}
  void labelBlockedActions(boolean basket) {{ list = basket; }}
  void resetBackAction(boolean login) {{ list = false; }}
  void showShopErrorPanel() {{ panel = true; displayed++; }}
  void hideShopErrorPanel() {{ panel = false; }}
  {toggle}
  static void check(boolean ok) {{ if (!ok) throw new AssertionError(); }}
  public static void main(String[] args) {{
    MainActivity a = new MainActivity();
    a.loginFromBasket = true;
    a.setLoginBlocked(true);
    check(a.panel && a.list);
    a.hideShopErrorPanel(); // the shopper requested the underlying response
    a.setLoginBlocked(true);
    check(!a.panel && a.displayed == 1);
    a.setLoginBlocked(false);
    check(!a.list && "Проверить вход".equals(a.text));
    a.loginFromBasket = false;
    a.setLoginBlocked(true);
    check(a.panel && !a.list && a.displayed == 2);
    a.setLoginBlocked(false);
    check(!a.panel && !a.loginBlocked);
  }}
}}""")


def test_visible_store_suspends_only_its_own_window_and_queued_work(tmp_path):
    source = MAIN.read_text(encoding="utf-8")
    guard = method(source, "private boolean readyToVisit(")
    for signature, target in [("public boolean openStore(String code, String linesJson)", "openChain(idx,"),
                               ("private boolean startLogin(", "openLogin(idx,")]:
        bridge = method(source, signature)
        assert bridge.index('handler.post(') < bridge.index('readyToVisit(idx)') < bridge.index(target)
    pause = method(source, "private void pauseStoreWindow(")
    due = method(source, "private long warmDue(")
    opening = method(source, "private void openChain(int idx, String linesJson, String startUrl)")
    assert opening.index('pauseStoreWindow(slots.get(CHAINS[idx][1]))') < opening.index('web.loadUrl(startUrl)')
    assert 'rest(returning)' in method(source, "private void exitChainMode(")
    warm = method(source, "private void warm(")
    assert warm.index('s.chain == currentChain') < warm.index('s.view.loadUrl(')
    start = method(source, "private void startBackground(")
    assert start.index("if (s.chain == currentChain)") < start.index("new CartRun(")
    assert 's.last != r' in method(source, "private void tailLater(")
    peek = method(source, "private void peekAt(")
    assert peek.index('val -> {') < peek.index('page != checkoutPage || currentChain >= 0 || !pageOurs') \
        < peek.index('s.view.evaluateJavascript(script')
    assert 'currentChain != s.chain' in method(source, "private void rest(")
    assert 'epoch != PROFILE_EPOCH.get()' in peek
    search = method(source, "private void startTail(")
    assert search.index('s.run = r') < search.index('watchRun(r)') < search.index('nextLine(r)')
    run_java(tmp_path, f"""public class MainActivity {{
  static class View {{
    String url = "https://shop.invalid/";
    String getUrl() {{ return url; }}
    void loadUrl(String url) {{ this.url = url; }}
  }}
  static class Handler {{
    int removed, posted;
    Runnable next;
    void postDelayed(Runnable job, long ms) {{ next = job; posted++; }}
    void removeCallbacks(Runnable job) {{ removed++; }}
  }}
  static final java.util.concurrent.atomic.AtomicLong PROFILE_EPOCH = new java.util.concurrent.atomic.AtomicLong();
  static class CartRun {{
    final long profileEpoch = PROFILE_EPOCH.get();
    Slot slot;
    View view;
    long orderAt, actAt;
    boolean waitingForSearch, watchScheduled, stopped;
    String name = "Магнит", code = "magnit", now = "";
  }}
  static class Slot {{
    String code = "pyaterochka", pending = "old";
    int chain = 3;
    long peekStartedAt = 123;
    boolean peekOwed = true;
    Runnable keepAlive = () -> {{}}, soon = () -> {{}};
    View view = new View();
    Object run;
    CartRun last = new CartRun();
  }}
  static class JSONObject {{
    int optInt(String key,int fallback) {{ return 7; }}
  }}
  JSONObject lastCollect, order;
  JSONObject getOrderCurrent() {{ return order; }}
  boolean matchesOrder(JSONObject chosen,int basket,String stamp) {{
    return chosen!=null && basket==7 && stamp.equals("old");
  }}
  static class SystemClock {{ static long uptimeMillis() {{ return 2000; }} }}
  static final long TAIL_QUIET_MS = 500;
  long touchedAt;
  boolean away;
  int searches;
  void rest(Slot s) {{}}
  void startTail(CartRun r) {{ searches++; }}
  static final long KEEP_ALIVE_MS = 600000;
  static final String[][] CHAINS = {{{{"Пятёрочка", "pyaterochka"}}, {{"Дикси", "dixy"}},
                                    {{"Перекрёсток", "perekrestok"}}, {{"Магнит", "magnit"}}, {{"METRO", "metro"}}}};
  java.util.Map<String,Slot> slots = new java.util.HashMap<>();
  static class Toast {{
    static final int LENGTH_LONG = 1;
    static int shown;
    static Toast makeText(MainActivity a, String text, int duration) {{ return new Toast(); }}
    void show() {{ shown++; }}
  }}
  Handler handler = new Handler();
  int currentChain = 3;
  boolean healing(Slot s) {{ return false; }}
  boolean blocked(String code) {{ return false; }}
  MainActivity memory() {{ return this; }}
  long getLong(String key, long def) {{ return def; }}
  String cartApiOrigin(String code) {{ return "https://shop.invalid"; }}
  void touchBusy() {{}}
  static void check(boolean ok) {{ if (!ok) throw new AssertionError(); }}
  static final long RUN_WATCH_MS = 100, RUN_IDLE_MS = 1000;
  static final String TAG = "app";
  static class Log {{ static void w(String t, String s) {{}} static void i(String t, String s) {{}} }}
  String memoryNote() {{ return ""; }}
  void uploadTrace(String code, String why) {{}}
  void endBackground(CartRun r, String state, String why) {{ r.slot.run = null; }}
  {method(source, "private boolean pendingSelection(")}
  {method(source, "private void watchRun(")}
  {method(source, "private void resetStoreLookups(")}
  {method(source, "private void tailLater(")}
  {guard}
  {pause}
  {due}
  public static void main(String[] args) {{
    MainActivity a = new MainActivity();
    Slot s = new Slot();
    s.view.loadUrl("https://shop.invalid/robots.txt");
    a.pauseStoreWindow(s);
    check(a.warmDue(s) == Long.MAX_VALUE);
    check(a.handler.removed == 2 && s.soon == null && s.keepAlive == null && s.peekStartedAt == 0);
    check(s.pending.isEmpty() && !s.peekOwed && s.view.getUrl().equals("about:blank"));
    Slot active = new Slot();
    a.slots.put("pyaterochka", active);
    check(a.readyToVisit(0));
    active.run = new Object();
    check(!a.readyToVisit(0) && Toast.shown == 1);
    check(a.readyToVisit(1) && Toast.shown == 1);
    a.pauseStoreWindow(active);
    check(active.run != null && active.view.getUrl().equals("https://shop.invalid/"));
    active.run = null;
    check(a.readyToVisit(0));
    for (int i=1; i<CHAINS.length; i++) {{
      Slot other = new Slot();
      other.code = CHAINS[i][1];
      a.slots.put(other.code, other);
      other.run = new Object();
      check(!a.readyToVisit(i) && a.readyToVisit(0));
      other.run = null;
      a.lastCollect = a.order = new JSONObject();
      check(!a.readyToVisit(i));
      a.pauseStoreWindow(other);
      check(other.soon != null && other.pending.equals("old"));
      a.order = null;
      other.soon = null;
      other.pending = "";
      other.last.orderAt = 7;
      other.last.slot = other;
      other.last.view = other.view;
      a.currentChain = -1;
      a.tailLater(other.last);
      check(!a.readyToVisit(i));
      a.pauseStoreWindow(other);
      check(other.last != null && other.last.waitingForSearch);
      a.handler.next.run();
      check(a.searches == i && a.readyToVisit(i));
      other.last.orderAt = 0;
      a.tailLater(other.last);
      a.pauseStoreWindow(other);
      a.handler.next.run();
      check(a.searches == i);
      check(other.last == null && other.pending.isEmpty() && other.keepAlive == null);
      check("about:blank".equals(other.view.getUrl()));
      check(a.readyToVisit(i));
      check(active.last != null && active.pending.equals("old"));
    }}
    a.currentChain = -1;
    check(a.warmDue(s) == 0);
    // Смена профиля возможна до отложенной очистки полей на главном потоке.
    Slot delayed = new Slot();
    delayed.pending = "";
    delayed.soon = null;
    CartRun old = delayed.last;
    old.orderAt = 7; old.slot = delayed; old.view = delayed.view;
    a.tailLater(old);
    check(old.waitingForSearch);
    int previous = a.searches;
    PROFILE_EPOCH.incrementAndGet();
    a.handler.next.run();
    check(!old.waitingForSearch && a.searches == previous && delayed.run == null);
    // Таймер успел остановиться между первой частью сборки и отложенным поиском.
    CartRun tail = new CartRun();
    tail.slot = delayed;
    a.watchRun(tail);
    a.handler.next.run();
    check(!tail.watchScheduled);
    delayed.run = tail;
    int posts = a.handler.posted;
    a.watchRun(tail);
    a.watchRun(tail);
    check(tail.watchScheduled && a.handler.posted == posts + 1);
    a.handler.next.run();
    check(!tail.watchScheduled && delayed.run == null);
  }}
}}""")


def test_failed_results_are_remembered_as_failures_and_retries_are_delayed():
    source = MAIN.read_text(encoding="utf-8")
    finish = method(source, "private void finishRun(")
    assert 'shouldRememberSuccess(r.items.length(), someFailed(r), hasExcess(r))' in finish
    decide = method(source, "private JSONObject decide(")
    assert '!done.optBoolean("ok") && System.currentTimeMillis() - doneAt < RETRY_MS' in decide

def test_cart_visit_requires_review_after_touch_but_does_not_restart_the_writer():
    source = MAIN.read_text(encoding="utf-8")
    dispatch = method(source, 'public boolean dispatchTouchEvent(')
    assert 'web.getGlobalVisibleRect' in dispatch and 'requireCartReview()' in dispatch
    change = method(source, 'private void requireCartReview(')
    assert 'chainBasketOverride' in change and 'checkout.review.' in change
    assert 'remove("done.' not in change and 'startRun' not in change
    assert 'requiresReview(code, basket, stamp)' in method(source, 'private String orderReport(')
    assert 'requiresReview(' in method(source, 'public String cartReviews(')
    assert 'remove("checkout.review."' in method(source, 'private void remember(')


def test_only_the_latest_attempt_can_confirm_an_entire_selected_part(tmp_path):
    source = MAIN.read_text(encoding="utf-8")
    verified = method(source, "private static boolean verifiedOrderDone(")
    shared = method(source, "private static boolean verifiedOrderReport(")
    assert 'return orderReport(json, true)' in method(source, 'public String orderWarnings(')
    assert 'return orderReport(json, false)' in method(source, 'public String orderResults(')
    run_java(tmp_path, f"""import java.util.*;
public class MainActivity {{
    static final long FRESH_MS = 60;
    static class JSONObject extends HashMap<String, Object> {{
        boolean optBoolean(String k) {{ return Boolean.TRUE.equals(get(k)); }}
        long optLong(String k, long fallback) {{ return ((Number) getOrDefault(k, fallback)).longValue(); }}
        int optInt(String k, int fallback) {{ return (int) optLong(k, fallback); }}
        String optString(String k, String fallback) {{ return String.valueOf(getOrDefault(k, fallback)); }}
    }}
    {verified}
    {shared}
    static void check(boolean ok) {{ if (!ok) throw new AssertionError(); }}
    public static void main(String[] args) {{
        JSONObject d = new JSONObject();
        d.put("basket", 7); d.put("stamp", "aa"); d.put("order", 8); d.put("at", 100); d.put("ok", true);
        check(!verifiedOrderDone(d, 7, "aa", 8, 5, 2, 101)); // saved or empty
        d.put("run", 5); d.put("completed", 2);
        check(verifiedOrderDone(d, 7, "aa", 8, 5, 2, 101));
        check(!verifiedOrderDone(d, 6, "aa", 8, 5, 2, 101));
        check(!verifiedOrderDone(d, 7, "bb", 8, 5, 2, 101));
        check(!verifiedOrderDone(d, 7, "aa", 9, 5, 2, 101)); // other selection
        check(!verifiedOrderDone(d, 7, "aa", 8, 6, 2, 101)); // later attempt
        check(!verifiedOrderDone(d, 7, "aa", 8, 5, 3, 101)); // partial
        check(!verifiedOrderDone(d, 7, "aa", 8, 5, 2, 160)); // expired
        check(!verifiedOrderReport(d, 7, "aa", 8, 5, 2, 101, true));
        d.put("ok", false); d.put("checkedWithExtra", 2);
        check(!verifiedOrderDone(d, 7, "aa", 8, 5, 2, 101));
        check(verifiedOrderReport(d, 7, "aa", 8, 5, 2, 101, true));
        check(!verifiedOrderReport(d, 7, "bb", 8, 5, 2, 101, true));
        check(!verifiedOrderReport(d, 6, "aa", 8, 5, 2, 101, true));
        check(!verifiedOrderReport(d, 7, "aa", 9, 5, 2, 101, true));
        check(!verifiedOrderReport(d, 7, "aa", 8, 6, 2, 101, true));
        check(!verifiedOrderReport(d, 7, "aa", 8, 5, 1, 101, true));
        check(!verifiedOrderReport(d, 7, "aa", 8, 5, 2, 160, true));
        d.remove("checkedWithExtra"); d.put("ok", true);
        for (String flag : Arrays.asList("wall", "needsAddress", "ok")) {{
            d.put(flag, !flag.equals("ok"));
            check(!verifiedOrderDone(d, 7, "aa", 8, 5, 2, 101));
            d.remove(flag);
        }}
    }}
}}""")
