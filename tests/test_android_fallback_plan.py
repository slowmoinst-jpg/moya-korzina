"""Телефон не должен показать «Собрано» для другого фактического товара."""
from test_android_pack_label import MAIN, java_method
from test_android_profile_isolation import run_java


def test_saved_and_changed_plan_requires_a_new_decision_for_alternatives():
    source = MAIN.read_text(encoding="utf-8")
    for name in ("keptPlan", "changedPlan"):
        body = java_method(source, "private JSONObject " + name + "(")
        assert 'plan.optBoolean("has_fallbacks"' in body
        assert body.index('plan.optBoolean("has_fallbacks"') < body.index(
            'return stamp.equals' if name == "keptPlan" else 'String verb =')
    batch = java_method(source, "private boolean useBatchPlan(")
    assert "r.linesOverride == null" in batch
    assert 'cached.optBoolean("has_fallbacks"' in batch
    waiting = batch[batch.index("waiters.add("):]
    assert 'p.optBoolean("has_fallbacks"' in waiting
    assert waiting.index('p.optBoolean("has_fallbacks"') < waiting.index("applyPlanJson(")


def test_saved_selection_is_not_replaced_by_background_collection_on_open(tmp_path):
    source = MAIN.read_text(encoding="utf-8")
    setup = java_method(source, "private static JSONObject checkoutContext(")
    hold = java_method(source, "private static boolean holdSelectionOnOpen(")
    match = java_method(source, "private static boolean matchesOrder(")
    decide = java_method(source, "private JSONObject decide(")
    assert decide.index("holdSelectionOnOpen(") < decide.index("lastCollect = payload;")
    assert decide.index("holdSelectionOnOpen(") < decide.index('remove("order.current")')
    ordered = java_method(source, "public boolean ordered(")
    assert 'payload.remove("context")' in ordered and "lastCollect != previous" in ordered
    assert ordered.index('putString("order.current"') < ordered.index("decide(collected)")
    run_java(tmp_path, """public class MainActivity {
  static class JSONArray { int length() { return 2; } }
  static class JSONObject {
    JSONObject context; boolean keep, fallback; int basket=7; String stamp="aa";
    long optLong(String k, long v) { return 2L; }
    int optInt(String k, int v) { return basket; }
    boolean optBoolean(String k) { return k.equals("preserve_order") ? keep : fallback; }
    String optString(String k, String v) { return stamp; }
    JSONObject optJSONObject(String k) { return k.equals("context") ? context : this; }
    JSONArray optJSONArray(String k) { return new JSONArray(); }
    int length() { return 1; }
  }
  """ + setup + hold + match + """
  public static void main(String[] args) {
    JSONObject previous=new JSONObject(), choice=new JSONObject(), view=new JSONObject();
    if (checkoutContext(null,choice)!=null) throw new AssertionError("no context");
    choice.context=view;
    if (checkoutContext(null,choice)!=view) throw new AssertionError("explicit order");
    if (checkoutContext(previous,choice)!=previous) throw new AssertionError("existing collection");
    view.keep=true;
    if (holdSelectionOnOpen(previous,view)) throw new AssertionError("unchanged");
    view.fallback=true;
    if (!holdSelectionOnOpen(previous,view)) throw new AssertionError("fallback");
    view.fallback=false; view.stamp="bb";
    if (checkoutContext(null,choice)!=null) throw new AssertionError("foreign stamp");
    if (!holdSelectionOnOpen(previous,view)) throw new AssertionError("passive changes");
    view.stamp="aa"; view.basket=8;
    if (checkoutContext(null,choice)!=null) throw new AssertionError("another basket");
    if (holdSelectionOnOpen(null,view)) throw new AssertionError("first collection");
    view.keep=false;
    if (holdSelectionOnOpen(previous,view)) throw new AssertionError("intentional edit");
    previous.basket=8;
    if (checkoutContext(previous,choice)!=null) throw new AssertionError("stale action");
  }
}""")


def test_order_result_matches_the_chosen_product(tmp_path):
    method = java_method(MAIN.read_text(encoding="utf-8"), "private static boolean sameOrderLines(")
    run_java(tmp_path, """public class MainActivity {
  static class JSONObject {
    long original, expected;
    String sku="";
    JSONObject(long original, long expected) { this.original=original; this.expected=expected; }
    long optLong(String k, long v) {
      return k.equals("product_id") ? original : k.equals("expected_product_id") && expected!=0 ? expected : v;
    }
    double optDouble(String k, double v) { return k.equals("qty") ? 3 : v; }
    String optString(String k, String v) { return k.equals("unit") ? "pcs" : k.equals("expected_sku") ? sku : v; }
  }
  static class JSONArray {
    JSONObject[] data;
    JSONArray(JSONObject... data) { this.data=data; }
    int length() { return data.length; }
    JSONObject optJSONObject(int i) { return data[i]; }
  }
  """ + method + """
  public static void main(String[] args) {
    JSONObject plain=new JSONObject(4,0), old=new JSONObject(1,0);
    JSONObject backup=new JSONObject(1,2), primary=new JSONObject(1,1);
    JSONArray selected=new JSONArray(backup, plain);
    if (!sameOrderLines(selected,new JSONArray(plain,backup))) throw new AssertionError("reordered");
    if (sameOrderLines(selected,new JSONArray(primary,plain))) throw new AssertionError("different item");
    if (sameOrderLines(selected,new JSONArray(old,plain))) throw new AssertionError("unknown product");
    JSONObject other=new JSONObject(1,2);
    other.sku="225";
    backup.sku="221";
    if (sameOrderLines(selected,new JSONArray(other,plain))) throw new AssertionError("different sku");
    if (!sameOrderLines(new JSONArray(plain,old),new JSONArray(old,plain))) throw new AssertionError("legacy");
  }
}""")
