#!/bin/sh
# sh tests/native_math.sh quick|full ABS_NEW_OUTPUT
# Every development tool here builds from source with no Python invocation.
# FV_TREE optionally enables a separate pinned external study with its own SDK.
set -eu
umask 077
case "${1:-}:${2:-}" in quick:/*|full:/*) ;; *) echo 'usage: sh tests/native_math.sh quick|full ABS_NEW_OUTPUT' >&2;exit 2;; esac
root=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd -P)
cd "$root"
mode=$1
mkdir "$2"
out=$(CDPATH= cd -- "$2" && pwd -P)
cc=${CC:-clang}
. "$root/tests/sha256.sh"
for tool in jq git "$cc" "${AETHC_SEED:-aethc}";do command -v "$tool" >/dev/null;done
mkdir "$out/logs" "$out/tmp" "$out/cases"
export TMPDIR="$out/tmp" CLANG_MODULE_CACHE_PATH="$out/tmp/modules" MVK_CONFIG_LOG_LEVEL=1
export LC_ALL=C
unset AETHER_DEVICE_BUILD AETHER_DEVICEC AETHER_EQUIV AETHER_QISAC AETHER_SCHEDULE
unset AETHER_VQOBSERVE AETHER_VQRUN AETHER_VQSAMPLE
step() {
    label=$1;shift
    echo "[$mode] $label"
    log=$out/logs/$label.log
    "$@" >"$log" 2>&1 || {
        rc=$?
        tail -n 24 "$log" >&2
        echo "$label failed, see $log" >&2
        exit "$rc"
    }
}
skip() {
    jq -nc --arg name "$1" --arg why "$2" '{engine:$name,reason:$why}' >>"$out/skips.jsonl"
    if [ "${AETHER_REQUIRE_DEVICES:-0}" = 1 ];then echo "$1 required, $2" >&2;exit 1;fi
}
commit=$(git rev-parse HEAD)
git status --short >"$out/status.txt"
seed=$(command -v "${AETHC_SEED:-aethc}")
pinned=${AETHER_BIN:-$(dirname "$seed")}
step sdk sh scripts/build_native_sdk.sh "$out/sdk"
bin=$out/sdk/bin
export PATH="$bin:$PATH" AETHC="$bin/aethc-native" DEVICEC="$bin/devicec"
{
    uname -srm
    "$cc" --version
    "$seed" --version
    "$AETHC" --version
    "$bin/jxz" --version
    jq --version
} >"$out/toolchain.txt"
step targets sh tests/native_target.sh "$out/targets"
step device sh tests/native_device.sh "$bin" "$out/pack"
step plugins sh tests/native_plugins.sh "$bin" "$out/plugins"
step equivalence sh tests/equivalence/run.sh "$bin" "$out/equivalence"
step abi sh tests/equiv_abi/run.sh "$out/abi"
step fit sh tests/equiv_abi/fit.sh "$bin" "$out/fit"
cat "$out/equivalence/results.jsonl" "$out/abi/results.jsonl" >"$out/equivalence.jsonl"
jq -c '.comparison+{variant:.variant,workload:"fit"}' "$out/fit/results.jsonl" >>"$out/equivalence.jsonl"
"$cc" -std=c11 -Wall -Wextra -Werror -O2 -c runtime/compute/loader.c -o "$out/cases/loader.o"
# Run each executable separately so set -e also applies inside every build.
for backend in c llvm;do
    for name in compatibility hosted_libm tensor_autodiff exact_cases symbolic layout_cases fold_cases \
                numeric_equiv quantum_equiv placement sv_budget sv_cases applications network; do
        file=tests/regressions/math/$name.aeth
        program=$out/cases/$name-$backend
        set --
        case $name in
            applications) file=tests/regressions/compute/applications.aeth;;
            network) file=examples/math/network.aeth;;
        esac
        case $name in
            sv_cases|applications)
                set -- --link-object "$out/cases/loader.o"
                if [ "$(uname -s)" != Darwin ];then set -- "$@" -l dl;fi
                ;;
        esac
        "$AETHC" build "$file" --sysroot "$root" --backend "$backend" -O2 "$@" -o "$program" \
            >"$program.build" 2>&1 || { cat "$program.build" >&2;exit 1; }
        if [ "$name" = network ];then
            "$program" "$out/equivalence/phase.aqi" "$out/equivalence/folded.aqi" >"$program.jsonl"
            jq -se 'length==2 and all(.[];.max_squared_error<1e-24 and .temporary_bytes==64 and
                ((.norm-1)|fabs)<1e-12)' "$program.jsonl" >/dev/null
        else
            "$program" >"$program.log" || { cat "$program.log" >&2;exit 1; }
        fi
    done
done
cycles=8
if [ "$mode" = full ];then cycles=2048;fi
step runtime sh tests/runtime16/run.sh "$out/runtime" "$cycles"
grep '^{"provider":"cpu-reference"' "$out/logs/runtime.log" >"$out/runtime.json"
jq -e --argjson n "$cycles" '.cycles==$n and .completed==3*$n and .cancelled==$n and .duplicates==0
    and .recoveries==($n-1)' "$out/runtime.json" >/dev/null
grep -q 'q=22 .*planned=512 actual=512' "$out/logs/runtime.log"
: >"$out/skips.jsonl"
: >"$out/hardware.jsonl"
available=
host=$(uname -s)
if [ "$mode" = full ];then
    if [ "$host" = Darwin ];then targets='metal vulkan';else targets='cuda vulkan';fi
    if [ -z "${AETHER_CUDA_CLANG:-}" ] && [ -x /opt/homebrew/opt/llvm@21/bin/clang ];then
        export AETHER_CUDA_CLANG=/opt/homebrew/opt/llvm@21/bin/clang
    fi
    if [ -z "${CUDA_INCLUDE:-}" ];then
        for inc in /opt/cuda/include /usr/local/cuda/include /usr/include; do
            if [ -f "$inc/cuda.h" ];then export CUDA_INCLUDE="$inc";break;fi
        done
    fi
    if "${AETHER_CUDA_CLANG:-clang}" --print-targets 2>/dev/null |grep -q nvptx64;then
        step ptx sh tests/cuda/run.sh "$bin" "$out/ptx"
    fi
    for dev in ${AETHER_TEST_DEVICES:-$targets}; do
        case "$dev" in
            metal) if [ "$host" != Darwin ]; then skip metal 'requires macOS';continue;fi;;
            cuda)
                if [ "$host" != Linux ];then skip cuda 'requires Linux NVIDIA driver';continue;fi
                if [ ! -s "$out/ptx/summary.json" ] || [ -z "${CUDA_INCLUDE:-}" ]; then
                    skip cuda 'requires NVPTX Clang and CUDA headers';continue
                fi
                if [ -z "${CUDA_LIBRARY:-}" ] && [ ! -e /dev/nvidiactl ];then
                    skip cuda 'NVIDIA device interface unavailable';continue
                fi;;
            vulkan)
                if ! command -v "${GLSLC:-glslc}" >/dev/null; then skip vulkan 'glslc unavailable';continue;fi;;
            *) echo "unknown device $dev" >&2;exit 2;;
        esac
        step "build-$dev" sh scripts/build_device_provider.sh "$dev" "$bin" "$out/build-$dev"
        available="$available $dev"
    done
    if [ "$host" != Linux ];then
        jq -nc '{engine:"cuda",reason:"CUDA execution requires Linux NVIDIA host"}' >>"$out/skips.jsonl"
    fi
fi
# In full mode a single space means no requested provider could be built.
export AETHER_TEST_DEVICES="${available:- }" SV_TEST_VARIANT="${SV_TEST_VARIANT:-4}"
step schedule sh tests/schedule/run.sh "$mode" "$bin" "$out/schedule"
cmp "$out/equivalence/phase.aqi" "$out/schedule/inputs/phase.aqi"
cmp "$out/equivalence/folded.aqi" "$out/schedule/inputs/folded.aqi"
cat "$out/schedule/phase-fp32.json" >>"$out/equivalence.jsonl"
cat "$out/schedule/skipped.jsonl" >>"$out/skips.jsonl"
assets=$bin/runtime/device
for dev in $available;do
    receipt=$out/schedule/probe-$dev.json
    if ! jq -e '.status=="ok"' "$receipt" >/dev/null;then continue;fi
    lib=$assets/$dev.so
    if [ "$dev" = metal ];then lib=$assets/metal.dylib;fi
    step "reference-$dev" "$out/cases/sv_cases-llvm" "$dev" "$lib" "$assets/statevector-$dev.adk" large
    grep '^{"engine":' "$out/logs/reference-$dev.log" >"$out/reference-$dev.jsonl"
    jq -se 'length==9 and all(.[];.amplitudes==4194304 and
        (if .gates==10 then true else .nonzero==.amplitudes end)) and
        (map(.gates)|sort)==[10,10,10,22,22,22,48,48,48]' "$out/reference-$dev.jsonl" >/dev/null
    if [ "$dev" != cuda ];then
        step "applications-$dev" "$out/cases/applications-llvm" "$dev" "$lib"
    fi
    provider_sha=$(aether_file_sha256 "$lib")
    jq -ce --arg dev "$dev" --arg hash "$provider_sha" '
        . as $r | .candidates[] | select(.engine==$dev and $r.selected==$dev) |
        {backend:$dev,name:.device,driver,provider_sha256:$hash,device_id,verified_qubits:22,
         execution:"hardware",evidence:("reference-"+$dev+".jsonl")}' "$receipt" >>"$out/hardware.jsonl"
done
export FV_WORKFLOW="$out/schedule"
if [ -n "${FV_TREE:-}" ];then export AETHER_BIN="$pinned";else export AETHER_BIN="$bin";fi
step fileveil sh tests/fileveil/run.sh "$out/fileveil"
field_run=false
preview=null
if [ -n "${PLYRA_TREE:-}" ] && [ -n "${GODOT4:-}" ];then
    AETHC="$seed" AETHER_SYSROOT="$root" sh tests/plyra_preview.sh "$PLYRA_TREE" "$GODOT4" "$out/mobile" >"$out/logs/field.log" 2>&1
    preview=$(cat "$out/mobile/preview.json")
    field_run=true
elif [ -n "${PLYRA_FIELD:-}" ] && [ -n "${GODOT4:-}" ];then
    AETHC="$seed" AETHER_SYSROOT="$root" sh tests/plyra_field.sh "$PLYRA_FIELD" "$GODOT4" "$out/field" >"$out/logs/field.log" 2>&1
    field_run=true
fi
test "$(git rev-parse HEAD)" = "$commit"
git status --short >"$out/status-final.txt"
cmp "$out/status.txt" "$out/status-final.txt"
ptx=null;test ! -f "$out/ptx/summary.json" || ptx=$(cat "$out/ptx/summary.json")
driver=null;test ! -f "$out/ptx/driver.json" || driver=$(cat "$out/ptx/driver.json")
seed_sha=$(aether_file_sha256 "$seed")
self_sha=$(aether_file_sha256 "$AETHC")
c_sha=$(aether_file_sha256 "$out/sdk/bootstrap/second.c")
ir_sha=$(aether_file_sha256 "$out/sdk/bootstrap/second.llvm")
jq -ne --arg revision "$commit" --arg mode "$mode" --rawfile dirty "$out/status.txt" \
    --arg host "$(uname -srm)" --rawfile toolchain "$out/toolchain.txt" \
    --arg seed "$seed_sha" --arg self "$self_sha" --arg c "$c_sha" \
    --arg ir "$ir_sha" --argjson field "$field_run" \
    --argjson ptx "$ptx" --argjson driver "$driver" --argjson preview "$preview" \
    --slurpfile fit "$out/fit/summary.json" --slurpfile eq "$out/equivalence.jsonl" \
    --slurpfile rt "$out/runtime.json" --slurpfile gpu "$out/hardware.jsonl" \
    --slurpfile skips "$out/skips.jsonl" --slurpfile scan "$out/schedule/summary.json" \
    --slurpfile fv "$out/fileveil/fileveil.json" --slurpfile state "$out/schedule/folded.json" '
    {schema:"aether.math.acceptance/1",revision:$revision,worktree_clean:($dirty==""),host:$host,
     mode:$mode,toolchain:$toolchain,random_seed:731,bootstrap:{seed_sha256:$seed,
       selfhost_sha256:$self,identical_c_sha256:$c,identical_ir_sha256:$ir},
     native:{classical:$fit[0],equivalence:($eq|group_by(.status)|map({status:.[0].status,cases:length})),
       fault_injection:$rt[0],qisa_feedback:"plugins/reference.json",simulation:"in-process Aether",
       plyra_field:(if $field then "native_headless" else "unverified" end),plyra_preview:$preview},
     providers:$gpu,skipped:$skips,ptx:$ptx,cuda_driver_protocol:$driver,
     schedule:{matrix:$scan[0],decision:$state[0].reason,measurements:"schedule/raw",
       workload_hash:$state[0].program_sha256,output_hash:$state[0].output_sha256},
     independent:{fileveil:($fv[0].this_run.external.status//"external_fixture"),
       outputs:"fileveil/fileveil.json",openssl:$fv[0].this_run.independent.known_answers}}' >"$out/matrix.json"
jq '{revision,mode,worktree_clean,providers,skipped,fit:.native.classical,decisions:.schedule.matrix.all.cases}' "$out/matrix.json"
echo "Evidence in $out"
