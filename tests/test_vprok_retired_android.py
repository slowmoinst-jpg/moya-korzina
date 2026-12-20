"""Android не открывает Впрок и не восстанавливает его отложенные наряды."""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
JAVA_DIR = ROOT / "android/app/app/src/main/java/ru/moyakorzina/app"
MAIN = JAVA_DIR / "MainActivity.java"
NATIVE = JAVA_DIR / "NativeCartEngine.java"


def _section(source: str, begin: str, end: str) -> str:
    start = source.index(begin)
    return source[start:source.index(end, start)]


def _method(source: str, signature: str) -> str:
    start = source.index(signature)
    opening = source.index("{", start)
    depth = 1
    index = opening + 1
    while depth:
        depth += (source[index] == "{") - (source[index] == "}")
        index += 1
    return source[start:index]


def _jdk() -> tuple[str, str] | None:
    javac = shutil.which("javac")
    if not javac:
        candidates = sorted(Path("C:/Program Files/Eclipse Adoptium").glob("jdk*/bin/javac.exe"))
        javac = str(candidates[-1]) if candidates else None
    if not javac:
        return None
    java = str(Path(javac).with_name("java.exe" if Path(javac).suffix else "java"))
    return (javac, java) if Path(java).exists() else None


def test_java_chain_registry_preserves_indices_and_blocks_retired_chain(tmp_path):
    """Исполняем настоящие методы из MainActivity на старом составе массива."""
    jdk = _jdk()
    if jdk is None:
        pytest.skip("для запуска методов Java нужен JDK")
    source = MAIN.read_text(encoding="utf-8")
    table = _section(source, "private static final String[][] CHAINS = {", "\n    };") + "\n    };"
    methods = "\n".join(_method(source, signature) for signature in (
        "private static boolean isChainActive(",
        "private static int chainIndex(",
        "private static String cartApiOrigin(",
    ))
    harness = f"""public class ChainHarness {{
{table}
{methods}
public static void main(String[] args) {{
    for (String arg : args) {{
        String code = arg.equals("<null>") ? null : arg;
        System.out.println(arg + "|" + chainIndex(code) + "|" + cartApiOrigin(code));
    }}
}}
}}
"""
    java_file = tmp_path / "ChainHarness.java"
    java_file.write_text(harness, encoding="utf-8")
    subprocess.run([jdk[0], "-encoding", "UTF-8", "-d", str(tmp_path), str(java_file)],
                   check=True, capture_output=True, text=True, encoding="utf-8", timeout=60)
    codes = ["magnit", "pyaterochka", "samokat", "lenta", "vkusvill", "dixy",
             "metro", "perekrestok", "fixprice", "vprok", "monetka", "unknown", "<null>"]
    result = subprocess.run([jdk[1], "-cp", str(tmp_path), "ChainHarness", *codes],
                            check=True, capture_output=True, text=True, encoding="utf-8", timeout=30)
    rows = {parts[0]: (int(parts[1]), parts[2])
            for parts in (line.split("|") for line in result.stdout.splitlines())}
    assert {code: rows[code][0] for code in codes} == {
        "magnit": 0, "pyaterochka": 1, "samokat": 2, "lenta": 3,
        "vkusvill": 4, "dixy": 5, "metro": 6, "perekrestok": 7,
        "fixprice": 8, "vprok": -1, "monetka": 10, "unknown": -1, "<null>": -1,
    }
    assert rows["vprok"][1] == "null"
    assert rows["magnit"][1] == "https://magnit.ru"
    assert rows["perekrestok"][1] == "https://www.perekrestok.ru"


def test_android_entry_points_check_active_chain_before_opening_or_scheduling():
    source = MAIN.read_text(encoding="utf-8")
    policy = _method(source, "private static boolean isChainActive(")
    assert '!"vprok".equals(code)' in policy
    lookup = _method(source, "private static int chainIndex(")
    assert lookup.index("if (!isChainActive(code)) return -1;") < lookup.index("for (int i = 0;")
    table = _section(source, "private static final String[][] CHAINS = {", "\n    };")
    assert re.findall(r'\{"[^\"]+",\s*"([^\"]+)",\s*"https://', table) == [
        "magnit", "pyaterochka", "samokat", "lenta", "vkusvill", "dixy",
        "metro", "perekrestok", "fixprice", "vprok", "monetka",
    ]
    open_store = _section(source, "public boolean openStore(String code, String linesJson)",
                          "public boolean login(String code)")
    login = _section(source, "private boolean startLogin(", "public void openApp(")
    ordered = _section(source, "public boolean ordered(", "payload.put(\"install_id\"")
    decide = _section(source, "private JSONObject decide(", "Slot s = slots.get(code)")
    assert open_store.index("if (chainIndex(code) < 0) return false;") < open_store.index("handler.post(")
    assert login.index("if (chainIndex(code) < 0) return false;") < login.index("handler.post(")
    assert "chainIndex(code) < 0" in ordered
    assert decide.index("final int idx = chainIndex(code)") < decide.index("if (idx < 0) continue;")
    assert decide.index("if (idx < 0) continue;") < decide.index("entered(idx,")
    for signature in ("private void openChain(int idx, String linesJson)",
                      "private void openChain(int idx, String linesJson, String startUrl)",
                      "private void openLogin(int idx, boolean fromBasket)"):
        first = source.index(signature)
        assert "!isChainActive(CHAINS[idx][1])" in source[first:first + 240]
    assert "!isChainActive(CHAINS[currentChain][1])" in _method(source, "private void toggleCart()")


def test_retired_plans_and_native_dispatch_cannot_start_vprok():
    source = MAIN.read_text(encoding="utf-8")
    for signature in ("private JSONObject keptPlan(", "private JSONObject changedPlan("):
        assert "if (!isChainActive(code)) return null;" in _method(source, signature)
    assert "if (!isChainActive(s.code)) return;" in _method(source, "private void soon(")
    background = _method(source, "private void startBackground(")
    assert background.index("if (!isChainActive(s.code))") < background.index("new CartRun(")
    assert "s.pending = \"\";" in background
    login_state = _section(source, "private static String loginStateJs(", "private static final String LOGIN_TAP_JS")
    assert "chain==='vprok'" not in login_state

    native = NATIVE.read_text(encoding="utf-8")
    supported = _section(native, "private static final Set<String> SUPPORTED", "private static final Pattern MAGNIT_OUT")
    assert set(re.findall(r'SUPPORTED\.add\("([^\"]+)"\)', supported)) == {
        "magnit", "metro", "perekrestok", "samokat"
    }
    assert "vprok" not in native.lower()
