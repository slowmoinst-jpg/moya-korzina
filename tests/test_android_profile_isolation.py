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
    success = method(main, "private static boolean shouldRememberSuccess(")
    quantity_note = method(main, "private static String apiQuantityNote(")
    receipt = method(main, "private void handleCartApiResult(")
    assert 'apiQuantityNote(target, resCart == null ? -1 : resCart.optInt(s, 0))' in receipt
    native_owned = method(native, "private static int ownedAt(")
    run_java(tmp_path, f"""public class MainActivity {{
{owned}
{after}
{success}
{quantity_note}
static class Native {{ {native_owned} }}
static void check(boolean ok) {{ if (!ok) throw new AssertionError(); }}
public static void main(String[] args) {{
    check(ownedAfter(0, -1, 5, 5, 1, 0) == 0);
    check(ownedAfter(0, -1, 1, 4, 4, 3) == 3);
    check(ownedAfter(3, 4, 4, 1, 0, 0) == 0);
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
static class Slot {{ Runnable soon,keepAlive,sleep; String pending="old"; long planAsked,changedAt; int changedPid; CartRun run; }}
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
{reset}
{set_token}
{leave}
static void check(boolean ok) {{ if (!ok) throw new AssertionError(); }}
public static void main(String[] args) {{
  MainActivity a = new MainActivity();
  a.prefs.values.put("auth.bearer", "old"); a.prefs.values.put("order.current", "old");
  a.prefs.values.put("done.magnit", "old"); a.prefs.values.put("plan.magnit", "old");
  a.prefs.values.put("planAt.magnit", "old"); a.prefs.values.put("failed.magnit", "old");
  a.prefs.values.put("apifail.magnit", "old"); a.prefs.values.put("in.magnit", "keep");
  a.prefs.values.put("ledger.magnit", "ledger"); JSONObject.item = new JSONObject("");
  Slot slot = new Slot(); CartRun old = new CartRun(); old.slot=slot; old.apiAt=1; slot.run=old;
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
  check(!a.prefs.values.containsKey("plan.magnit") && !a.prefs.values.containsKey("planAt.magnit"));
  check(!a.prefs.values.containsKey("failed.magnit") && !a.prefs.values.containsKey("apifail.magnit"));
  check("keep".equals(a.prefs.values.get("in.magnit")) && !JSONObject.item.productId);
  check(a.lastCollect == null && a.prefetchedPlans.isEmpty() && slot.run == old && old.retiredProfileWrite);
  check(a.endingManual.isEmpty() && a.storeActionPage == -1);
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


def test_failed_results_are_remembered_as_failures_and_retries_are_delayed():
    source = MAIN.read_text(encoding="utf-8")
    finish = method(source, "private void finishRun(")
    assert 'shouldRememberSuccess(r.items.length(), someFailed(r), hasExcess(r))' in finish
    decide = method(source, "private JSONObject decide(")
    assert '!done.optBoolean("ok") && System.currentTimeMillis() - doneAt < RETRY_MS' in decide

def test_only_the_latest_attempt_can_confirm_an_entire_selected_part(tmp_path):
    source = MAIN.read_text(encoding="utf-8")
    verified = method(source, "private static boolean verifiedOrderDone(")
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
        for (String flag : Arrays.asList("wall", "needsAddress", "ok")) {{
            d.put(flag, !flag.equals("ok"));
            check(!verifiedOrderDone(d, 7, "aa", 8, 5, 2, 101));
            d.remove(flag);
        }}
    }}
}}""")
