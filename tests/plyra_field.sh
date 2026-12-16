#!/bin/sh
# Optional consumer check. The external project and the installed SDK are read-only.
# sh tests/plyra_field.sh path/to/native/field /path/to/Godot /absolute/new-directory
set -eu
[ "$#" -eq 3 ] || exit 64
field=$(cd "$1" && pwd)
godot=$2
out=$3
case "$godot:$out" in /*:/*) ;; *) echo "Use absolute paths to Godot and output" >&2; exit 64;; esac
compiler=$(command -v "${AETHC:-aethc}")
sdk=${AETHER_SYSROOT:-$(dirname "$compiler")}
cc=$(command -v "${CC:-cc}")
case "$(uname -sm)" in
    'Darwin arm64') target=aarch64-apple-macosx11.0.0; lib=libplyra_veil.dylib; set -- -dynamiclib -install_name "@rpath/$lib";;
    'Linux aarch64') target=aarch64-unknown-linux-gnu; lib=libplyra_veil.so; set -- -shared -fPIC;;
    *) echo "Requires native ARM64 macOS or Linux" >&2; exit 77;;
esac
mkdir "$out"
cd "$out"
mkdir empty home
export HOME="$out/home" CFFIXED_USER_HOME="$out/home"
export XDG_CONFIG_HOME="$HOME/config" XDG_CACHE_HOME="$HOME/cache" XDG_DATA_HOME="$HOME/data"
# Resolve the tools once. The engine, compiler and application run with no interpreters on PATH.
run() { PATH="$out/empty" "$@"; }
version=$(run "$godot" --version)
case "$version" in 4.8.*) echo "$version";; *) echo "Requires Godot 4.8" >&2; exit 77;; esac
for name in veil test_veil; do
    run "$compiler" "$field/$name.aeth" --sysroot "$sdk" --backend llvm -O2 --emit-obj --target "$target" -o "$name.o"
done
"$cc" test_veil.o -lm -o test_veil
run ./test_veil > field.log
cat field.log
run "$godot" --headless --log-file "$out/interface.log" --dump-gdextension-interface
"$cc" "$@" -std=c11 -O2 -I "$out" "$field/godot_bridge.c" veil.o -lm -o "$lib"
cp "$field/plyra_veil.gdextension.in" plyra_veil.gdextension
cat > project.godot <<'EOF'
config_version=5
[application]
config/name="Aether native field check"
[rendering]
renderer/rendering_method="gl_compatibility"
EOF
cat > smoke.gd <<'EOF'
extends SceneTree
func _initialize():
    if GDExtensionManager.load_extension("res://plyra_veil.gdextension") != GDExtensionManager.LOAD_STATUS_OK:
        quit(1)
        return
    if not ClassDB.class_exists("PlyraVeilField"):
        quit(2)
        return
    var calls := 0
    for n in range(4, 15):
        for band in range(0, (n + 3) >> 2):
            for t in [0.0, 0.55, 20.0]:
                var v = ClassDB.class_call_static("PlyraVeilField", "sample_band", t, n, band)
                if not v is Color:
                    quit(3)
                    return
                for i in range(4):
                    if not is_finite(v[i]) or abs(v[i]) > 1.000001:
                        quit(4)
                        return
                calls += 1
    if ClassDB.class_call_static("PlyraVeilField", "sample_band", 0.0, 3, 0) != null:
        quit(5)
        return
    print("field_native_ok calls=", calls)
    quit(0)
EOF
run "$godot" --headless --log-file "$out/load.log" --path "$out" --script res://smoke.gd > smoke.log 2>&1 || { cat smoke.log; exit 1; }
grep '^field_native_ok calls=' smoke.log
