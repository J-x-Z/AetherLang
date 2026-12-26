#!/bin/sh
# Isolated, local-only development server. The platform shim never evaluates
# a model and cannot choose an interface other than loopback.
set -eu
root=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd -P)
: "${AETHC:=aethc-native}" "${CC:=cc}" "${AETHER_BACKEND:=llvm}"
entry=inference/server
case "${1:-}" in
    --client) entry=inference/client; shift ;;
    --protected)
        entry=security/serve
        shift
        if [ "$#" -ne 2 ] || [ ! -f "$1" ]; then
            echo 'usage: build_inference.sh --protected PATH_TO_LIBCRYPTO NEW_OUTPUT_FILE' >&2
            exit 64
        fi
        crypto=$1
        shift ;;
esac
if [ "$#" -ne 1 ] || [ -z "$1" ]; then
    echo 'usage: build_inference.sh [--client | --protected PATH_TO_LIBCRYPTO] NEW_OUTPUT_FILE' >&2
    exit 64
fi
out=$1
dir=$(dirname "$out")
mkdir -p "$dir"
stage=$(mktemp -d "$dir/.service.XXXXXX")
trap 'rm -f "$stage/platform.o"; rmdir "$stage"' EXIT
set -- -pthread
if [ "$entry" = inference/client ]; then set -- -DAETHER_TASK_NET_ONLY; fi
"$CC" -std=c11 -Wall -Wextra -Werror -O2 "$@" -c "$root/runtime/tasks/platform.c" -o "$stage/platform.o"
set -- -l pthread
if [ "$entry" = inference/client ]; then set --; fi
if [ "$entry" = security/serve ]; then
    set -- "$@" -I "$root/examples/inference" --link-object "$crypto" -l sqlite3
fi
"$AETHC" build "$root/examples/$entry.aeth" --sysroot "$root" --backend "$AETHER_BACKEND" -O2 \
    --link-object "$stage/platform.o" "$@" -o "$out"
