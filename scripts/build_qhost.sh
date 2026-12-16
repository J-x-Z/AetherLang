#!/bin/sh
# Native portable requests and optional POSIX broker, no SDK required.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
out=${1:-"${CARGO_TARGET_DIR:-$root/target}/qisa"}
mkdir -p "$out"
"${CC:-cc}" -std=c11 -O2 "$root/runtime/cudaq/broker.c" -ldl -lm -o "$out/aq-broker"
"${AETHC:-aethc}" build "$root/tools/quantum/aqprobe.aeth" --sysroot "$root" \
    --backend "${AETHER_BACKEND:-llvm}" -O2 -o "$out/aqprobe"
scratch=$(mktemp -d "$out/.native.XXXXXXXX")
trap 'rm -f "$scratch/loader.o"; rmdir "$scratch"' EXIT
"${CC:-cc}" -std=c11 -O2 -c "$root/runtime/compute/loader.c" -o "$scratch/loader.o"
set -- --link-object "$scratch/loader.o"
if [ "$(uname -s)" != Darwin ]; then set -- "$@" -l dl; fi
"${AETHC:-aethc}" build "$root/tools/quantum/qplugins.aeth" --sysroot "$root" \
    --backend "${AETHER_BACKEND:-llvm}" -O2 "$@" -o "$out/aether-qplugins"
