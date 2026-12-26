#!/bin/sh
# Isolated, local-only development server. The platform shim never evaluates
# a model and cannot choose an interface other than loopback.
set -eu
root=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd -P)
: "${AETHC:=aethc-native}" "${CC:=cc}" "${AETHER_BACKEND:=llvm}"
out=${1:?usage: build_inference.sh NEW_OUTPUT_FILE}
dir=$(dirname "$out")
mkdir -p "$dir"
stage=$(mktemp -d "$dir/.service.XXXXXX")
trap 'rm -f "$stage/platform.o"; rmdir "$stage"' EXIT
"$CC" -std=c11 -Wall -Wextra -Werror -O2 -pthread -c "$root/runtime/tasks/platform.c" -o "$stage/platform.o"
"$AETHC" build "$root/examples/inference/server.aeth" --sysroot "$root" --backend "$AETHER_BACKEND" -O2 \
    --link-object "$stage/platform.o" -l pthread -o "$out"
