# Проверка сборки корзин на Android

Эмулятор запускает `NativeCartEngine` из текущей версии проекта.
Скрипт собирает отдельный класс с тестовыми ответами магазинов, настройками и cookies.
Для запуска не нужно входить в магазины, устанавливать APK или запускать сервер.
Скрипт читает исходники приложения и использует `org.json` и `SystemClock` из Android.

Для каждого товара проверяем исходное и конечное количество, какие запросы
ушли в тестовый магазин, сколько сняли, и готова ли позиция к заказу.
Если в корзине пять пачек, а нужны четыре, пятая остаётся у покупателя.
Приложение должно показать расхождение. Отдельно проверяем смену адреса
и версии корзины «Самоката», гостевой вход, ошибку записи, изменение
списка во время сборки и неполные ответы магазина.

## Запуск

Нужны JDK, Android SDK 34 с Build Tools 34.0.0, adb и запущенный эмулятор.
В Bash перейдите в корень проекта. Укажите идентификатор эмулятора
в `device`, а свободный каталог для сборки в `TMPDIR`.

```bash
set -eu
device=emulator-5554
test "$(adb -s "$device" shell getprop ro.kernel.qemu | tr -d '\r')" = 1
build=$(mktemp -d "${TMPDIR:?}/cart-replay.XXXXXX")
target=/data/local/tmp/$(basename "$build").dex
trap 'adb -s "$device" shell rm -f "$target"' EXIT
jar="$ANDROID_HOME/platforms/android-34/android.jar"
mkdir "$build/classes"
python tests/android_cart_replay/prepare.py > "$build/NativeCartEngine.java"
javac -source 8 -target 8 -encoding UTF-8 -cp "$jar" -d "$build/classes" "$build/NativeCartEngine.java"
"$ANDROID_HOME/build-tools/34.0.0/d8" --lib "$jar" --min-api 28 --output "$build" \
    "$build"/classes/ru/moyakorzina/app/*.class
adb -s "$device" push "$build/classes.dex" "$target"
adb -s "$device" shell chmod 444 "$target"
adb -s "$device" shell "CLASSPATH=$target app_process /system/bin ru.moyakorzina.app.NativeCartEngine"
```

При успехе тест выведет `END total=76 failures=0`. Чтобы проверить одну сеть,
добавьте её код в конец команды после `NativeCartEngine`. Доступны
`magnit`, `metro`, `perekrestok` и `samokat`. Компилятор сохраняет временные файлы в `$build`.
После проверки их можно удалить. Тест воспроизводит известные ответы сети.
Сайт магазина и личную корзину нужно проверить отдельно.
