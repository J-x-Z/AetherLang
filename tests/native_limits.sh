#!/bin/sh
# Validate every byte of the largest supported portable native requests.
# Usage is separate from the quick suite to bound disk use.
# Little-endian host, >= 512 MiB spare RAM and 100 MiB disk. No GPU needed.
set -eu
case "${1:-}:${2:-}" in /*:/*) ;; *) echo 'usage: sh tests/native_limits.sh ABS_BIN ABS_NEW_OUTPUT' >&2; exit 2;; esac
bin=$(CDPATH= cd -- "$1" && pwd -P)
. "$(dirname "$0")/sha256.sh"
mkdir "$2"
cd "$2"
native() { PATH="$bin" "$bin/aether-qplugins" run native "$1.json" --binary "$2.bin"; }
zeros() { dd if=/dev/zero bs=1048576 count="$1" 2>/dev/null; }
one() { printf '\000\000\000\000\000\000\360\077'; }
zero() { printf '\000\000\000\000\000\000\000\000'; }
check() {
    id=$1
    native "$id" "$id" >"$id.receipt"
    digest=$(aether_file_sha256 "$id.bin")
    jq -e --arg d "$digest" --argjson n "$(wc -c <"$id.bin")" '
        (.worker.python==false and .worker.device=="cpu" and .sha256==$d and .bytes==$n)
    ' "$id.receipt" >/dev/null
    echo "$id $digest"
}
cat >pure.json <<'EOF'
{"extension":"aether.state.v1","program":{"qubits":22,"gates":[{"op":"x","q":[21]},{"op":"x","q":[0]}]}}
EOF
check pure
# |2^21 + 1>. The leading 32 MiB are zero, followed by a zero complex, 1+0i
# and zeros through the end of the state.
{ zeros 32; zero;zero;one;zero; zeros 31; dd if=/dev/zero bs=1048544 count=1 2>/dev/null; } | cmp - pure.bin
jq '.extension="aether.measure.v1"|.shots=4096|.seed=731' pure.json >counts.json
check counts
{ zeros 16; zero;printf '\000\020\000\000\000\000\000\000'; zeros 15; dd if=/dev/zero bs=1048560 count=1 2>/dev/null; } | cmp - counts.bin
cat >rho.json <<'EOF'
{"extension":"aether.density.v1","program":{"qubits":8,"gates":[{"op":"x","q":[7]}]},"channels":[{"name":"amplitude_damping","q":7,"probability":1.0}]}
EOF
check rho
{ one;zero; dd if=/dev/zero bs=1048560 count=1 2>/dev/null; } | cmp - rho.bin
for request in pure counts rho;do
    jq '.program.qubits+=1' "$request.json" >invalid.json
    cp "$request.receipt" previous.bin
    rc=0; native invalid previous >"$request.failure.json" || rc=$?
    test "$rc" = 1
    jq -e '.error==3 and .stage=="execution"' "$request.failure.json" >/dev/null
    cmp "$request.receipt" previous.bin
done
jq -se 'select(length==3 and .[0].result.shape==[4194304] and
              .[1].result.shape==[4194304] and .[2].result.shape==[256,256])' \
    pure.receipt counts.receipt rho.receipt >bounds.json
