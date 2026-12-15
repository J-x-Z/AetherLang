#!/bin/sh
# Build the standalone compiler using either existing Core toolchain.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
out=${1:-"${CARGO_TARGET_DIR:-$root/target}/device"}
mkdir -p "$out"
"${AETHC:-aethc}" build "$root/src_aether/core/devicec.aeth" --sysroot "$root" --backend "${AETHER_BACKEND:-llvm}" -O2 -o "$out/devicec"
cp "$root/scripts/device.py" "$out/aether-device"
cp "$root/runtime/compute/device_cpu.h" "$out/device_cpu.h"
chmod +x "$out/aether-device"
