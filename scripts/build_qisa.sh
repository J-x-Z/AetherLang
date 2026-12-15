#!/bin/sh
# Optional, self-contained Core device tools. No vendor SDK or driver probes.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
out=${1:-"${CARGO_TARGET_DIR:-$root/target}/qisa"}
compiler=${AETHC:-aethc}
backend=${AETHER_BACKEND:-llvm}
mkdir -p "$out"
"$compiler" build "$root/src_aether/core/qisac.aeth" --sysroot "$root" --backend "$backend" -O2 -o "$out/qisac"
"$compiler" build "$root/tools/quantum/vqrun.aeth" --sysroot "$root" --backend "$backend" -O2 -o "$out/vqrun"
"$compiler" build "$root/tools/quantum/qresume.aeth" --sysroot "$root" --backend "$backend" -O2 -o "$out/qresume"
