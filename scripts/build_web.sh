#!/bin/sh
# Optional Web toolchain. Native builds never fetch Node, a browser or lld.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
usage() {
    echo "Usage: sh scripts/build_web.sh compiler PATH | bundle NEW_DIR | verify DIR | preview DIR [PORT]"
}
[ "$#" -ge 1 ] || { usage >&2; exit 2; }
action=$1
shift
case "$action" in
    compiler)
        [ "$#" -eq 1 ] || { usage >&2; exit 2; }
        case "$1" in /*) out=$1;; *) out="$PWD/$1";; esac
        if [ -e "$out" ] || [ -L "$out" ]; then
            echo "Refusing to overwrite $out" >&2
            exit 2
        fi
        cd "$root"
        : "${CARGO_TARGET_DIR:=$root/target}"
        export CARGO_TARGET_DIR
        if [ -z "${AETHC_SEED:-}" ]; then
            # Use the same pinned Rust tools and Darwin linker setup as
            # native builds. The Web seed never needs llvm-sys.
            sh "$root/scripts/build.sh" c
            AETHC_SEED="$CARGO_TARGET_DIR/release/aethc"
        fi
        exec python3 -B "$root/scripts/build_selfhost.py" --seed "$AETHC_SEED" \
            --backend "${AETHER_BOOT_BACKEND:-c}" --work-dir "$CARGO_TARGET_DIR/web-bootstrap" --output "$out"
        ;;
    bundle|verify)
        [ "$#" -eq 1 ] || { usage >&2; exit 2; }
        exec python3 -B "$root/scripts/web_dist.py" "$action" "$1"
        ;;
    preview)
        [ "$#" -ge 1 ] && [ "$#" -le 2 ] || { usage >&2; exit 2; }
        python3 -B "$root/scripts/web_dist.py" verify "$1"
        exec python3 -B -m http.server "${2:-8000}" --bind 127.0.0.1 --directory "$1/public"
        ;;
    --help|-h) usage;;
    *) usage >&2; exit 2;;
esac
