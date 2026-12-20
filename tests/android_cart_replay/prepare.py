"""Emit an Android-only offline regression test, using the current Java cart code.

The generated class runs with Android's own org.json and SystemClock. Only the
HTTP transport, cookie jar and app preferences are in-memory test doubles.
No Android project file, installed APK, user profile or retailer is modified.
See README.md for the javac, d8 and emulator commands.
"""

from pathlib import Path
import sys


HERE = Path(__file__).resolve().parent
JAVA = HERE.parents[1] / "android/app/app/src/main/java/ru/moyakorzina/app"


def replace_block(source: str, start: str, end: str, replacement: str) -> str:
    pos = source.index(start)
    return source[:pos] + replacement + source[source.index(end, pos):]


def generate() -> str:
    source = (JAVA / "NativeCartEngine.java").read_text(encoding="utf-8")
    activity = (JAVA / "MainActivity.java").read_text(encoding="utf-8")
    source = source.replace("import android.content.SharedPreferences;", "")
    source = source.replace("import android.webkit.CookieManager;", "")
    source = source.replace("private final SharedPreferences prefs;", "private final LocalPrefs prefs;")
    source = replace_block(
        source, "    NativeCartEngine(Context context, Handler mainHandler) {", "    static boolean supports(",
        """    NativeCartEngine() {
        prefs = new LocalPrefs();
        mainHandler = null;
    }

""",
    )
    source = replace_block(
        source, "        ctx.requests++;", "    private static void syncResponseCookies(",
        """        ctx.requests++;
        try {
            HttpRes answer = fake.reply(method, urlStr, headers, body);
            if (fake.cancel && fake.writes > 0) markSuperseded(ctx.key);
            return answer;
        } catch (Exception ex) {
            throw new AssertionError(method + " " + urlStr + " fixture: " + ex);
        }
    }

""",
    )
    # Use the actual Android transformation, not a second version in the fixture.
    pos = activity.index('                itemIn.put("sku", sku);')
    bridge = activity[pos:activity.index("            } catch (Exception ignored)", pos)]
    pos = activity.index("    private static String apiQuantityNote(")
    check = activity[pos:activity.index("    private static boolean shouldRememberSuccess(", pos)]
    if not ('"target"' in bridge and "clicks" in bridge and "linesInput.put(itemIn)" in activity):
        raise ValueError("Update the cart input extraction for this version of MainActivity")
    parts = [source[:source.rindex("}")], check]
    for name in ("cases", "magnit_metro", "perekrestok_samokat"):
        parts.append((HERE / f"{name}.java.in").read_text(encoding="utf-8").replace("            // BRIDGE", bridge.rstrip()))
    result = "\n".join(parts) + "}\n"
    if any(fragment in result for fragment in ("openConnection(", "new Socket(", "import android.webkit.CookieManager;")):
        raise ValueError("The test transport must be completely offline")
    return result


if __name__ == "__main__":
    sys.stdout.buffer.write(generate().encode("utf-8"))
