#!/bin/sh
# sh tests/fileveil/run.sh /absolute/new-output
# Add FV_TREE=/path/to/fileveil for the pinned external 2026-12-15 Mac study.
# FV_METAL=1 opts into hardware timing. FV_OTHER_BINS is a colon-separated
# list of trusted previous Aether SDK bin directories for negative controls.
set -eu
umask 077
case "${1:-}" in /*) ;; *) echo "usage: sh tests/fileveil/run.sh ABS_OUTPUT" >&2; exit 2 ;; esac
HERE=$(CDPATH= cd "$(dirname "$0")" && pwd -P)
ROOT=$(CDPATH= cd "$HERE/../.." && pwd -P)
mkdir -p "$1"
OUT=$(cd "$1" && pwd -P)
test -z "$(ls -A "$OUT")" || { echo "Use an empty output directory" >&2; exit 2; }
cd "$OUT"
mkdir work tmp home
if [ -z "${AETHER_BIN:-}" ]; then
    AETHER_BIN=$(dirname "$(command -v aethc)")
fi
# Do not silently substitute a neighbouring installation for the selected
# compiler or mix a missing JXZ with another version further down PATH.
if [ ! -x "$AETHER_BIN/aethc" ] || [ ! -x "$AETHER_BIN/jxz" ]; then
    echo 'Set AETHER_BIN to one SDK directory containing aethc and jxz' >&2
    exit 2
fi
AETHER_BIN=$(cd "$AETHER_BIN" && pwd -P)
export ROOT OUT AETHER_BIN PATH="$AETHER_BIN:$PATH" TMPDIR="$OUT/tmp" CLANG_MODULE_CACHE_PATH="$OUT/tmp/modules"
export OPENSSL_ROOT="${OPENSSL_ROOT:-/opt/homebrew/opt/openssl@4}"
export LIBCRYPTO="${LIBCRYPTO:-$OPENSSL_ROOT/lib/libcrypto.dylib}"
export FV_TREE="${FV_TREE:-}" FV_METAL="${FV_METAL:-0}" REF="$OUT/reference"
export FV_WORKFLOW="${FV_WORKFLOW:-}"
if [ -n "$FV_TREE" ]; then
    export FV_STUDY="${FV_STUDY:-$FV_TREE/work/aether-ip-20261215}"
    export FILEVEIL="${FILEVEIL:-$FV_TREE/dist/v07-final-8b80d21/macos/FileVeil.app/Contents/MacOS/fileveil}"
    export LLVM="${LLVM:-/opt/homebrew/opt/llvm@21}"
    export PYTHON="${PYTHON:-/Library/Frameworks/Python.framework/Versions/3.13/bin/python3}"
    PYTHONUSERBASE=$("$PYTHON" -B -m site --user-base)
    export PYTHONUSERBASE
elif [ "$FV_METAL" != 0 ]; then
    echo "FV_METAL requires FV_TREE pointing to the archived external experiment" >&2
    exit 2
fi
export HOME="$OUT/home" XDG_CACHE_HOME="$OUT/tmp" XDG_CONFIG_HOME="$OUT/home"
. "$ROOT/tests/sha256.sh"
for test in capacity risk wall; do aethc build "$HERE/$test.aeth" -O2 -o "work/$test"; done
work/risk > theory.json
if [ -f "$LIBCRYPTO" ]; then
    aethc build "$HERE/openssl_kat.aeth" -O2 --link-object "$LIBCRYPTO" -o work/kat
    work/kat > work/known.json
    rc=0; work/kat missing-digest-provider-key || rc=$?
    test "$rc" = 71
    jq '. + {unknown_algorithm_exit:71}' work/known.json > openssl.json
else
    jq -n --arg lib "$LIBCRYPTO" '{status:"unverified",missing:$lib}' > openssl.json
fi

# Independently consumable LLVM fixture and expected output, even without FileVeil.
fit=$ROOT/examples/math/fit.aeth
phase=$ROOT/examples/math/phase.aeth
aethc "$fit" -O2 --emit-llvm -o fit.ll
aethc build "$fit" --backend llvm -O2 -o work/fit
work/fit > fit.expected.json
jq -e '.steps==48 and .slope==2 and ((.intercept+0.5)|fabs)<1e-12 and .loss>=0 and .loss<1e-24' fit.expected.json >/dev/null
jxz qisa build "$phase" phase.aqi 0.7 0.2 > work/phase.log
jxz qisa observe cpu phase.aqi "$ROOT/examples/math/phase.json" > phase.expected.json
jq -e --slurpfile job "$ROOT/examples/math/phase.json" '
  .backend=="cpu" and .retained==0 and .runs==3 and (.results|length)==3 and
  (.results as $r | all(range(3); . as $i |
   $job[0].bindings[$i] as [$x,$y] | ($y+0.125) as $z |
   [($r[$i].energy-($x|sin)*($z|cos)),($r[$i].gradient[0]-($x|cos)*($z|cos)),
    ($r[$i].gradient[1]+($x|sin)*($z|sin))] | all(.[];fabs<1e-11)))' phase.expected.json >/dev/null
compiler_sha=$(aether_file_sha256 "$AETHER_BIN/aethc")
fit_sha=$(aether_file_sha256 "$fit")
phase_sha=$(aether_file_sha256 "$phase")
ir_sha=$(aether_file_sha256 fit.ll)
qisa_sha=$(aether_file_sha256 phase.aqi)
jq -n --arg commit "$(git -C "$ROOT" rev-parse HEAD 2>/dev/null || echo unknown)" \
    --arg compiler "$(aethc --version)" --arg compiler_sha "$compiler_sha" \
    --arg os "$(uname -srm)" --arg fit "$fit_sha" --arg phase "$phase_sha" \
    --arg ll "$ir_sha" --arg qisa "$qisa_sha" --slurpfile answer fit.expected.json '
  {checkout:$commit,compiler:$compiler,compiler_sha256:$compiler_sha,host:$os,
   fit:{source_sha256:$fit,command:"aethc examples/math/fit.aeth -O2 --emit-llvm -o fit.ll",
        ir:"fit.ll",ir_sha256:$ll,exit:0,expected:$answer[0]},
   phase:{source_sha256:$phase,command:"jxz qisa build examples/math/phase.aeth phase.aqi 0.7 0.2",
          image_sha256:$qisa,job:"examples/math/phase.json",expected:"phase.expected.json",atol:1e-11}}' > build.json
if [ -n "$FV_TREE" ]; then
    sh "$HERE/reference.sh"
    sh "$HERE/cost.sh"
    sh "$HERE/controls.sh"
    sh "$HERE/llvm.sh"
fi
sh "$HERE/report.sh"
printf '%s\n' "$OUT/fileveil.json"
