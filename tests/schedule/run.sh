#!/bin/sh
# Sequential CPU smoke test or actual device matrix.
# sh tests/schedule/run.sh quick|full ABS_BIN ABS_NEW_OUTPUT
set -eu
mode=$1
bin=$(CDPATH= cd -- "$2" && pwd -P)
out=$3
case "$out" in /*) ;; *) echo 'need fresh absolute output path' >&2; exit 2;; esac
case "$mode" in quick|full) ;; *) exit 2;; esac
root=$(CDPATH= cd -- "$(dirname "$0")/../.." && pwd -P)
. "$root/tests/sha256.sh"
mkdir -p "$(dirname "$out")"; mkdir "$out"
mkdir "$out/inputs" "$out/raw"
export MVK_CONFIG_LOG_LEVEL=1
"${AETHC:-aethc-native}" build "$root/tests/schedule/circuit.aeth" --sysroot "$root" \
    --backend llvm -O2 -o "$out/generate"
"${AETHC:-aethc-native}" build "$root/tests/schedule/readback.aeth" --sysroot "$root" \
    --backend llvm -O2 -o "$out/readback"
cd "$out"
native() { PATH="$bin" "$bin/jxz" qisa "$@"; }
native build "$root/examples/math/phase.aeth" inputs/phase.aqi 0.7 0.2
native fold-bound inputs/phase.aqi inputs/folded.aqi
# Bind both kinds of evidence to the actual inputs before scheduling.
PATH="$bin" "$bin/jxz" equiv unitary inputs/phase.aqi inputs/folded.aqi absolute >phase-unitary.json
PATH="$bin" "$bin/jxz" equiv process inputs/phase.aqi inputs/folded.aqi >phase-process.json
native schedule run auto inputs/folded.aqi fp32 uncalibrated.f32 >uncalibrated.json
jq -e '.selected=="cpu" and .reason=="uncalibrated_cpu" and .fallback==false' uncalibrated.json >/dev/null
native schedule run cpu inputs/phase.aqi fp32 base.f32 >base.json
mkdir empty-path
PATH="$out/empty-path" "$bin/jxz" qisa schedule run cpu inputs/phase.aqi fp32 direct.f32 >direct.json
cmp base.f32 direct.f32

./generate 22 12 0 0 inputs/budget.aqi
refuse() {
    name=$1;shift
    cp base.f32 keep.f32
    rc=0
    native schedule run "$@" >"$name.json" || rc=$?
    [ "$rc" = 2 ]
    jq -e '.status=="error" and .fallback==false' "$name.json" >/dev/null
    cmp base.f32 keep.f32
}
refuse budget cpu inputs/budget.aqi fp32 keep.f32 --budget-mib 1
./generate 28 12 0 0 inputs/stress.aqi
refuse large cpu inputs/stress.aqi fp32 keep.f32 --budget-mib 1 --axis 26 --shots 1
jq -e '.candidates[0].reason=="budget" and .host_plan_bytes>2147483648' large.json >/dev/null
refuse axis cpu inputs/stress.aqi fp32 keep.f32 --budget-mib 1 --axis 28 --shots 1
jq -e '.stage=="verified_unitary_prefix"' axis.json >/dev/null
refuse busy cpu inputs/phase.aqi fp32 keep.f32 --cpu-load 100
refuse precision auto inputs/phase.aqi fp64 keep.f32
printf '{"schema":"aether.cost/1","points":[{}]}' >bad.json
refuse malformed auto inputs/phase.aqi fp32 keep.f32 --cache bad.json
jq -e '.candidates[0].reason=="budget"' budget.json >/dev/null
# Calibrate the consumer program itself on available providers. Keep
# these receipts separate from the independent train and holdout sets.
engines=cpu
native schedule bench cpu inputs/folded.aqi fp32 --repeat 11 >probe-cpu.json
set -- probe-cpu.json
: >skipped.jsonl
if [ "$mode" = full ]; then
    case "$(uname -s)" in Darwin) defaults="metal vulkan";; Linux) defaults="cuda vulkan";; *) defaults="vulkan";; esac
    for be in ${AETHER_TEST_DEVICES:-$defaults}; do
        case "$be" in metal|vulkan|cuda) ;; *) exit 2;; esac
        rc=0
        native schedule bench "$be" inputs/folded.aqi fp32 --repeat 11 >"probe-$be.json" || rc=$?
        if [ "$rc" = 0 ]; then
            engines="$engines $be"
            set -- "$@" "probe-$be.json"
        elif jq -e --arg b "$be" '.stage=="admission" and any(.candidates[]; .engine==$b and .reason=="unavailable")' \
            "probe-$be.json" >/dev/null; then
            jq -c --arg b "$be" '{engine:$b,reason:"provider or hardware unavailable",candidates}' "probe-$be.json" >>skipped.jsonl
            if [ "${AETHER_REQUIRE_DEVICES:-0}" = 1 ]; then exit 1; fi
        else
            echo "Device failed, inspect probe-$be.json" >&2;exit 1
        fi
    done
fi
native schedule cache phase-costs.json "$@" >phase-merge.json
native schedule run auto inputs/folded.aqi fp32 auto.f32 --cache phase-costs.json --checksum sha256 >folded.json
image_sha=$(aether_file_sha256 inputs/folded.aqi)
output_sha=$(aether_file_sha256 auto.f32)
jq -e --arg image "$image_sha" --arg digest "$output_sha" \
    '.status=="ok" and .program_sha256==$image and .output_bytes==32 and .output_sha256==$digest and
     .publish_ns>0 and (.runtime_sha256|length)==64 and .reason=="measured_with_setup" and
     (.selected as $chosen | any(.candidates[]; .engine==$chosen and .estimate_ns>0))' folded.json >/dev/null
for part in auto base; do
    ./readback "$part.f32" >"$part.vector"
done
PATH="$bin" "$bin/jxz" equiv tensor "$(cat base.vector)" "$(cat auto.vector)" approx 2e-6 2e-6 >phase-fp32.json
jq -e '.scope.checked==8 and .status=="numerical"' phase-fp32.json >/dev/null
printf 'calibrating %s\n' "$engines"
: >calibration.jsonl
case_args() {
    depth=12;mix=0;batch=1;work=fresh;shots=0
    case "$1" in
        single) ;;
        live) work=resident;;
        sampled) shots=4096;;
        mixed) mix=1;work=resident;;
        batch) batch=4;;
        deep) depth=48;mix=1;shots=4096;work=resident;;
        *) exit 2;;
    esac
}
# Raw measurements retain all phases. Oracles and publication are separate.
one() {
    label=$1;arm=$2;shift 2
    file="raw/$label-$arm.json"
    rc=0
    native schedule bench "$arm" "$input" fp32 --repeat "$reps" --scope "$scope" --prefer "$goal" \
        --work "$work" --batch "$batch" --shots "$shots" --seed 731 "$@" >"$file" || rc=$?
    if [ "$rc" -ne 0 ] || ! jq -e --argjson n "$reps" '
        .status=="ok" and .fallback==false and .norm_error<=1e-5 and
        .warm_repetitions==$n and (.samples|length)==($n+1) and
        .profile.p50_ns>0 and .profile.p95_ns>=.profile.p50_ns and
        all(.samples[]; .submits==.compute_submits+.transfer_submits and
            .transfer_bytes<=.bytes_down and ((.transfer_submits==0)==(.transfer_bytes==0))) and
        (if .selected=="cpu" then all(.samples[];.submits==0 and .compute_submits==0)
         else .max_cpu_delta<=2e-6 and all(.samples[];.compute_submits==1 and .passes>0 and .bytes_down>0) end)
    ' "$file" >/dev/null; then
        echo "failed $label $arm, inspect $file" >&2
        exit 1
    fi
}
run_case() {
    phase=$1;shape=$2;q=$3;variant=$4;scope=$5;goal=$6
    if [ "$phase" = test ]; then
        case "${SV_TEST_VARIANT:-0}" in 0) ;; 4) variant=$((variant+4));; *) exit 2;; esac
    fi
    case_args "$shape"
    id="$phase-$shape-$q-$variant-$scope-$goal"
    input="inputs/$id.aqi"
    ./generate "$q" "$depth" "$mix" "$variant" "$input"
    reps=21
    if [ "$q" -ge 20 ]; then reps=9;fi
    if [ "$mode" = quick ]; then reps=5;fi
    for engine in $engines;do
        one "$id" "$engine"
    done
    if [ "$phase" = test ];then
        one "$id" auto --cache costs.json
        jq -sc -e --arg id "$id" --arg shape "$shape" --argjson q "$q" -f "$root/tests/schedule/compare.jq" \
            raw/"$id"-*.json >>holdout.jsonl
    else
        jq -c --arg id "$id" --arg shape "$shape" \
            '{id:$id,shape:$shape,engine:.selected,program:.program_sha256,profile}' raw/"$id"-*.json >>calibration.jsonl
    fi
    echo "$id complete"
}
if [ "$mode" = full ];then
    sizes='6 8 10 12 14 16 18 20 22'
    shapes='single live sampled batch mixed deep'
else
    sizes='6 8 12 16';shapes='single deep'
fi
for kind in $shapes;do
    for size in $sizes;do run_case train "$kind" "$size" 0 warm throughput;done
done
# Only densely sample where measured CPU/GPU curves cross.
jq -sr -f "$root/tests/schedule/crossings.jq" calibration.jsonl >crossings.tsv
awk '{print $1,$3+1}' crossings.tsv | sort -u >refine.txt
if [ "$mode" = full ];then
    while read -r kind size;do
        [ -n "$kind" ] || continue
        run_case refine "$kind" "$size" 0 warm throughput
    done <refine.txt
fi
native schedule cache costs.json raw/*.json >merged.json
jq -ne --slurpfile raw calibration.jsonl --slurpfile costs costs.json '
    ($raw|map(.profile)|sort)==($costs[0].points|sort) and $costs[0].schema=="aether.cost/1"' >/dev/null
cp costs.json intact.json
training=raw/train-single-6-0-warm-throughput-cpu.json
bad_cache() {
    rc=0
    native schedule cache costs.json "$@" >invalid-merge.json || rc=$?
    [ "$rc" = 2 ]
    jq -e '.status=="error"' invalid-merge.json >/dev/null
    cmp intact.json costs.json
}
bad_cache "$training" "$training"
bad_cache budget.json
bad_cache costs.json
jq 'del(.samples[] | .compute_submits,.transfer_submits,.transfer_bytes)' "$training" >legacy.json
native schedule cache legacy-costs.json legacy.json >legacy-merge.json
jq -ne --slurpfile legacy legacy-costs.json --slurpfile cur "$training" \
    '$legacy[0].points==[$cur[0].profile]' >/dev/null
for change in '.profile.p95_ns+=1' '.samples|=.[1:]' '.profile.readout=2' \
              '.candidates[0].signature=0' '.requested="auto"' '.samples[1].submits=1' \
              '.samples[1].compute_submits=1' '.samples[1].transfer_bytes=4' \
              '.samples[1].bytes_down+=4' 'del(.samples[1].bytes_up)' \
              'del(.samples[1].transfer_submits)' 'del(.samples[0] | .compute_submits,.transfer_submits,.transfer_bytes)'; do
    jq "$change" "$training" >inconsistent.json
    bad_cache inconsistent.json
done
: >holdout.jsonl
if [ "$mode" = full ];then
    for kind in $shapes;do
        for size in 7 11 13 15 17 19 21;do
            run_case test "$kind" "$size" 1 warm throughput
        done
        run_case test "$kind" 14 2 warm latency
        run_case test "$kind" 16 3 cold latency
        run_case test "$kind" 22 4 cold latency
    done
else
    run_case test single 7 1 warm throughput
    run_case test deep 12 2 warm latency
    run_case test single 16 3 cold latency
fi
jq -s -e 'length>0 and all(.[]; .auto_ns>0 and .cpu_ns>0 and .best_ns>0)' holdout.jsonl >/dev/null
jq -n -e --slurpfile train calibration.jsonl --slurpfile test holdout.jsonl \
    '([$test[].program]-[$train[].program])|length==($test|length)' >/dev/null
jq -s -f "$root/tests/schedule/summary.jq" holdout.jsonl >summary.json
cat summary.json
