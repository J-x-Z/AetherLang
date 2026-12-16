#!/bin/sh
# POSIX, no Python. Use an SDK built from the current checkout.
set -eu
case ${1-}:${2-} in /*:/*) ;; *) echo "usage: sh tests/native_device.sh BIN NEW_OUT" >&2;exit 2;; esac
bin=$1
out=$2
root=$(CDPATH= cd "$(dirname "$0")/.." && pwd)
mkdir "$out"
cp "$root/examples/device/add.aeth" "$out/space input.aeth"
cd "$out"
# Inside the compiler process PATH contains only the native tools under test.
mkdir path
for app in aether-device devicec; do ln -s "$bin/$app" "path/$app"; done
launcher=$(command -v "${JXZ:-$bin/jxz}")
unset AETHER_DEVICE_BUILD AETHER_DEVICEC
compile() { PATH="$out/path" "$launcher" device "space input.aeth" --target metal --cache "cache dir" -o "nested out/add.adk" "$@"; }
compile --emit-source "nested out/add.metal" > first.json
cmp first.json "nested out/add.adk.json"
grep -q '"cache_hit":false' first.json
cp "nested out/add.adk" expected
# Loading a second SDK through PATH must not replace a packaged companion.
mkdir "old tools"
printf '#!/bin/sh\n: > mixed-sdk\nexit 78\n' >"old tools/aether-device"
cp "old tools/aether-device" "old tools/devicec"
chmod +x "old tools/devicec" "old tools/aether-device"
ln -s "$launcher" "old tools/jxz"
PATH="$out/old tools" jxz device "space input.aeth" --target metal -o mixed.adk >mixed.json
test ! -e mixed-sdk
cmp expected mixed.adk
rc=0
AETHER_DEVICEC="$out/old tools/devicec" "$bin/aether-device" "space input.aeth" --target metal -o mixed.adk \
    >override.json 2>override.log || rc=$?
test "$rc" -ne 0
test -f mixed-sdk
cmp expected mixed.adk
rc=0
AETHER_DEVICE_BUILD="$out/old tools/aether-device" "$launcher" device "space input.aeth" --target metal \
    -o mixed.adk >/dev/null || rc=$?
test "$rc" -eq 78
cmp expected mixed.adk
compile > hit.json
grep -q '"cache_hit":true' hit.json
# Cache corruption must not be propagated or presented as a hit.
for file in "cache dir/"*.bin; do printf broken > "$file"; done
compile > recovered.json
grep -q '"cache_hit":false' recovered.json
cmp expected "nested out/add.adk"
for id in -1 18446744073709551616 0x 0x10000000000000000; do
    if compile --device-id "$id" >> invalid.log 2>&1; then exit 1; fi
done
if compile --emit-source "$out/./space input.aeth" >> invalid.log 2>&1; then exit 1; fi
ln -s "../space input.aeth" "nested out/alias"
if compile --emit-source "nested out/alias" >> invalid.log 2>&1; then exit 1; fi
cmp expected "nested out/add.adk"
cmp "$root/examples/device/add.aeth" "space input.aeth"
if "$bin/devicec" metal "space input.aeth" "./space input.aeth" >> invalid.log 2>&1; then exit 1; fi
if "$bin/devicec" metal "space input.aeth" "nested out/alias" >> invalid.log 2>&1; then exit 1; fi
cmp "$root/examples/device/add.aeth" "space input.aeth"
compile --device-id 0xffffffffffffffff > pinned.json
grep -q '"device":18446744073709551615' pinned.json
if cmp -s expected "nested out/add.adk"; then exit 1; fi
if find "cache dir" -type d -name '.adk.*' | grep -q .; then exit 1; fi
echo 'native device packaging, cache, alias and placement checks passed'
