"""Защита от повторной отправки после частичной сборки Перекрёстка.

Проверяем переходы в исходном Java-коде без устройства и сети. Эти проверки
дополняют, а не заменяют исполнение Android-кода на устройстве.
"""
import json
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
JAVA = ROOT / "android/app/app/src/main/java/ru/moyakorzina/app"
NODE = shutil.which("node")
ASSET = ROOT / "android/app/app/src/main/assets/cartapi.js"


def result_handler():
    source = (JAVA / "MainActivity.java").read_text(encoding="utf-8")
    return source.split("private void handleCartApiResult(", 1)[1].split(
        "private boolean collectionBudgetExpired(", 1
    )[0]


def test_recheck_precedes_superseded_and_never_uses_fallback_taps():
    source = result_handler()
    remember = source.index("rememberPerekResult(r, res);")
    superseded = source.index('if (r.slot != null && res.optBoolean("superseded", false)) {')
    pending = source.index("if (r.slot.pending.isEmpty()) r.slot.pending = r.stamp;", superseded)
    assert remember < superseded < pending < source.index("supersede(r);", pending)
    wall = source.index('beforeCart != null && "wall".equals(stage)')
    stop = source.index('if (r.slot == null) failRun(r, note); else endBackground(r, "refused", note);', wall)
    assert remember < wall < stop < source.index("return;", stop) < source.index("apiGaveUp(")

    activity = (JAVA / "MainActivity.java").read_text(encoding="utf-8")
    gave_up = activity.split("private void apiGaveUp(", 1)[1]
    assert gave_up.index("if (holdForPerekRead(r, false)) return;") < gave_up.index("nextLine(r);")
    begin = activity.split("private void begin(final CartRun r)", 1)[1]
    assert begin.index("if (holdForPerekRead(") < begin.index("cartApi(r);")
    tail = activity.split("private void startTail(final CartRun r)", 1)[1]
    assert tail.index("if (needsPerekRead(s.code))") < tail.index("nextLine(r);")
    next_line = activity.split("private void nextLine(final CartRun r)", 1)[1]
    assert next_line.index("if (holdForPerekRead(r, false)) return;") < next_line.index("r.lines.optJSONObject(")
    started = activity.split("private void beginOrderAfterProgress(", 1)[1]
    assert started.index('optBoolean("stale", false)') < started.index("r.orderProgressConfirmed = true;") \
        < started.index("askPlan(r, afterPlan);")


def test_uncertain_write_requires_confirmed_read_before_retry(tmp_path):
    from test_android_profile_isolation import method, run_java

    source = (JAVA / "MainActivity.java").read_text(encoding="utf-8")
    checks = "\n".join(method(source, signature) for signature in (
        "private boolean needsPerekRead(", "private boolean holdForPerekRead(", "private void rememberPerekResult(",
        "private void failRun("
    ))
    run_java(tmp_path, """import java.util.*;
public class MainActivity {
  static final long ASK_WAIT_MS=90000L;
  static class CartRun {
    String code="perekrestok";
    JSONObject cart=new JSONObject(), seen=new JSONObject();
    Object slot;
    boolean orderProgressConfirmed;
  }
  static class JSONObject extends HashMap<String,Object> {
    int optInt(String k) { return (Integer)getOrDefault(k,0); }
    String optString(String k,String d) { return (String)getOrDefault(k,d); }
    boolean optBoolean(String k,boolean d) { return (Boolean)getOrDefault(k,d); }
    JSONObject optJSONObject(String k) { return (JSONObject)get(k); }
  }
  static class SharedPreferences extends HashMap<String,Long> {
    boolean contains(String k) { return containsKey(k); }
    long getLong(String k,long d) { return getOrDefault(k,d); }
    Editor edit() { return new Editor(); }
    class Editor {
      Editor putLong(String k,long v) { put(k,v); return this; }
      Editor remove(String k) { SharedPreferences.this.remove(k); return this; }
      void apply() {}
    }
  }
  SharedPreferences prefs=new SharedPreferences();
  SharedPreferences memory() { return prefs; }
  enum Sign { FAIL }
  CartRun cartRun;
  int currentChain=0,stops,closed,saves;
  void saveLedger(CartRun r) { saves++; }
  void labelCartAction() {}
  void setChainButtons(boolean enabled) {}
  void say(Sign sign,String share,String message) { stops++; }
  void pauseForStoreAction(CartRun r,String state,String prompt,String detail) {
    check(r.orderProgressConfirmed && state.equals("failed")); stops++;closed++;
  }
  void endBackground(CartRun r,String state,String note) { throw new AssertionError(); }
  static void check(boolean ok) { if (!ok) throw new AssertionError(); }
""" + checks + """
  void attempt(String stage,int status,boolean snapshot) {
    CartRun run=new CartRun();
    String key="storeRetryUntil."+run.code;
    JSONObject error=new JSONObject();
    error.put("stage",stage);
    error.put("status",status);
    error.put("superseded",true);
    run.cart.put("sku",1);
    run.seen.put("sku",1);
    rememberPerekResult(run,error);
    check(prefs.isEmpty() && saves==0 && !run.cart.isEmpty());
    if (snapshot) error.put("before",new JSONObject());
    else error.put("writeAttempted",true);
    CartRun other=new CartRun();
    other.code="magnit";
    rememberPerekResult(other,error);
    check(prefs.isEmpty() && saves==0);
    rememberPerekResult(run,error);
    if (!snapshot) check(run.cart.isEmpty() && run.seen.isEmpty() && saves==1);
    check(prefs.getLong(key,0)>System.currentTimeMillis());
    check("wall".equals(stage)==prefs.contains("apiblock."+run.code));
    run.orderProgressConfirmed=true;
    check(holdForPerekRead(run,true) && closed==1);
    run.orderProgressConfirmed=false;
    check(holdForPerekRead(run,false) && stops==2 && closed==1);
    check(!needsPerekRead("magnit"));
    prefs.put(key,1L);
    check(!holdForPerekRead(run,true));
    JSONObject retry=new JSONObject();
    retry.put("stage",stage.equals("auth") ? "auth" : "net");
    rememberPerekResult(run,retry);
    check(holdForPerekRead(run,false));
    retry.put("ok",true);
    rememberPerekResult(run,retry);
    check(holdForPerekRead(run,false));
    JSONObject restored=new JSONObject();
    restored.put("sku",1);
    retry.put("before",restored);
    retry.put("stale",true);
    rememberPerekResult(run,retry);
    check(holdForPerekRead(run,false));
    retry.put("stale",false);
    rememberPerekResult(run,retry);
    if (!snapshot) check(run.cart.isEmpty() && run.seen.isEmpty());
    check(!needsPerekRead(run.code) && !holdForPerekRead(run,false) && stops==5);
  }
  public static void main(String[] args) {
    new MainActivity().attempt("wall",429,true);
    new MainActivity().attempt("wall",403,true);
    new MainActivity().attempt("write",503,true);
    new MainActivity().attempt("write",500,true);
    new MainActivity().attempt("net",0,true);
    new MainActivity().attempt("verify",200,true);
    new MainActivity().attempt("verify",0,false);
    new MainActivity().attempt("auth",401,true);
    new MainActivity().attempt("js",0,false);
    new MainActivity().attempt("net",0,false);
  }
}""")


def test_wall_after_initial_read_carries_the_before_snapshot():
    native = (JAVA / "NativeCartEngine.java").read_text(encoding="utf-8")
    perek = native.split("private JSONObject runPerekrestok(", 1)[1].split(
        "private static boolean perekBasket(", 1
    )[0]
    read = perek.index('httpReq(ctx, "GET", baseUrl')
    read_wall = perek.index('makeFail(ctx, "wall", rr.status', read)
    snapshot = perek.index("ownAt(input, lastCart)", read_wall)
    write = perek.index('httpReq(ctx, "PUT", plusUrl', snapshot)
    write_wall = perek.index('makeFail(ctx, "wall", pr.status', write)
    assert read < read_wall < snapshot < write < write_wall
    assert 'if (!input.has("_cartBefore")) input.put("_cartBefore", mapToJson(live));' in native
    assert 'if (input.has("_cartBefore")) res.put("before", input.getJSONObject("_cartBefore"));' in native


# Сеть полностью заменена XMLHttpRequest-заглушкой: даже ответ 5xx или 429
# может прийти после того, как магазин применил запись.
REPLAY = r"""
const fs = require('node:fs');
const [path, data] = process.argv.slice(1);
const test = JSON.parse(data);
global.document = {cookie: 'session=' + encodeURIComponent(JSON.stringify({accessToken: 'fixture'}))};
let live = {...test.initial};
let calls = [];
let failed = false;
function basket() {
  const items = Object.entries(live).filter(([sku, q]) => q > 0).map(([sku, q]) => ({
    amount: q * 1000, cost: q * 10000, state: 'ok',
    product: {masterData: {plu: sku, quantum: 1000}}
  }));
  return {content: {items, invoice: {itemNumber: items.length}}};
}
global.XMLHttpRequest = class {
  open(method, url) { this.method = method; this.url = url; }
  setRequestHeader() {}
  send(body) {
    const method = this.method, url = this.url;
    if (method === 'GET') {
      this.status = 200; this.responseText = JSON.stringify(basket());
    } else {
      calls.push(method + ' ' + url);
      const hit = !failed && url.endsWith(test.fail);
      if (!(hit && test.status === 400)) {
        const sku = (url.match(/plu(\d+)/) || [])[1];
        if (!sku) throw Error('unexpected write ' + url);
        if (method === 'DELETE') delete live[sku];
        else if (url.endsWith('/plus')) live[sku] = (live[sku] || 0) + 1;
        else if (url.endsWith('/amount')) live[sku] = JSON.parse(body).amount / 1000;
        else throw Error('unexpected write ' + url);
      }
      if (hit) {
        failed = true; this.status = test.status; this.responseText = '{}';
      } else {
        this.status = 200; this.responseText = JSON.stringify(basket());
      }
    }
    queueMicrotask(() => this.onload());
  }
};
const cart = {exports: {}};
new Function('module', 'exports', fs.readFileSync(path, 'utf8'))(cart, cart.exports);
cart.exports.run(test.input).then(result => process.stdout.write(JSON.stringify({result, calls, live, failed})))
  .catch(e => { console.error(e); process.exitCode = 1; });
"""


def scenario(kind, status):
    lines = [{"sku": "100", "target": 1}, {"sku": "200", "target": 1}, {"sku": "300", "target": 1}]
    data = {"chain": "perekrestok", "lines": lines, "mine": {}, "seen": {}, "want": {}, "drop": False}
    initial = {}
    expected_calls = 2
    if kind == "plus":
        fail = "/plu200/plus"
    elif kind == "amount":
        initial = {"200": 1}
        lines[1]["target"] = 2
        fail = "/plu200/amount"
    elif kind == "amount_after_plus":
        lines[1]["target"] = 2
        fail = "/plu200/amount"
        expected_calls = 3
    else:
        initial = {"200": 2 if kind == "delete" else 3, "300": 1}
        data.update(lines=lines[:1], mine={"200": 2, "300": 1}, seen=dict(initial), drop=True)
        if kind == "delete":
            fail = "/item/plu200"
        else:
            fail = "/plu200/amount"
            data["want"] = {"200": 1}
    return {"initial": initial, "input": data, "fail": fail, "status": status}, expected_calls


def replay(case):
    done = subprocess.run(
        [NODE, "-e", REPLAY, str(ASSET), json.dumps(case)], capture_output=True,
        text=True, encoding="utf-8", timeout=20, check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@pytest.mark.skipif(NODE is None, reason="node не установлен")
@pytest.mark.parametrize("kind", ["plus", "amount", "amount_after_plus", "delete", "decrease"])
@pytest.mark.parametrize("status, stage", [(403, "wall"), (429, "wall"), (500, "write"), (503, "write")])
def test_ambiguous_write_stops_batch_without_retry(kind, status, stage):
    case, expected_calls = scenario(kind, status)
    out = replay(case)
    assert out["failed"] and len(out["calls"]) == expected_calls
    assert out["calls"][-1].endswith(case["fail"])
    assert sum(call.endswith(case["fail"]) for call in out["calls"]) == 1
    assert out["result"]["ok"] is False
    assert out["result"]["stage"] == stage and out["result"]["status"] == status
    assert out["result"]["before"] == case["initial"]
    assert out["live"] != case["initial"], "ответ мог потеряться после применения записи"


@pytest.mark.skipif(NODE is None, reason="node не установлен")
@pytest.mark.parametrize("kind", ["plus", "amount", "amount_after_plus", "delete", "decrease"])
def test_confirmed_400_is_not_retried_or_classified_as_wall(kind):
    case, _ = scenario(kind, 400)
    out = replay(case)
    assert out["failed"] and out["result"]["ok"] is True
    assert sum(call.endswith(case["fail"]) for call in out["calls"]) == 1
    if kind in ("plus", "amount", "amount_after_plus"):
        line = out["result"]["lines"]["200"]
        assert line["ok"] is False and line["retry"] is False
