#!/bin/sh
# Host JIT and project drivers use either spelling. Keep duplicate
# detection independent of whether a target changed the layout.
set -eu
compiler=${AETHC:-aethc-native}
out=$1
mkdir -p "$out"
cd "$out"
printf '%s\n' 'fn main()->i32 {0}' > host.aeth
for backend in llvm c; do
    "$compiler" build host.aeth --backend "$backend" --target native -o "host-$backend"
    "./host-$backend"
    "$compiler" host.aeth --backend "$backend" --target=native --emit-obj -o "$backend.o"
    test -s "$backend.o"
done
for other in native aarch64-unknown-none bad; do
    if "$compiler" host.aeth --target=native --target "$other" --emit-obj -o duplicate.o > duplicate.log 2>&1; then exit 1; fi
    grep 'duplicate --target' duplicate.log
done
test ! -e duplicate.o
