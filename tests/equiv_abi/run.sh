#!/bin/sh
# sh tests/equiv_abi/run.sh ABS_OUTPUT
# The JSON replay commands run from ABS_OUTPUT. A single input exits with
# 0 (matched), 1 (counterexample), 2 (insufficient), or 3 (invalid arguments).
set -eu
case ${1-} in /*) ;; *) echo 'usage: sh tests/equiv_abi/run.sh ABS_OUTPUT' >&2; exit 2 ;; esac
src=$(CDPATH= cd "$(dirname "$0")" && pwd)
# The self-hosted LLVM path asks the host compiler to consume LLVM IR.
cc=${CC:-clang}
if [ -z "${CC:-}" ] && ! command -v clang >/dev/null 2>&1; then cc=cc; fi
mkdir -p "$1"
cd "$1"
export TMPDIR="$PWD/tmp" CLANG_MODULE_CACHE_PATH="$PWD/modules"
mkdir -p "$TMPDIR"

bounded() (
    if command -v timeout >/dev/null 2>&1; then
        exec timeout -k 5 60 "$@"
    fi
    ulimit -t 60
    exec "$@"
)

{
    uname -srm
    git -C "$src" rev-parse HEAD || :
    for tool in "$cc" aethc aethc-native; do
        command -v "$tool" || continue
        bounded "$tool" --version || :
    done
    if command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$src"/probe.aeth "$src"/oracle.c "$src"/run.sh
        for tool in aethc aethc-native; do
            path=$(command -v "$tool") && shasum -a 256 "$path" || :
        done
    fi
} >toolchain.txt 2>&1

failed=0
: >results.jsonl
unavailable() {
    failed=1
    case $2 in
        124) reason='timeout' ;;
        127) reason='command unavailable' ;;
        0) reason='missing observations' ;;
        *) reason='command failed' ;;
    esac
    printf '{"schema":"aether.equiv/1","object":"compiler","compiler":"%s","backend":"%s","opt":"%s","case":"unavailable","domain":"Packet(-8..9)","assumptions":"host C ABI","method":"C11 reference","abs_tol":0,"rel_tol":0,"seed":null,"scope":"no complete run","status":"insufficient","counterexample":null,"stage":"%s","exit":%d,"reason":"%s","log":"%s.log"}\n' \
        "$compiler" "$backend" "$opt" "$1" "$2" "$reason" "$variant" >>results.jsonl
    echo "$variant: $1 failed (exit $2), see $variant.log" >&2
}

for compiler in aethc aethc-native; do
    for backend in c llvm; do
        for opt in O0 O1 O2 O3; do
            variant=$compiler-$backend-$opt
            bounded "$compiler" build "$src/probe.aeth" --backend "$backend" "-$opt" \
                --emit-obj --cc "$cc" -o "$variant.o" >"$variant.log" 2>&1 ||
                { unavailable compile "$?"; continue; }
            bounded "$cc" -std=c11 -O2 "-DCOMPILER=\"$compiler\"" "-DBACKEND=\"$backend\"" \
                "-DOPT=\"$opt\"" "$src/oracle.c" "$variant.o" -o "$variant" >>"$variant.log" 2>&1 ||
                { unavailable link "$?"; continue; }
            rc=0
            bounded "./$variant" >"$variant.jsonl" 2>>"$variant.log" || rc=$?
            if [ "$rc" -gt 1 ] || [ "$(wc -l <"$variant.jsonl")" -ne 3 ]; then
                unavailable execute "$rc"
                continue
            fi
            cat "$variant.jsonl" >>results.jsonl
            if [ "$rc" -ne 0 ]; then
                echo "$variant: unexpected result, see $variant.jsonl" >&2
                failed=1
            fi
        done
    done
done
echo "$PWD/results.jsonl"
exit "$failed"
