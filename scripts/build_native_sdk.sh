#!/bin/sh
# Local POSIX development SDK. Only stdlib and the optional verifier
# reference the checkout. Never replace a released SDK in place.
set -eu
root=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd -P)
seed=$(command -v "${AETHC_SEED:-aethc}")
case "$seed" in /*) ;; *) seed=$(cd "$(dirname "$seed")" && pwd -P)/$(basename "$seed");; esac
case "${1:-}" in /*) ;; *) echo 'usage: sh scripts/build_native_sdk.sh ABS_NEW_DIRECTORY' >&2;exit 2;; esac
mkdir "$1"
out=$(CDPATH= cd -- "$1" && pwd -P)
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
for part in systems protocol dx profile blocks; do
    tool=$part
    if [ "$part" = systems ]; then tool=vdevice; fi
    "$AETHC" build "$root/tools/$part/main.aeth" --sysroot "$root" --backend llvm -O2 \
        -I "$root/src_aether/core" -o "$out/bin/aether-$tool"
    "$out/bin/aether-$tool" --version
done
"$out/bin/jxz" --version
echo "Self-hosted C and LLVM fixed point verified. Add $out/bin to PATH for this shell."
