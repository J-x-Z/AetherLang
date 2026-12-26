#!/bin/sh
# Local POSIX development SDK. Only stdlib and the optional verifier
# reference the checkout. Never replace a released SDK in place.
set -eu
root=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd -P)
seed=$(command -v "${AETHC_SEED:-aethc}")
case "$seed" in /*) ;; *) seed=$(cd "$(dirname "$seed")" && pwd -P)/$(basename "$seed");; esac
case "${1:-}" in /*) ;; *) echo 'usage: sh scripts/build_native_sdk.sh ABS_NEW_DIRECTORY [--bundle-composite]' >&2;exit 2;; esac
composite=${2:-}
if [ "$#" -gt 2 ] || { [ -n "$composite" ] && [ "$composite" != --bundle-composite ]; }; then
    echo 'expected --bundle-composite after the new directory' >&2
    exit 2
fi
mkdir "$1"
out=$(CDPATH= cd -- "$1" && pwd -P)
if [ -f .aether-llvm ] || [ -n "${AETHER_LLVM_VERSION:-}${AETHER_LLVM_PREFIX:-}${AETHER_LLVM_CPU:-}" ]; then
    . "$root/scripts/llvm-select.sh"
    aether_find_llvm driver
    export CC="${CC:-$root/scripts/aether-cc}"
fi
cd "$out"
mkdir bin bootstrap tmp
export TMPDIR="$out/tmp" CLANG_MODULE_CACHE_PATH="$out/tmp/modules"
# Normal JXZ builds invoke aethc. Keep them independent of the seed.
ln -s aethc-native bin/aethc
ln -s "$root/stdlib" bin/stdlib
# Match the installed kit's isolated launcher and AETHER_PYTHON override.
mkdir bin/tools
ln -s "$root/tools/verify" bin/tools/verify
cp "$root/scripts/aether-verify" bin/aether-verify
cp "$root/scripts/aether04" "$root/scripts/aether-cc" "$root/scripts/llvm-select.sh" "$root/scripts/aether-ir" bin/
src=$root/src_aether/core/aethc.aeth
case "${AETHER_SEED_BACKEND:-llvm}" in
    c|llvm) ;;
    *) echo 'AETHER_SEED_BACKEND must be c or llvm' >&2;exit 2;;
esac
compile() { "$1" build "$src" --sysroot "$root" --backend "${3:-llvm}" -O2 -o "$2"; }
# Only this first invocation requires the Rust seed. Stage 1 writes LLVM IR
# directly, so a C-only seed and Clang suffice without an LLVM SDK.
compile "$seed" "$out/bootstrap/stage1" "${AETHER_SEED_BACKEND:-llvm}"
compile "$out/bootstrap/stage1" "$out/bin/aethc-native"
export AETHC="$out/bin/aethc-native" AETHER_BACKEND=llvm
for ir in c llvm; do
    "$out/bootstrap/stage1" "$src" --emit-"$ir" --sysroot "$root" -o "bootstrap/first.$ir"
    "$AETHC" "$src" --emit-"$ir" --sysroot "$root" -o "bootstrap/second.$ir"
    cmp "bootstrap/first.$ir" "bootstrap/second.$ir"
done
"$AETHC" --version
sh "$root/jxz/build.sh" "$out/bin/jxz"
for part in device qisa qhost; do
    sh "$root/scripts/build_$part.sh" "$out/bin"
done
"$AETHC" build "$root/tools/graphics/main.aeth" --sysroot "$root" --backend llvm -O2 -o "$out/bin/aether-graphics"
for part in systems protocol dx profile blocks input transport; do
    tool=$part
    if [ "$part" = systems ]; then tool=vdevice; fi
    set -- "$root/tools/$part/main.aeth"
    if [ "$part" = protocol ]; then
        "${CC:-clang}" -std=c11 -O2 -c "$root/tools/protocol/xml_reader.c" -o "$out/bootstrap/xml_reader.o"
        set -- "$root/tools/protocol/driver.aeth" --link-object "$out/bootstrap/xml_reader.o" -l expat
    elif [ "$part" = transport ]; then
        set -- "$@" -I "$root/tools/protocol"
    fi
    "$AETHC" build "$@" --sysroot "$root" --backend llvm -O2 \
        -I "$root/src_aether/core" -o "$out/bin/aether-$tool"
    "$out/bin/aether-$tool" --version
done
if [ "$composite" = --bundle-composite ]; then
    "${AETHER_PYTHON:-python3}" -B "$root/scripts/build_composite.py" --compiler "$AETHC" --out "$out/bin/composite"
fi
"$out/bin/jxz" --version
echo "Self-hosted C and LLVM fixed point verified. Add $out/bin to PATH for this shell."
