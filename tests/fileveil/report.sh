#!/bin/sh
# Join fresh results with explicitly labeled external baselines. No auto-marking.
set -eu
cd "$OUT"
HERE=$(CDPATH= cd "$(dirname "$0")" && pwd -P)
. "$HERE/../sha256.sh"
inspect() {
    image=$1; name=$2; family=$3
    before=$(aether_file_sha256 "$image")
    work/capacity "$image" > work/analysis.json
    test "$(aether_file_sha256 "$image")" = "$before"
    jq -ce --arg id "$name" --arg kind "$family" --arg sha "$before" '
        select(.adjacent_candidates==(.independent_local_pairs+([.excluded[]]|add))) |
        . + {name:$id,kind:$kind,sha256:$sha,input_unchanged:true,
             net_payload_bits:(if $kind=="study" then 6 else 0 end),
             code_overhead_used:(if $kind=="study" then 58 else 0 end),
             reason:(if $kind=="study" then "validated_external_layout"
                     elif .independent_local_pairs<64 then "insufficient_independent_pairs"
                     else "layout_unverified" end)}' work/analysis.json >> work/capacity.ndjson
}
: > work/capacity.ndjson
inspect phase.aqi phase math
# Optional direct handoff from tests/schedule. Bind the actual executable
# image and returned bytes to the independent capacity check. No key or ID.
if [ -n "$FV_WORKFLOW" ]; then
    cmp phase.aqi "$FV_WORKFLOW/inputs/phase.aqi"
    cp "$FV_WORKFLOW/inputs/folded.aqi" folded.aqi
    cp "$FV_WORKFLOW/auto.f32" result.f32
    inspect folded.aqi folded math
    aethc build "$ROOT/tests/schedule/readback.aeth" -O2 -o work/readback
    work/readback result.f32 > work/components.json
    check_phase() {
        input_sha=$(aether_file_sha256 phase.aqi)
        folded_sha=$(aether_file_sha256 folded.aqi)
        state_sha=$(aether_file_sha256 result.f32)
        jq -ne --arg input "$input_sha" --arg image "$folded_sha" --arg bytes "$state_sha" \
            --slurpfile run "$FV_WORKFLOW/folded.json" --slurpfile eq "$1" \
            --slurpfile observable "$FV_WORKFLOW/phase-process.json" --slurpfile operator "$2" \
            --slurpfile prices "$3" --slurpfile value "$4" --slurpfile cap work/analysis.json \
            -f "$HERE/phase.jq"
    }
    proof=$FV_WORKFLOW/phase-fp32.json
    operator=$FV_WORKFLOW/phase-unitary.json
    prices=$FV_WORKFLOW/phase-costs.json
    check_phase "$proof" "$operator" "$prices" work/components.json >workflow.json
    # A passing decision from a different circuit, absent cost data or a
    # jointly changed comparison and state must not suffice.
    jq '.right_sha256=.left_sha256' "$operator" >work/other.json
    jq '.points=[]' "$prices" >work/empty.json
    jq '.[0]=0' work/components.json >work/wrong.json
    jq --slurpfile v work/wrong.json '.argv[4]=($v[0]|tojson)' "$proof" >work/wrong-proof.json
    rejects() {
        msg=$1; shift
        if check_phase "$@" >work/unexpected.json 2>work/why; then exit 1; fi
        grep -F "$msg" work/why >/dev/null
    }
    rejects 'unbound equivalence result' "$proof" work/other.json "$prices" work/components.json
    rejects 'unbound scheduled result' "$proof" "$operator" work/empty.json work/components.json
    rejects 'unbound readback' "$proof" "$operator" "$prices" work/wrong.json
    rejects 'analytic state mismatch' work/wrong-proof.json "$operator" "$prices" work/wrong.json
fi
for program in fit ordinary; do
    case "$program" in fit) file=$ROOT/examples/math/fit.aeth ;; ordinary) file=$ROOT/examples/upgrade/benchmark.aeth ;; esac
    program_sha=$(aether_file_sha256 "$file")
    jq -nc --arg name "$program" --arg sha "$program_sha" '
        {name:$name,kind:"classic",sha256:$sha,adjacent_candidates:0,excluded:{},independent_local_pairs:0,
         net_payload_bits:0,code_overhead_used:0,reason:"no_quantum_circuit"}' >> work/capacity.ndjson
done
if [ -n "$FV_TREE" ]; then
    # Delegate both layout recognition and ID decisions to the pinned external
    # reader. These are real compiled controls, not draws from the uniform model.
    (cd "$REF" && "$PYTHON" -B -c 'import sys; sys.path.insert(0, "src")
from capacity import count
from fixture import S, Path, json, read_order, nearest, xor, mask
folded=Path(sys.argv[2])
print(json.dumps({"phase":count(Path(sys.argv[1])),"folded":count(folded) if folded.is_file() else None,
    "controls":[{"name":f.name, "readback":nearest(xor(read_order(f.read_bytes()),mask()))}
    for prefix in ("w4-", "", "w16-") for label in ("base","copy37")
    for f in [S/(prefix+label+".aqi")]]}))' "$OUT/phase.aqi" "$OUT/folded.aqi") > qisa-controls.json
    for path in "$REF"/scratch/sdk-*.aqi; do
        name=$(basename "$path" .aqi)
        inspect "$path" "${name#sdk-}" sdk
    done
    inspect "$REF/scratch/copy37.aqi" study37 study
    cmp "$REF/scratch/normalized.aqi" "$REF/scratch/base.aqi"
    cmp "$REF/data/linked/example/application.macho" "$REF/scratch/embedded-marked"
    rc=0; "$REF/scratch/crypto" "$OUT/missing-manifest" "$REF/data/linked/example/work.aqi" || rc=$?
    test "$rc" = 2
    test -z "$(find "$OUT" \( -name '*.key' -o -name key.test \) -print)"
fi
jq -s . work/capacity.ndjson > capacity-rows.json
set -- build.json openssl.json theory.json capacity-rows.json
if [ -n "$FV_WORKFLOW" ]; then set -- "$@" workflow.json;fi
if [ -n "$FV_TREE" ]; then
    set -- "$@" negatives.json blocks.json llvm.json paired.json packages.json qisa-controls.json
    for input in version capacity cpu-copies controls mutations embedded linked/binding phase native-matched native-grover crypto open37 open38; do
        set -- "$@" "$REF/data/$input.json"
    done
    if [ "$FV_METAL" = 1 ]; then set -- "$@" "$REF/data/resident.json" "$REF/data/device.json"; fi
fi
jq -ne -f "$HERE/compare.jq" "$@" > fileveil.json
jq -e '.this_run.independent.capacity | any(.[];.name=="phase" and .net_payload_bits==0)' fileveil.json >/dev/null
set -- *.json fit.ll phase.aqi
if [ -n "$FV_WORKFLOW" ]; then set -- "$@" folded.aqi result.f32;fi
if [ -n "$FV_TREE" ]; then
    set -- "$@" archive-verification.txt reference/data/*.json reference/data/linked/binding.json \
        reference/data/linked/example*/*.json controls/blocks.ndjson package/paired.ndjson package/*.tar \
        llvm/*.ll llvm/*/*.check llvm/*/*.ns
fi
aether_sha256sum "$@" > SHA256SUMS
