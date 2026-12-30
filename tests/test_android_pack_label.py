"""Исполняем методы предупреждения телефона в JDK без Android и сети."""
from pathlib import Path
import re
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
MAIN = ROOT / "android/app/app/src/main/java/ru/moyakorzina/app/MainActivity.java"


def java_method(source: str, signature: str) -> str:
    start = source.index(signature)
    opening = source.index("{", start)
    depth = 1
    for pos in range(opening + 1, len(source)):
        if source[pos] == "{":
            depth += 1
        elif source[pos] == "}":
            depth -= 1
            if not depth:
                return source[start:pos + 1]
    raise AssertionError(f"Метод не закрыт: {signature}")


def java_constant(source: str, name: str) -> str:
    match = re.search(rf"private static final [^;]*\b{name}\s*=.*?;", source, re.S)
    assert match, f"Нет константы {name}"
    return match.group()


def test_native_pack_warning_preserves_dimensions_and_decisions(tmp_path):
    source = MAIN.read_text(encoding="utf-8")
    constants = "\n".join(java_constant(source, n) for n in
                          ("PACK_RE", "PACK", "PACK_PART", "PACK_NOISE_G"))
    methods = ["packGrams", "packTolerance", "packWhy", "grams"]
    # Позволяет запустить этот же тест до изменения и увидеть прежний текст.
    for helper in ("packUnit", "packValue"):
        if re.search(rf"private static \w+ {helper}\(", source):
            methods.append(helper)
    pieces = []
    for name in methods:
        match = re.search(rf"private static \w+ {name}\(", source)
        assert match, name
        pieces.append(java_method(source, match.group()))
    harness = r'''
import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

public class PackLabelHarness {
  static int failures;
  static class JSONObject {
    final String name;
    final double pack, qty;
    JSONObject(String name, double pack, double qty) { this.name=name; this.pack=pack; this.qty=qty; }
    double optDouble(String key, double fallback) { return key.equals("pack_g") ? pack : fallback; }
    String optString(String key, String fallback) { return key.equals("name") ? name : fallback; }
  }
  CONSTANTS
  METHODS

  static void check(String scenario, String expected, String actual) {
    if (!expected.equals(actual)) {
      System.err.println(scenario + ": ожидалось [" + expected + "] получено [" + actual + "]");
      failures++;
    }
  }
  static String why(String name, double pack, double qty, String title) {
    return packWhy(new JSONObject(name, pack, qty), title);
  }
  public static void main(String[] args) {
    String p = "карточка другого веса/объёма: в наряде ";
    check("мл", p + "200 мл, на карточке 250 мл", why("Майонез 200мл", 200, 1, "Майонез 250 мл"));
    check("литры и процент", p + "500 мл, на карточке 950 мл", why("Молоко 2,5% 0,5 л", 500, 1, "Молоко 3,2% 0,95 л"));
    check("дробный миллилитр", p + "333,3 мл, на карточке 450 мл", why("Напиток 0,3333 л", 333.3, 1, "Напиток 0,45 л"));
    check("узкий пробел в наряде", p + "500 мл, на карточке 700 мл", why("Сок 0,5\u202fл", 500, 1, "Сок 700 мл"));
    check("неразрывный пробел карточки", p + "500 мл, на карточке 700 мл", why("Сок 0,5 л", 500, 1, "Сок 700\u00a0мл"));
    check("две упаковки", p + "200 мл, на карточке 250 мл", why("Сок 2×200 мл", 200, 2, "Сок 250 мл"));
    check("общий размер без единицы", p + "400 (единица не определена), на карточке 250 мл", why("Сок 2×200 мл", 400, 2, "Сок 250 мл"));
    check("масса и объем", p + "190 г, на карточке 250 мл", why("Майонез 190 г", 190, 1, "Майонез 250 мл"));
    check("объем и масса", p + "200 мл, на карточке 250 г", why("Майонез 200 мл", 200, 1, "Майонез 250 г"));
    check("масса и объем в названии", p + "190 г, на карточке 250 мл", why("Майонез 190 г 200 мл", 190, 1, "Майонез 250 мл"));
    check("в наряде единица неизвестна", p + "200 (единица не определена), на карточке 250 мл", why("Майонез", 200, 1, "Майонез 250 мл"));
    check("несовпадающий размер в названии", p + "190 (единица не определена), на карточке 250 мл", why("Майонез 200 мл", 190, 1, "Майонез 250 мл"));
    check("две единицы одного числа", p + "200 (единица не определена), на карточке 250 мл", why("Майонез 200 г 200 мл", 200, 1, "Майонез 250 мл"));
    check("прежний текст массы", p + "400 г, на карточке 500 г", why("Сыр", 400, 1, "Сыр 500 г"));
    check("допуск 30", "", why("Молоко 930 мл", 930, 1, "Молоко 900 мл"));
    check("допуск 40", "", why("Молоко 1000 мл", 1000, 1, "Молоко 1040 мл"));
    check("за пределами допуска", p + "1000 мл, на карточке 1041 мл", why("Молоко 1000 мл", 1000, 1, "Молоко 1041 мл"));
    check("неизвестный размер карточки", "", why("Сок 200 мл", 200, 1, "Сок"));
    check("пробел в карточке", p + "200 мл, на карточке 250 мл", why("Сок 200 мл", 200, 1, "Сок 250\u202fмл"));
    check("литр прописью", p + "500 мл, на карточке 1000 мл", why("Сок 0,5 литра", 500, 1, "Сок 1 литр"));
    check("пробел в числе", p + "500 мл, на карточке 1000 мл", why("Сок 500 мл", 500, 1, "Сок 1\u202f000 мл"));
    check("единицы важнее допуска", p + "500 мл, на карточке 500 г", why("Соус 500 мл", 500, 1, "Соус 500 г"));
    check("масса вместо объёма", p + "500 г, на карточке 500 мл", why("Соус 500 г", 500, 1, "Соус 500 мл"));
    check("те же миллилитры", "", why("Сок 1л", 1000, 1, "Сок 1 000 мл"));
    check("единицы и допуск", "", why("Сок 0,5 л", 500, 1, "Сок 490 миллилитров"));
    if (failures != 0) throw new AssertionError("Ошибок: " + failures);
  }
}
'''.replace("CONSTANTS", constants).replace("METHODS", "\n".join(pieces))
    (tmp_path / "PackLabelHarness.java").write_text(harness, encoding="utf-8")
    javac, java = shutil.which("javac"), shutil.which("java")
    if javac and java:
        result = subprocess.run([javac, "-encoding", "UTF-8", "PackLabelHarness.java"],
                                cwd=tmp_path, text=True, capture_output=True, encoding="utf-8", timeout=120)
        assert result.returncode == 0, result.stdout + result.stderr
        result = subprocess.run([java, "-Dfile.encoding=UTF-8", "PackLabelHarness"],
                                cwd=tmp_path, text=True, capture_output=True, encoding="utf-8", timeout=120)
    else:
        docker = shutil.which("docker")
        if not docker:
            pytest.skip("Для исполнения методов нужен JDK или локальный образ korzina-apk")
        image = subprocess.run([docker, "image", "inspect", "korzina-apk"],
                               capture_output=True, timeout=30)
        if image.returncode:
            pytest.skip("Нет локального образа korzina-apk")
        result = subprocess.run(
            [docker, "run", "--rm", "--network", "none", "--pull", "never",
             "-v", f"{tmp_path}:/work", "-w", "/work", "korzina-apk", "sh", "-c",
             "javac -encoding UTF-8 PackLabelHarness.java && java -Dfile.encoding=UTF-8 PackLabelHarness"],
            text=True, capture_output=True, encoding="utf-8", timeout=120,
        )
    assert result.returncode == 0, result.stdout + result.stderr
