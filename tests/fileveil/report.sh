#!/bin/sh
# Join fresh results with explicitly labeled external baselines. No auto-marking.
set -eu
cd "$OUT"
HERE=$(CDPATH= cd "$(dirname "$0")" && pwd -P)
sha() { shasum -a 256 "$1" | awk '{print $1}'; }
inspect() {
    image=$1; name=$2; family=$3
    before=$(sha "$image")
    work/capacity "$image" > work/analysis.json
    test "$(sha "$image")" = "$before"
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
for program in fit ordinary; do
    case "$program" in fit) file=$ROOT/examples/math/fit.aeth ;; ordinary) file=$ROOT/examples/upgrade/benchmark.aeth ;; esac
    jq -nc --arg name "$program" --arg sha "$(sha "$file")" '
        {name:$name,kind:"classic",sha256:$sha,adjacent_candidates:0,excluded:{},independent_local_pairs:0,
         net_payload_bits:0,code_overhead_used:0,reason:"no_quantum_circuit"}' >> work/capacity.ndjson
done
if [ -n "$FV_TREE" ]; then
    # Delegate both layout recognition and ID decisions to the pinned external
    # reader. These are real compiled controls, not draws from the uniform model.
    (cd "$REF" && "$PYTHON" -B -c 'import sys; sys.path.insert(0, "src")
from capacity import count
from fixture import S, Path, json, read_order, nearest, xor, mask
print(json.dumps({"phase":count(Path(sys.argv[1])),
    "controls":[{"name":f.name, "readback":nearest(xor(read_order(f.read_bytes()),mask()))}
    for prefix in ("w4-", "", "w16-") for label in ("base","copy37")
    for f in [S/(prefix+label+".aqi")]]}))' "$OUT/phase.aqi") > qisa-controls.json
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
if [ -n "$FV_TREE" ]; then
    set -- "$@" archive-verification.txt reference/data/*.json reference/data/linked/binding.json \
        reference/data/linked/example*/*.json controls/blocks.ndjson package/paired.ndjson package/*.tar \
        llvm/*.ll llvm/*/*.check llvm/*/*.ns
fi
shasum -a 256 "$@" > SHA256SUMS
