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
"$compiler" build "$root/tools/quantum/equiv.aeth" --sysroot "$root" --backend "$backend" -O2 -o "$out/aether-equiv"

# Sampling and observation need only the generic dynamic-loader object.
# A CPU job does not need an SDK, a provider or a GPU.
scratch=$(mktemp -d "$out/.vqsample.XXXXXXXX")
trap 'rm -f "$scratch/loader.o" "$scratch/metrics.o"; rmdir "$scratch"' EXIT
"${CC:-cc}" -std=c11 -O2 -c "$root/runtime/compute/loader.c" -o "$scratch/loader.o"
set -- --link-object "$scratch/loader.o"
if [ "$(uname -s)" != Darwin ]; then set -- "$@" -l dl; fi
for tool in vqsample vqobserve; do
    "$compiler" build "$root/tools/quantum/$tool.aeth" --sysroot "$root" --backend "$backend" -O2 "$@" -o "$out/$tool"
done
"${CC:-cc}" -std=c11 -O2 -c "$root/runtime/compute/metrics.c" -o "$scratch/metrics.o"
"$compiler" build "$root/tools/quantum/schedule.aeth" --sysroot "$root" --backend "$backend" -O2 \
    "$@" --link-object "$scratch/metrics.o" -o "$out/aether-schedule"
