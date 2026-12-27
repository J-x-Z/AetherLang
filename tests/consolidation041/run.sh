#!/bin/sh
# Local checkout tests. Each run roots its outputs in a new, private directory.
set -eu
umask 077
help() {
    cat >&2 <<'EOF'
Usage: run.sh quick|cpu|ordered|edges|hardware|mixed|security|service|web KIT OUT [FROZEN]
  KIT and FROZEN contain aethc-native and stdlib. OUT is a scratch volume.
  quick, cpu, service  require FROZEN. cpu uses the frozen 0.4 manifest.
  ordered              bitwise oracle and verifier agreement, both drivers at O0/O2/O3.
  edges                signed division traps and AC1 u32 boundaries, POSIX Composite SDK.
  hardware             M4 Metal, Vulkan, AC1 and native FP32 device matrix.
  mixed                one hour on DEVICE (default metal). No other timed runs.
  security, service    use OPENSSL and LIBCRYPTO (matching executable and library).
  service              one hour, Python with psutil. Run separately.
  web                  requires Node and the Web build tools.
Set PYTHON to a Python 3 executable and CC to an absolute Clang driver if needed.
EOF
    exit 64
}

[ "$#" -ge 3 ] && [ "$#" -le 4 ] || help
suite=$1
case "$suite" in
    quick|cpu|service) [ "$#" = 4 ] || help ;;
    ordered|edges|hardware|mixed|security|web) [ "$#" = 3 ] || help ;;
    *) help ;;
esac
here=$(CDPATH= cd -P -- "$(dirname "$0")" && pwd)
kit=$(CDPATH= cd -P -- "$2" && pwd)
if [ "$#" = 4 ]; then frozen=$(CDPATH= cd -P -- "$4" && pwd); fi
tool="$kit/aethc-native"
[ -x "$tool" ] && [ -d "$kit/stdlib" ] || help
mkdir -p "$3"
base=$(CDPATH= cd -P -- "$3" && pwd)
out=$(mktemp -d "$base/qa041-$suite.XXXXXXXX")
echo "$out"
unset AETHC AETHER_PATH AETHER_SYSROOT AETHER_BACKEND PYTHONOPTIMIZE
export PYTHONDONTWRITEBYTECODE=1 TMPDIR="$out" CC="${CC:-$kit/aether-cc}" PATH="$kit:$PATH"
cd "$here/../.."
py() { "${PYTHON:-python3}" -B "$@"; }
case "$suite" in
    quick|cpu)
        set -- --frozen "$frozen" --candidate "$kit" --work-dir "$out" --backends llvm c
        if [ "$suite" = quick ]; then
            py "$here/cpu.py" "$@" --suite smoke --pairs 5 --alternate-kits
        else
            py "$here/cpu.py" "$@" --suite short --pairs 18 --arms C D E F > "$out/short.log" ||
                { cat "$out/short.log"; exit 1; }
            cat "$out/short.log"
            reuse=$(head -1 "$out/short.log")
            py "$here/cpu.py" "$@" --reuse "$reuse" --suite dense --pairs 6
            py "$here/cpu.py" --frozen "$frozen" --work-dir "$out" --reuse "$reuse" --suite stages --pairs 8
        fi
        py "$here/evidence.py" -o "$out/contrasts.csv" "$out"/cpu-*
        ;;
    ordered)
        for cc in "$kit/aethc" "$tool"; do
            for be in c llvm; do
                for opt in 0 2 3; do
                    bin="$out/$(basename "$cc")-$be-$opt"
                    "$cc" build "$here/ordered.aeth" --sysroot "$kit" --backend "$be" "-O$opt" -o "$bin"
                    "$bin" > "$bin.log"
                    grep -x 'pairs 5439' "$bin.log"
                    "$cc" build "$here/flow.aeth" --sysroot "$kit" --backend "$be" "-O$opt" -o "$bin-flow"
                    "$bin-flow" > "$bin-flow.log"
                    grep -x 'flow ok' "$bin-flow.log"
                done
            done
        done
        ;;
    edges)
        for flavor in signed unsigned; do
            py "$here/${flavor}_edges.py" --kit "$kit" --work-dir "$out"
        done
        ;;
    hardware)
        py "$here/sweep.py" --kit "$kit" --work-dir "$out" --devices cpu metal vulkan --bench --pairs 8
        py "$here/direct.py" --sdk "$kit" --work-dir "$out" --compiler "$tool" --sysroot "$kit" --devices
        for dev in metal vulkan; do
            py tests/quantum_scale.py --compiler "$tool" --qisac "$kit/qisac" --bin-dir "$kit" \
                --work-dir "$out/scale-$dev" --backends llvm --device "$dev" --cap-mib 512
        done
        py tests/hetero04.py --compiler "$tool" --bin-dir "$kit" --work-dir "$out/hetero" \
            --widths 6 12 16 20 22 --samples 6 --metal
        ;;
    mixed)
        py tests/quantum_soak.py --compiler "$tool" --bin-dir "$kit" --work-dir "$out/mixed" \
            --cycles 8 --seconds 3600 --backends llvm --device "${DEVICE:-metal}" --mixed
        ;;
    security|service)
        set -- --openssl "${OPENSSL:?set an absolute path}" --libcrypto "${LIBCRYPTO:?set an absolute path}"
        if [ "$suite" = service ]; then
            py "$here/service_contrast.py" --frozen "$frozen" --candidate "$kit" \
                --work-dir "$out" --seconds 3600 --pairs 6 "$@"
        else
            tests="$kit/tests/consolidation041"
            py "$tests/library_contracts.py" --kit "$kit" --work-dir "$out"
            py "$tests/secret_scope.py" --kit "$kit" --work-dir "$out" --libcrypto "$LIBCRYPTO"
            py "$here/lifetime.py" --kit "$kit" --work-dir "$out" "$@"
            py "$tests/provider.py" --compiler "$tool" --work-dir "$out/provider" "$@"
            py "$tests/pqkat.py" --compiler "$tool" --work-dir "$out/kat" --libcrypto "$LIBCRYPTO"
            py "$tests/stream.py" --compiler "$tool" --sysroot "$kit" --work-dir "$out" \
                --backend llvm --opt 3 --large "$@"
        fi
        ;;
    web)
        WEB_COMPILER="$tool" sh scripts/build_web.sh bundle "$out/web"
        sh scripts/build_web.sh verify "$out/web"
        node tests/web/adapter.mjs
        node tests/web/quantum.mjs "$out/web/public/lab" "$out/web/native/lab" "$out/quantum.json"
        for f in state loss; do node "$here/web_state/$f.mjs" "$out/web/public/lab" "$out/$f.json"; done
        ;;
esac
echo "Passed $suite in $out"
