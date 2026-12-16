#!/bin/sh
# No Python executable, SDK client, broker or provider on PATH. A trap
# beside the real executable catches unintended calls to the SDK client.
set -eu
bin=$(CDPATH= cd -- "$1" && pwd -P)
out=$2
case "$out" in /*) ;; *) echo "need a fresh absolute output path" >&2; exit 2;; esac
root=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd -P)
mkdir -p "$(dirname "$out")"; mkdir "$out"; cd "$out"
mkdir 'tools Ω'
tools="$out/tools Ω"
cp "$bin/aether-qplugins" "$tools/"
printf '#!/bin/sh\n: > sdk-invoked\nexit 79\n' >"$tools/aether-qplugins-sdk"
chmod +x "$tools/aether-qplugins-sdk"
driver() { PATH="$tools" "$tools/aether-qplugins" "$@"; }
native() { driver run native "$1" --binary "$2"; }
array() { od -v -An -t "$1" "$2" | awk '{for(i=1;i<=NF;i++) print $i}' | jq -cs .; }
driver --help >help
driver query native >query.json
jq -e '.loaded and (.python==false) and .precision=="fp64"' query.json >/dev/null
cp "$root/examples/math/native.json" request.json
native request.json feedback.bin >feedback.json
jq -e '.result.method=="vqpu_blocks" and .bytes==32 and .worker.python==false' feedback.json >/dev/null
jq '.extension="aether.image.v1"|del(.shots,.seed)' request.json >as-image.json
native as-image.json feedback.aqi >image.json
PATH="$bin" "$bin/jxz" qisa sample --json blocks feedback.aqi 4096 731 3 >reference.json
counts=$(array u8 feedback.bin)
jq -e --argjson got "$counts" '.counts==$got and .counts[0]>1800 and .counts[1]>1800
  and .counts[2]==0 and .counts[3]==0 and .retained==0' reference.json >/dev/null
# Check analytic signs and wire order instead of accepting another
# execution of the same simulator as an independent oracle.
cat >phase.json <<'END'
{"extension":"aether.state.v1","program":{"qubits":2,"gates":[
  {"op":"x","q":[1]},{"op":"ry","q":[0],"angle":1.5707963267948966},
  {"op":"rz","q":[0],"angle":3.141592653589793}]}}
END
native phase.json 'phase state.bin' >state.json
array f8 'phase state.bin' | jq -e 'def near($x): (. - $x) as $d | $d<1e-12 and $d> -1e-12;
  length==8 and (.[0:4]==[0,0,0,0]) and (.[4]|near(0)) and (.[6]|near(0)) and
  (.[5]|near(-0.7071067811865476)) and (.[7]|near(0.7071067811865476))' >/dev/null
jq -e '.bytes==64 and .result.dtype=="<c16" and .result.shape==[4]' state.json >/dev/null
if command -v openssl >/dev/null; then
    hash=$(openssl dgst -sha256 'phase state.bin' | awk '{print $NF}')
    jq -e --arg h "$hash" '.sha256==$h' state.json >/dev/null
fi
cat >damping.json <<'END'
{"extension":"aether.density.v1","program":{"qubits":1,"gates":[{"op":"x","q":[0]}]},
 "channels":[{"name":"amplitude_damping","q":0,"probability":0.25}]}
END
native damping.json damped.bin >density.json
array f8 damped.bin | jq -e 'length==8 and .[0]==0.25 and .[1:6]==[0,0,0,0,0]
    and .[6]>0.749999999999 and .[6]<0.750000000001 and .[7]==0' >/dev/null
jq '.channels[0].name="phase_damping"|.channels[0].probability=1|.program.gates[0].op="h"' damping.json >dephase.json
native dephase.json dephased.bin >dephasing.json
array f8 dephased.bin | jq -e 'length==8 and .[0]>0.499999999999 and .[0]<0.500000000001 and
    .[0]==.[6] and .[1:6]==[0,0,0,0,0] and .[7]==0' >/dev/null
cat >bell.json <<'END'
{"extension":"aether.measure.v1","program":{"qubits":2,
 "gates":[{"op":"h","q":[0]},{"op":"cx","q":[0,1]}]},"shots":4096,"seed":731}
END
native bell.json bell.bin >bell-summary.json
driver --env unused run native bell.json --binary repeat.bin >repeat.json
cmp bell.bin repeat.bin
cmp bell-summary.json repeat.json
array u8 bell.bin | jq -e 'length==4 and .[0]>1800 and .[3]>1800 and .[1]==0 and .[2]==0 and add==4096' >/dev/null
# Missing/extra fields, invalid order, non-unitary requests and excessive
# work must leave both the previous result and the request untouched.
cp feedback.bin keep.bin
reject() {
    rc=0
    native "$1" keep.bin >failure.json || rc=$?
    [ "$rc" = 1 ] && jq -e '.error!=0 and .stage' failure.json >/dev/null || { echo "accepted $1"; exit 1; }
    cmp keep.bin feedback.bin
    cat failure.json >>negative.jsonl
}
for expr in '.program.parameters.p1=0' '.program.gates[0].angle="p9"' \
    '.program.gates[1].q=[0,0]' '.program.gates[0].op="bogus"' \
    '.program.gates[0].when=[0,1]' '.program.gates[2].when=[0,1]' \
    '.program.gates[4].bit=0' '.program.gates[0].bit=0' '.program.gates[0].q=[-1]' \
    '.shots=0' '.shots=1048577' '.seed=-1' '.program.qubits=23' '.program.bits=3' \
    '.extra=true' '.program.parameters={"p\u0000":1}' \
    '.extension="aether.state.v1"|del(.shots,.seed)' '.extension="aer.density.v1"'; do
    jq "$expr" request.json >bad.json
    reject bad.json
done
printf '{"extension":"aether.state.v1","extension":"aether.image.v1"}' >bad.json
reject bad.json
jq '.channels[0].probability=1.1' damping.json >bad.json
reject bad.json
jq '.channels[0].name="unknown"' damping.json >bad.json
reject bad.json
jq '.program.qubits=9' damping.json >bad.json
reject bad.json
ln -s request.json also.json
if native request.json also.json >same.json; then exit 1; fi
cmp request.json "$root/examples/math/native.json"
[ ! -f sdk-invoked ]
jq -s --argjson count "$(wc -l <negative.jsonl)" '{native:.,negative_cases:$count}' \
    feedback.json image.json state.json density.json dephasing.json bell-summary.json >summary.json
echo "native feedback=$counts negatives=$(wc -l <negative.jsonl), SDK never invoked"
