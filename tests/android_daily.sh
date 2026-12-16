#!/system/bin/sh
# Run as the consuming Android UID in its own executable storage.
set -eu
kit=$(CDPATH= cd "$(dirname "$0")" && pwd -P)
mode=${1:-full}
case "$mode" in full|emit) ;; *) exit 2;; esac
export PATH="$kit:$PATH" AETHC="$kit/aethc"
umask 077
work=$(mktemp -d "${TMPDIR:?set TMPDIR to a private executable directory}/aether-test.XXXXXXXX")
trap 'cd "$kit"; rm -rf "$work"' EXIT
cd "$work"
aethc --version
jxz --version
aether-qplugins query native | grep -F '"python":false' >/dev/null
aether-qplugins run native "$kit/examples/math/native.json" --binary counts.u64 > native.json
echo 'aa57525f4b0ca0c24d89fd99730657d88aad4195c322b40c6b70aa83bf2cf028  counts.u64' | sha256sum -c -
jxz qisa build "$kit/examples/math/phase.aeth" phase.aqi 0.7 0.2 > phase.qisa
jxz qisa fold-bound phase.aqi folded.aqi > folded.qisa
jxz equiv unitary phase.aqi folded.aqi absolute | grep -F '"status":"numerical"' >/dev/null
jxz qisa schedule run vulkan folded.aqi fp32 state.f32 --checksum sha256 > phase.json
grep -F '"selected":"vulkan"' phase.json >/dev/null
test "$(wc -c < state.f32)" -eq 32
aethc check "$kit/errno.aeth"
aethc "$kit/errno.aeth" --emit-llvm -O0 -o err.ll
grep -F 'declare ptr @__errno()' err.ll >/dev/null
aethc "$kit/errno.aeth" --emit-c -o err.c
src="$kit/examples/vqpu"
jxz qisa build "$src/four_banks.aeth" banks.aqi 1.0471975511965976 > banks.qisa
jxz qisa sample --json blocks banks.aqi 1021 4294967280 255 > cpu
jxz qisa sample --json vulkan-shared banks.aqi 1021 4294967280 255 > gpu
for i in cpu gpu; do
    sed -n 's/.*"counts":\(\[[0-9, ]*\]\).*/\1/p' "$i" > "$i.bin"
    [ -s "$i.bin" ]
    awk -F, 'NF!=256 {exit 1}' "$i.bin"
done
cmp cpu.bin gpu.bin
jxz qisa build "$src/bell_service.aeth" bell.aqi > bell.qisa
jxz qisa sample --json vulkan-branch bell.aqi 4096 731 6 7 1 > bell
grep -F '"counts":[2098,0,0,1998]' bell >/dev/null
grep -F '"forks":128' bell >/dev/null
jxz qisa build "$src/two_spin.aeth" spin.aqi 0.1 0.3 > spin.qisa
jxz qisa observe vulkan spin.aqi "$src/two_spin.json" > energy
grep -F '"retained":0' energy >/dev/null
jxz init portable
jxz check
if [ "$mode" = full ]; then
    for backend in c llvm; do
        aethc build "$kit/errno.aeth" --backend "$backend" -O2 -o errno-test
        ./errno-test
        AETHER_BACKEND=$backend jxz build --release
        AETHER_BACKEND=$backend jxz run
    done
fi
echo "PASS Android $mode uid=$(id -u) Vulkan 31q (4 components) and two-spin gradient"
