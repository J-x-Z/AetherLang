# Source from the repository root. Prefer the pinned rustup toolchain when it is
# installed, even on hosts where a standalone Homebrew cargo shadows the proxy.
if ! { rustc --version 2>/dev/null | grep -q '^rustc 1\.100\.0 ' &&
       cargo --version 2>/dev/null | grep -q '^cargo 1\.100\.0 '; } &&
   command -v rustup >/dev/null 2>&1; then
    if aether_rustc=$(rustup which --toolchain 1.100.0 rustc 2>/dev/null); then
        PATH="$(dirname -- "$aether_rustc"):$PATH"
        export PATH
    fi
fi
cargo --version
rustc --version

# On Darwin rust-objcopy may need the selected Rust sysroot's LLVM
# when Cargo strips either a development or a release artifact. Scope
# the lookup to this command, separate from llvm-sys and later tests.
aether_cargo() (
    if [ "$(uname -s)" = Darwin ]; then
        rust_lib=$(rustc --print sysroot)/lib
        if [ -f "$rust_lib/libLLVM.dylib" ]; then
            export DYLD_FALLBACK_LIBRARY_PATH="${DYLD_FALLBACK_LIBRARY_PATH:+$DYLD_FALLBACK_LIBRARY_PATH:}$rust_lib"
        fi
    fi
    cargo "$@"
)

# The build happens at the repository root. Only the Rust seed needs the
# developer SDK. The native distribution can select a smaller Clang runtime.
. ./scripts/llvm-select.sh
aether_select_llvm() {
    case "$1" in
        auto) aether_want='' ;;
        llvm|llvm21) aether_want=21 ;;
        llvm22) aether_want=22 ;;
        llvm23) aether_want=23 ;;
        *) return 2 ;;
    esac
    if [ -n "$aether_want" ]; then
        case "${AETHER_LLVM_VERSION:-}" in
            "$aether_want"|"$aether_want".*) ;;
            *) AETHER_LLVM_VERSION=$aether_want ;;
        esac
    fi
    aether_find_llvm sdk || return 1
    aether_feature=llvm$aether_major
    case "$aether_major" in
        21) export LLVM_SYS_211_PREFIX="$AETHER_LLVM_PREFIX" ;;
        22) export LLVM_SYS_221_PREFIX="$AETHER_LLVM_PREFIX" ;;
        23) export LLVM_SYS_231_PREFIX="$AETHER_LLVM_PREFIX" ;;
    esac
    # The LLVM textual dialect, optimizer, linker driver and unit-cache
    # probes belong to this selection. A developer's explicit CC still wins.
    PATH="$AETHER_LLVM_PREFIX/bin:$PATH"
    export PATH AETHER_IR_CC="$PWD/scripts/aether-cc"
    if [ -z "${CC:-}" ]; then export CC=$AETHER_IR_CC; fi
    if [ "$(uname -s)" = Darwin ]; then aether_macos_sdk || return 1; fi
    printf 'LLVM %s (%s)\n' "$AETHER_LLVM_VERSION" "$AETHER_LLVM_PREFIX" >&2
}
