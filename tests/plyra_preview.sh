#!/bin/sh
# Optional read-only consumer test for the public ARM64 preview. Exercise
# the pack's own extension loader and terminal manifest. No mobile checkout
# edits, installation, login, desktop session or Python runtime required.
# sh tests/plyra_preview.sh PUBLIC_TREE GODOT ABS_NEW_OUT [REFERENCE_PREVIEW]
# Set PLYRA_SCENE=1 for 120 headless main-scene frames in the same temp home.
set -eu
umask 077
root=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd -P)
tree=$(CDPATH= cd -- "$1" && pwd -P)
godot=$2
out=$3
case "$godot:$out" in /*:/*) ;; *) exit 2;; esac
case "$(uname -sm)" in
    'Darwin arm64') arch=macos; library=libplyra_veil.dylib;extra=;;
    'Linux aarch64') arch=linux; library=libplyra_veil.so;extra=-lutil;;
    *) echo 'requires ARM64 macOS or glibc Linux' >&2;exit 77;;
esac
app=$tree/prototypes/mobile-shell
tools=$tree/tools/mobile
terminal=$tools/terminal
vterm=$terminal/vendor/libvterm
test -f "$tools/create_pack.gd"
export AETHC=$(command -v "${AETHC:-aethc}") CC=$(command -v "${CC:-cc}")
mkdir "$out"
mkdir "$out/path" "$out/home" "$out/build" "$out/preview" "$out/preview/native"
out=$(cd "$out" && pwd -P)
# PATH contains only utilities used by this build. Absolute paths to Godot
# and the compiler are resolved above. This is not OS-level confinement.
for cmd in sh uname dirname mkdir cp cmp ln chmod cat grep find jq shasum awk sed wc tr perl ld as xcrun; do
    if exe=$(command -v "$cmd");then ln -s "$exe" "$out/path/$cmd";fi
done
export PATH="$out/path" LC_ALL=C HOME="$out/home" CFFIXED_USER_HOME="$out/home"
export XDG_CONFIG_HOME="$HOME/config" XDG_CACHE_HOME="$HOME/cache" XDG_DATA_HOME="$HOME/data"
if command -v python3 || command -v python;then exit 1;fi
sh "$root/tests/plyra_field.sh" "$app/native/field" "$godot" "$out/field"
cp "$out/field/$library" "$out/field/plyra_veil.gdextension" "$app/native/field/AetherLang-LICENSE" "$out/preview/native/"
cd "$out/build"
sha() { shasum -a 256 "$1" | awk '{print $1}'; }
exe=plyra-terminal-$arch-arm64
# Match the reference linker's absolute output spelling. On Darwin a
# relative path changes LC_UUID, the code signature and thus the PCK.
"$CC" -std=c99 -O2 -I "$vterm/include" -I "$vterm/src" "$terminal/plyra_terminal.c" "$vterm"/src/*.c $extra -o "$PWD/$exe"
# Preserve the public helper's JSON schema, key order and separators.
printf '{"schema": "plyra.mobile.terminal-helper", "version": 1, "protocol": 1, "runtime_files": {"%s_arm64": {"path": "bin/%s", "bytes": %s, "sha256": "%s"}}}' \
    "$arch" "$exe" "$(wc -c <"$exe"|tr -d ' ')" "$(sha "$exe")" >terminal.json
awk '{print} /^\[application\]$/ {
    print "plyra/resource_pack=true"
    print "config/use_custom_user_dir=true"
    print "config/custom_user_dir_name=\"PlyraMobilePreview\""
}' "$app/project.godot" >project.godot
# Select only the public resources. Linux service scripts are copied as
# data to match the original PCK, and are not invoked by the wallpaper.
(cd "$app" && find scripts shaders assets -type f -print0) >files
jq -Rs --arg root "$tree" --arg app "$app" --arg work "$PWD" --arg term "$exe" '
    split("\u0000") |
    map(select(test("^(scripts/.*\\.gd|shaders/.*\\.(gdshader|gdshaderinc)|assets/(lock/.*\\.pcm|terminal-fonts/.*\\.(ttf|txt)|backgrounds/.*\\.jpg|assistantproof/.*\\.(jpg|json)|screen-power/.*\\.py))$"))) |
    map([.,$app+"/"+.]) + [["LICENSE",$root+"/LICENSE"],["main.tscn",$app+"/main.tscn"],
        ["assets/terminal/LICENSE.libvterm",$root+"/tools/mobile/terminal/vendor/libvterm/LICENSE"],
        ["assets/terminal/bin/"+$term,$work+"/"+$term],["assets/terminal/manifest.json",$work+"/terminal.json"],
        ["project.godot",$work+"/project.godot"]] |
    sort_by(.[0]) | map({pack_path:("res://"+.[0]),source_path:.[1]})' files >index.json
pack=$out/preview/plyra-mobile.pck
"$godot" --headless --log-file "$out/pack.log" --path "$PWD" --script "$tools/create_pack.gd" -- "$PWD/index.json" "$pack"
digest=$(sha "$out/preview/native/$library")
cat >"$out/preview/start-mobile" <<'EOF'
#!/bin/sh
set -eu
cd -P -- "$(dirname -- "$0")"
p="$PWD/plyra-mobile.pck"
EOF
printf 'exec "${GODOT:-godot}" --main-pack "$p" -- --plyra-handheld --plyra-pack "$p" --plyra-veil=%s\n' "$digest" >>"$out/preview/start-mobile"
chmod +x "$out/preview/start-mobile"
# The probe is kept outside the archive. No special --verify bypass.
cat >probe.gd <<'EOF'
extends SceneTree

func _initialize() -> void:
    var field = load("res://scripts/veil_field.gd")
    if field == null or not field.available():
        quit(1)
        return
    var instance = field.new()
    var observations := 0
    for q in range(4,15):
        if not instance.configure(q):
            quit(2)
            return
        for band in range(ceili(q/4.0)):
            var left = instance.at(0.0, band)
            var mid = instance.at(0.0625, band)
            var right = instance.at(0.125, band)
            if not mid.is_finite() or not mid.is_equal_approx(left.lerp(right,0.5)):
                quit(3)
                return
            observations += 3
    if instance.configure(3) or instance.configure(15):
        quit(4)
        return
    print("PACK_FIELD_OK observations=",observations)
    quit(0)
EOF
"$godot" --headless --log-file "$out/load.log" --main-pack "$pack" --script "$PWD/probe.gd" \
    -- --plyra-handheld --plyra-pack "$pack" "--plyra-veil=$digest" >"$out/run.log" 2>&1 || { cat "$out/run.log" >&2;exit 1; }
grep '^PACK_FIELD_OK' "$out/run.log"
frames=null
if [ "${PLYRA_SCENE:-0}" = 1 ]; then
    # Start through the exact launcher whose bytes are checked below.
    cat >"$out/headless" <<'EOF'
#!/bin/sh
exec "$PREVIEW_ENGINE" --headless --fixed-fps 60 --quit-after 120 --log-file "$HOME/scene.log" "$@"
EOF
    chmod +x "$out/headless"
    PREVIEW_ENGINE="$godot" GODOT="$out/headless" "$out/preview/start-mobile" >"$out/scene.log" 2>&1 || {
        cat "$out/scene.log" >&2; exit 1;
    }
    if grep -F 'ERROR:' "$out/scene.log" >&2; then exit 1;fi
    grep '^MOBILE_SHELL_READY' "$out/scene.log"
    frames=120
fi
matched=null
if [ "$#" = 4 ];then
    for item in plyra-mobile.pck start-mobile native/plyra_veil.gdextension "native/$library" native/AetherLang-LICENSE;do
        cmp "$out/preview/$item" "$4/$item"
    done
    matched=true
fi
jq -n --arg pck "$(sha "$pack")" --arg library "$digest" --argjson matched "$matched" \
    --argjson frames "$frames" --argjson samples "$(sed -n 's/^PACK_FIELD_OK observations=//p' "$out/run.log")" '
    {pack_sha256:$pck,library_sha256:$library,matched_public_build:$matched,
     python_on_path:false,headless:true,observations:$samples,scene_quit_after_frames:$frames}' >"$out/preview.json"
cat "$out/preview.json"
