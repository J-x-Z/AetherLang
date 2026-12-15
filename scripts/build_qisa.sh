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

# The sampler needs only the generic dynamic-loader object. GPU provider
# libraries and compiled kernels are explicit arguments at run time.
scratch=$(mktemp -d "$out/.vqsample.XXXXXXXX")
trap 'rm -f "$scratch/loader.o"; rmdir "$scratch"' EXIT
"${CC:-cc}" -std=c11 -O2 -c "$root/runtime/compute/loader.c" -o "$scratch/loader.o"
set -- --link-object "$scratch/loader.o"
if [ "$(uname -s)" != Darwin ]; then set -- "$@" -l dl; fi
"$compiler" build "$root/tools/quantum/vqsample.aeth" --sysroot "$root" --backend "$backend" -O2 "$@" -o "$out/vqsample"
