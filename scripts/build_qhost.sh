#!/bin/sh
# POSIX optional process broker and capability query, no SDK required.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
out=${1:-"${CARGO_TARGET_DIR:-$root/target}/qisa"}
mkdir -p "$out"
"${CC:-cc}" -std=c11 -O2 "$root/runtime/cudaq/broker.c" -ldl -lm -o "$out/aq-broker"
"${AETHC:-aethc}" build "$root/tools/quantum/aqprobe.aeth" --sysroot "$root" \
    --backend "${AETHER_BACKEND:-llvm}" -O2 -o "$out/aqprobe"
