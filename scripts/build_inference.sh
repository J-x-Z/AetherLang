#!/bin/sh
# Isolated, local-only development server. The platform shim never evaluates
# a model and cannot choose an interface other than loopback.
set -eu
root=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd -P)
: "${AETHC:=aethc-native}" "${CC:=cc}" "${AETHER_BACKEND:=llvm}"
entry=server
if [ "${1:-}" = --client ]; then entry=client; shift; fi
if [ "$#" -ne 1 ] || [ -z "$1" ]; then
    echo 'usage: build_inference.sh [--client] NEW_OUTPUT_FILE' >&2
    exit 64
fi
out=$1
dir=$(dirname "$out")
mkdir -p "$dir"
stage=$(mktemp -d "$dir/.service.XXXXXX")
trap 'rm -f "$stage/platform.o"; rmdir "$stage"' EXIT
set -- -pthread
if [ "$entry" = client ]; then set -- -DAETHER_TASK_NET_ONLY; fi
"$CC" -std=c11 -Wall -Wextra -Werror -O2 "$@" -c "$root/runtime/tasks/platform.c" -o "$stage/platform.o"
set -- -l pthread
if [ "$entry" = client ]; then set --; fi
"$AETHC" build "$root/examples/inference/$entry.aeth" --sysroot "$root" --backend "$AETHER_BACKEND" -O2 \
    --link-object "$stage/platform.o" "$@" -o "$out"
