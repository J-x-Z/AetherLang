#!/bin/sh
# Compile the same workgroups as the other targets. No SDK needed for PTX.
# With CUDA_INCLUDE set, also exercise failure handling against mock symbols.
set -eu
bin=$(CDPATH= cd -- "$1" && pwd -P)
out=$2
case "$out" in /*) ;; *) exit 2;; esac
root=$(CDPATH= cd -- "$(dirname "$0")/../.." && pwd -P)
mkdir "$out"
cd "$out"
export LC_ALL=C
: >images.jsonl
for input in "$root"/runtime/device/*.aeth; do
    name=$(basename "$input" .aeth)
    pack() {
        PATH="$bin" AETHER_CUDA_CLANG="$clang" "$bin/aether-device" "$input" --devicec "$bin/devicec" \
            --target cuda --cache cache --emit-source "$name.cu" -o "$name-cuda.adk"
    }
    clang=$(command -v "${AETHER_CUDA_CLANG:-clang}")
    pack >"$name.json"
    jq -e '.target==4 and .lanes==64 and .cache_hit==false and (.cuda_header|length)==64' "$name.json" >/dev/null
    cat "$name.json" >>images.jsonl
    pack >"$name.hit.json"
    jq -e '.cache_hit==true' "$name.hit.json" >/dev/null
    length=$(wc -c <"$name-cuda.adk")
    dd if="$name-cuda.adk" bs=1 skip=48 count=$((length-80)) 2>/dev/null >"$name.ptx"
    grep -q '^\.visible \.entry aether_main(' "$name.ptx"
    grep -q '^\.target sm_75' "$name.ptx"
    if grep -E '\.extern[[:space:]]+\.func' "$name.ptx"; then exit 1; fi
    if command -v ptxas >/dev/null; then ptxas -arch=sm_86 "$name.ptx" -o "$name.cubin"; fi
done
grep -q 'bar\.sync' statevector.ptx
grep -Eq '(atom|red)\..*add\.u32' sample.ptx
grep -q 'bar\.sync' scheduler.ptx
if [ -n "${CUDA_INCLUDE:-}" ]; then
    "${CC:-cc}" -std=c11 -Wall -Wextra -Werror -O2 -I "$CUDA_INCLUDE" \
        "$root/tests/cuda/driver.c" "$root/runtime/cuda/provider.c" -o driver-test
    ./driver-test >driver.json
fi
jq -s --argjson assembled "$(if [ -f statevector.cubin ]; then echo true;else echo false;fi)" \
    '{status:"compile_only",kernels:length,assembled_sm86:$assembled,hardware:false}' images.jsonl >summary.json
cat summary.json
