#!/bin/sh
# CPU-only regression. Usage: AETHC=/path/to/aethc-native sh tests/runtime16/run.sh OUT [cycles]
set -eu
: "${1:?provide a scratch directory}"
mkdir -p "$1"
out=$(cd "$1" && pwd)
here=$(CDPATH='' cd "$(dirname "$0")" && pwd)
root=${RUNTIME16_ROOT:-$(cd "$here/../.." && pwd)}
export TMPDIR="$out" CLANG_MODULE_CACHE_PATH="$out/modules"
cc=${CC:-clang}
compiler=${AETHC:-aethc-native}
devicec=${DEVICEC:-$(dirname "$(command -v "$compiler")")/devicec}
backend=${BACKEND:-llvm}
case $(uname -s) in
    Darwin) shared=-dynamiclib ;;
    Linux) shared=-shared ;;
    *) echo "requires POSIX pthreads, dlopen and process RSS support (macOS/Linux)" >&2; exit 2 ;;
esac
for name in vqpu scheduler sample; do
    "$devicec" cpu "$root/runtime/device/$name.aeth" "$out/$name.c"
    "$cc" -std=c11 -O2 -ffp-contract=off -fPIC -pthread "$shared" -Wno-parentheses-equality \
        -I "$root/runtime/compute" "$out/$name.c" -lm -o "$out/$name.so"
done
"$cc" -std=c11 -O2 -pthread -c "$here/provider.c" -o "$out/provider.o"
"$compiler" build "$here/runtime.aeth" -I "$root/stdlib" --backend "$backend" -O2 \
    --link-object "$out/provider.o" -l dl -l pthread -o "$out/runtime16"
"$out/runtime16" "$out/vqpu.so" "$out/scheduler.so" "$out/sample.so" "${2:-8}"
