#!/bin/sh
# Build one optional provider in an unpackaged development SDK.
# sh scripts/build_device_provider.sh metal|vulkan|cuda BIN NEW_WORK
set -eu
root=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd -P)
target=$1
bin=$(CDPATH= cd -- "$2" && pwd -P)
mkdir "$3"
work=$(CDPATH= cd -- "$3" && pwd -P)
cc=${CC:-cc}
dest=$bin/runtime/device
test -x "$bin/devicec" && test -x "$bin/aether-device"
if [ -f "$bin/manifest.json" ]; then echo 'use an unpackaged build directory' >&2;exit 2;fi
cd "$root"
case "$target" in
    metal)
        lib=metal.dylib
        "$cc" -O2 -fobjc-arc -dynamiclib runtime/metal/provider.m runtime/metal/bridge.m \
            -framework Foundation -framework Metal -Wl,-install_name,@rpath/metal.dylib -o "$work/$lib"
        ;;
    vulkan)
        lib=vulkan.so
        "${GLSLC:-glslc}" --target-env=vulkan1.0 -O -mfmt=c runtime/vulkan/gemm.comp -o "$work/gemm_spv.h"
        if [ "$(uname -s)" = Darwin ]; then
            set -- -dynamiclib -Wl,-install_name,@rpath/vulkan.so -I "${VULKAN_INCLUDE:-/opt/homebrew/include}"
            vk=${VULKAN_LIBRARY:-/opt/homebrew/lib/libMoltenVK.dylib}
        else
            set -- -shared -I "${VULKAN_INCLUDE:-/usr/include}"
            vk=${VULKAN_LIBRARY:--lvulkan}
        fi
        "$cc" -std=c11 -O2 -Wall -Wextra -Werror -fPIC -I "$work" "$@" runtime/vulkan/provider.c "$vk" -o "$work/$lib"
        ;;
    cuda)
        test "$(uname -s)" = Linux || { echo 'CUDA provider requires Linux' >&2;exit 2; }
        lib=cuda.so
        "$cc" -std=c11 -O2 -fPIC -Wall -Wextra -Werror -shared -Wl,-z,defs \
            -I "${CUDA_INCLUDE:-/usr/local/cuda/include}" runtime/cuda/provider.c "${CUDA_LIBRARY:--l:libcuda.so.1}" -o "$work/$lib"
        ;;
    *) echo 'expected metal, vulkan or cuda' >&2;exit 2;;
esac
for src in runtime/device/*.aeth; do
    name=$(basename "$src" .aeth)
    "$bin/aether-device" "$src" --devicec "$bin/devicec" --target "$target" --cache "$work/cache" \
        -o "$work/$name-$target.adk" >>"$work/kernels.jsonl"
done
mkdir -p "$dest"
cp "$work/$lib" "$work/"*.adk "$dest/"
echo "built $lib and $(wc -l <"$work/kernels.jsonl" | tr -d ' ') workgroups"
