#!/bin/sh
# Only jq and system utilities are used by the assertions. Every program
# under test runs with just the freshly built native tools on PATH.
set -eu
root=$(CDPATH= cd -- "$(dirname "$0")/../.." && pwd -P)
bin=$(CDPATH= cd -- "$1" && pwd -P)
out=$2
case "$out" in /*) ;; *) echo 'need absolute fresh output directory' >&2; exit 2;; esac
mkdir -p "$(dirname "$out")"
mkdir "$out"
cd "$out"
native() { PATH="$bin" "$bin/jxz" "$@"; }
build() { native qisa build "$@"; }
expect() {
    name=$1
    status=$2
    case "$status" in counterexample) expected=1;; insufficient) expected=2;; *) expected=0;; esac
    shift 2
    rc=0
    native equiv "$@" >"$name.json" || rc=$?
    if [ "$rc" != "$expected" ] || ! jq -e --arg s "$status" '
      .schema=="aether.equiv/1" and .status==$s and .domain and .assumptions and
      .method and .reason and .scope and has("abs_tol") and has("rel_tol") and has("seed") and
      ((.counterexample!=null)==($s=="counterexample")) and .argv[0:2]==["jxz","equiv"]
    ' "$name.json" >/dev/null; then
        echo "$name returned $rc, wanted $status" >&2
        cat "$name.json" >&2
        exit 1
    fi
    cat "$name.json" >>results.jsonl
}
expect poly proved poly 'x 1 + x 1 - *' 'x x * 1 -'
expect coefficient counterexample poly 'x x *' 'x'
expect invalid-cancel insufficient poly 'x x /' '1'
expect integer exhaustive int -12 12 'x x +' '2 x *'
expect overflow counterexample int 9223372036854775807 9223372036854775807 'x 1 + 1 -' 'x'
jq -e '.counterexample.left_error==71' overflow.json >/dev/null
expect too-large insufficient int -4096 4096 x x
expect rational exhaustive rational -10 10 3 'x 2 / x 2 / +' x
expect pole counterexample rational -1 1 3 'x x /' 1
jq -e '.counterexample.x==[0,1] and .counterexample.left_error==72' pole.json >/dev/null
expect denominator insufficient rational 0 2 0 x x
expect field exhaustive field 5 'x x * x * x * x *' x
expect finite-pole counterexample field 5 'x x /' 1
expect composite insufficient field 15 x x
expect fp numerical tensor '[[1,2],[3,4]]' '[[1,2],[3,4.000000001]]' approx 0 1e-9
expect finite counterexample tensor '[0,2,3]' '[1,6,3]' approx 1e-6 1e-6
jq -e '.counterexample.index==0 and .scope.max_abs==4 and .scope.max_abs_at==1' finite.json >/dev/null
expect negative-zero counterexample tensor '[-0.0]' '[0.0]' strict
expect reorder counterexample tensor '[0.0]' '[1.0]' replay
expect shapes counterexample tensor '[[1,2]]' '[[1],[2]]' strict
expect incomplete insufficient tensor '[[1,2],[3]]' '[[1,2],[3]]' strict
expect nan insufficient tensor '["NaN"]' '["NaN"]' approx 0 0
expect inf numerical tensor '["Inf","-Inf"]' '["Inf","-Inf"]' replay
expect nonfinite counterexample tensor '["Inf"]' '["-Inf"]' approx 0 0
expect stats statistical histogram '[500000,500000]' '[500300,499700]' 1000000 0.02 0.99 731
expect stats-fail counterexample histogram '[500000,500000]' '[700000,300000]' 1000000 0.02 0.99 731
expect tiny insufficient histogram '[5,5]' '[5,5]' 10 0.02 0.99 731
expect stopped insufficient histogram '[5,5]' '[5,5]' 1000000 0.02 0.99 731

build "$root/examples/math/phase.aeth" phase.aqi 0.7 0.2
native qisa fold-bound phase.aqi folded.aqi
expect full numerical unitary phase.aqi folded.aqi absolute
jq -e '.scope.checked==32 and .reason=="complete_operator" and .scope.max_abs<1e-12
    and .left_sha256!=.right_sha256' full.json >/dev/null
expect process numerical process phase.aqi folded.aqi
expect budget insufficient process phase.aqi folded.aqi 1
expect invalid insufficient unitary phase.aqi absent.aqi absolute
native qisa observe cpu phase.aqi "$root/examples/math/phase.json" > gradient.json
jq -e 'def close($x): (. - $x) as $d | ($d<1e-12 and $d> -1e-12);
       .retained==0 and (.results[0] |
       (.energy|close((0.7|sin)*(0.325|cos))) and
       (.gradient[0]|close((0.7|cos)*(0.325|cos))) and
       (.gradient[1]|close(-1*(0.7|sin)*(0.325|sin))))' gradient.json >/dev/null
cat >rotation.aeth <<'END'
fn kernel(theta:f64) {
    let q:Qubit=qalloc();
    init(q);
    rz(q,theta);
    suspend();
    reset(q);
    qfree(q);
}
END
build rotation.aeth zero.aqi 0
build rotation.aeth turn.aqi 6.283185307179586
expect isolated numerical unitary zero.aqi turn.aqi phase
expect controlled counterexample unitary zero.aqi turn.aqi controlled
jq -e '.scope.max_abs>1.99' controlled.json >/dev/null

# Identical measurement distribution and final bits; measurement order
# and one time bin differ. A histogram cannot catch either change.
cat >event.aeth <<'END'
fn kernel() {
    let q:QReg=qreg(2); init(q); h(q[0]); cx(q[0],q[1]);
    let x:Bit=mz(q[0]);
    suspend();
    let y:Bit=mz(q[1]);
    reset(q); qfree(q);
}
END
sed 's/mz(q\[0\])/mz(q[1])/;s/let y:Bit=mz(q\[1\])/let y:Bit=mz(q[0])/' event.aeth >order.aeth
sed '/suspend()/d; /let y:Bit/a\
    suspend();
' event.aeth >bin.aeth
for c in event order bin; do
    build "$c.aeth" "$c.aqi"
    native qisa sample --json blocks "$c.aqi" 4096 731 3 >"$c-counts.json"
    jq -e '.counts[1]==0 and .counts[2]==0 and .counts[0]+.counts[3]==4096' "$c-counts.json" >/dev/null
done
for c in order bin; do
    jq -es '.[0].counts==.[1].counts' event-counts.json "$c-counts.json" >/dev/null
    expect "$c" counterexample process event.aqi "$c.aqi"
done
build "$root/examples/vqpu/feedback.aeth" feedback.aqi
expect feedback numerical process feedback.aqi feedback.aqi
identity='[[1,0,0,0,0,0,1,0]]'
dephase='[[1,0,0,0,0,0,0,0],[0,0,0,0,0,0,1,0]]'
expect kraus numerical channel "$dephase" '[[0,0,0,0,0,0,1,0],[1,0,0,0,0,0,0,0]]'
expect coherences counterexample channel "$identity" "$dephase"
expect invalid-channel insufficient channel "$identity" '[[1,0,0,0,0,0,0,0]]'
jq -s 'group_by(.status) | map({status:.[0].status,count:length})' results.jsonl
