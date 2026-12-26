# POSIX selector shared by the source build, the packaged launcher and the
# standalone Clang driver. Never source project files or execute a path from a pin.
aether_llvm_error() { printf 'Aether LLVM: %s\n' "$*" >&2; return 1; }

aether_llvm_request() {
    aether_request=${AETHER_LLVM_VERSION:-}
    if [ -z "$aether_request" ] && { [ -e .aether-llvm ] || [ -L .aether-llvm ]; }; then
        if [ ! -f .aether-llvm ] || [ ! -r .aether-llvm ] ||
           [ "$(wc -c <.aether-llvm)" -gt 32 ] ||
           ! aether_request=$(od -An -tu1 -v .aether-llvm | LC_ALL=C awk '
                { for (i=1;i<=NF;i++) {
                    if ($i==10 && !done) { done=1; cr=0; continue }
                    if (done || cr) exit 1
                    if ($i==13) cr=1
                    else if ($i==46 || ($i>=48 && $i<=57)) printf "%c",$i
                    else exit 1
                } }
                END { if (cr) exit 1 }') || [ -z "$aether_request" ]; then
            aether_llvm_error 'invalid .aether-llvm (one major or exact version required)'; return 1
        fi
    fi
    case "$aether_request" in
        ''|21|22|23) ;;
        2[123].1.[0-9]*)
            case "${aether_request#*.1.}" in *[!0-9]*|0?*) aether_llvm_error 'invalid LLVM patch'; return 1;; esac ;;
        *) aether_llvm_error "unsupported pin '$aether_request' (use 21, 22, 23 or X.1.Y)"; return 1 ;;
    esac
    case "${AETHER_LLVM_CPU:-}" in
        ''|[A-Za-z0-9]*) ;;
        *) aether_llvm_error 'invalid CPU name'; return 1 ;;
    esac
    case "${AETHER_LLVM_CPU:-}" in
        *[!A-Za-z0-9_.-]*) aether_llvm_error 'invalid CPU name'; return 1 ;;
    esac
    if [ -n "${AETHER_LLVM_CPU:-}" ] && [ "${#AETHER_LLVM_CPU}" -gt 63 ]; then
        aether_llvm_error 'CPU name exceeds 63 characters'; return 1
    fi
}

# Probe the driver itself. A colocated llvm-config can describe a different
# library when a distributor or a user has moved just the compiler binary.
aether_try_llvm() {
    [ -n "$1" ] && [ -x "$1/bin/clang" ] || return 1
    aether_candidate=$(CDPATH= cd -P -- "$1" && pwd -P) || return 1
    aether_actual=$("$aether_candidate/bin/clang" -dumpversion 2>/dev/null) || return 1
    case "$aether_actual" in "$aether_major".1.[0-9]*) ;; *) return 1 ;; esac
    case "${aether_actual#*.1.}" in *[!0-9]*) return 1 ;; esac
    case "$aether_request" in ''|"$aether_major"|"$aether_actual") ;; *) return 1 ;; esac
    if [ "$aether_mode" = sdk ]; then
        [ -x "$aether_candidate/bin/llvm-config" ] &&
        [ "$("$aether_candidate/bin/llvm-config" --version 2>/dev/null)" = "$aether_actual" ] || return 1
    fi
    AETHER_LLVM_PREFIX=$aether_candidate
    AETHER_LLVM_VERSION=$aether_actual
    export AETHER_LLVM_PREFIX AETHER_LLVM_VERSION
    return 0
}

aether_find_llvm() {
    aether_mode=$1
    aether_llvm_request || return 1
    case "$aether_request" in
        '') aether_majors='23 22 21' ;;
        *) aether_majors=${aether_request%%.*} ;;
    esac
    for aether_major in $aether_majors; do
        if [ -n "${AETHER_LLVM_PREFIX:-}" ]; then
            aether_try_llvm "$AETHER_LLVM_PREFIX" && return 0
            continue
        fi
        case "$aether_major" in
            21) aether_specific=${LLVM_SYS_211_PREFIX:-} ;;
            22) aether_specific=${LLVM_SYS_221_PREFIX:-} ;;
            23) aether_specific=${LLVM_SYS_231_PREFIX:-} ;;
        esac
        if [ -n "$aether_specific" ]; then
            aether_try_llvm "$aether_specific" && return 0
            continue
        fi
        if [ -n "${aether_kit:-}" ]; then aether_try_llvm "$aether_kit/llvm" && return 0; fi
        for aether_program in "llvm-config-$aether_major" "clang-$aether_major" llvm-config clang; do
            aether_path=$(command -v "$aether_program" 2>/dev/null) || continue
            case "$aether_path" in
                */bin/*) aether_try_llvm "${aether_path%/bin/*}" && return 0 ;;
            esac
        done
        for aether_candidate in "/usr/lib/llvm-$aether_major" \
            "/opt/homebrew/opt/llvm@$aether_major" /opt/homebrew/opt/llvm \
            "/usr/local/opt/llvm@$aether_major" /usr/local/opt/llvm; do
            aether_try_llvm "$aether_candidate" && return 0
        done
    done
    aether_need=clang
    if [ "$aether_mode" = sdk ]; then aether_need='matching clang and llvm-config'; fi
    aether_llvm_error "need $aether_need ${aether_request:-23/22/21}${AETHER_LLVM_PREFIX:+ at $AETHER_LLVM_PREFIX}. Set AETHER_LLVM_PREFIX to the installation root."
}

aether_macos_sdk() {
    if [ -z "${SDKROOT:-}" ]; then SDKROOT=$(/usr/bin/xcrun --sdk macosx --show-sdk-path) || return 1; fi
    if [ ! -d "$SDKROOT/usr/include" ]; then
        aether_llvm_error "macOS SDK missing at $SDKROOT. Check SDKROOT and xcrun --sdk macosx --show-sdk-path."; return 1
    fi
    export SDKROOT
}

# LLVM 23 retired the size pipelines (llvm-project #191363). Carry their
# semantics as attributes on functions, also when the input was handwritten.
# Keep custom new-PM pipelines verbatim unless they ask for a retired preset.
aether_llvm_passes() {
    aether_opt_pipeline=${2:-"default<$1>"}
    aether_opt_size=
    case "$aether_opt_pipeline" in
        'default<Os>') aether_opt_size=optsize ;;
        'default<Oz>') aether_opt_size=minsize ;;
        *) return 0 ;;
    esac
    case "${AETHER_LLVM_VERSION%%.*}" in
        21|22) aether_opt_pipeline="forceattrs,$aether_opt_pipeline" ;;
        *) aether_opt_pipeline='forceattrs,default<O2>' ;;
    esac
}
