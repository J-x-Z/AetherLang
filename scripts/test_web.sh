#!/bin/sh
# Browser dependencies are isolated from normal native build and test jobs.
set -eu
[ $# -eq 2 ] || { echo "Usage: sh scripts/test_web.sh PACKAGE NEW_RESULTS_DIR" >&2; exit 2; }
pkg=$(CDPATH= cd -- "$1" && pwd)
mkdir "$2"
results=$(CDPATH= cd -- "$2" && pwd)
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$root"
export PYTHONDONTWRITEBYTECODE=1
sh scripts/build_web.sh verify "$pkg"
node tests/web/adapter.mjs
node tests/web/quantum.mjs "$pkg/public/lab" "$pkg/native/lab" "$results/quantum.json"
node tests/web/editor.mjs "$pkg/public/lab/playground.wasm" "$pkg/public/lab/scalar.wasm" \
    "$pkg/native/editor" "$results" >"$results/editor.json"
if [ "${MINIMAL:-0}" = 1 ]; then
    MINIMAL=1 ENGINES=chromium node tests/web/ui.cjs "$pkg" "$results/ui.json"
else
    node tests/web/memory.mjs >"$results/memory.json"
    python3 -B tests/web/compiler.py
    python3 -B scripts/aether-web.py tests/web/capabilities.aeth --scalar-only --out-dir "$results/capabilities"
    node tests/web/capabilities.cjs "$results/capabilities"
    python3 -B scripts/aether-web.py tests/web/fold.aeth --scalar-only --out-dir "$results/fold" \
        --single-file -o "$results/fold.html"
    python3 -B scripts/aether-web.py tests/web/fold.aeth --target native -o "$results/fold-native"
    node tests/web/plain.cjs "$results"
    node tests/web/sdk.cjs "$pkg/public/lab" "$results/sdk.json"
    node tests/web/ui.cjs "$pkg" "$results/ui.json" "${WEB_TEST_TLS:-}"
    node tests/web/replay.cjs "$pkg" "$results/replay.json"
    cp "$pkg/public/lab/aether.d.ts" tests/web/consumer.ts "$results/"
    if [ -n "${PWROOT:-}" ]; then
        tsc="${PWROOT}/node_modules/.bin/tsc"
    else
        tsc=tsc
    fi
    "$tsc" --target ES2022 --lib ES2022,DOM --module ESNext --moduleResolution bundler \
        --strict --noEmit "$results/consumer.ts"
fi
sh scripts/build_web.sh verify "$pkg"
