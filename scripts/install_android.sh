#!/system/bin/sh
# Install a trusted package as its consuming user. Reinstall a previous
# manifest from releases/ to switch back. No system files or profile edits.
set -eu
umask 077
fail() { echo "install_android: $*" >&2; exit 1; }
[ "$(id -u)" != 0 ] || fail "run inside Termux or as the Android shell user"
prefix=${1:?provide an absolute user-owned prefix}
sum=${2:?provide the independent SHA256SUMS digest}
case "$prefix" in /*) ;; *) fail "expected absolute prefix";; esac
case "$sum" in *[!a-f0-9]*) fail "invalid digest";; esac
[ "${#sum}" -eq 64 ] || fail "invalid digest"
root=$(CDPATH= cd "$(dirname "$0")" && pwd -P)
depot="$prefix/opt/aetherlang"
bin="$prefix/bin"
tools="aethc jxz devicec qisac vqsample vqobserve vqrun qresume aether-equiv aether-schedule aether-qplugins"
verify() (
    cd "$1"
    [ "$(sha256sum SHA256SUMS | cut -d' ' -f1)" = "$sum" ] || fail "manifest digest mismatch"
    sha256sum -c SHA256SUMS >/dev/null || fail "payload mismatch"
    ! grep -F '"development"' android.json >/dev/null || fail "use a committed build"
    [ -z "$(find . ! -type f ! -type d -print)" ] || fail "unexpected non-regular entry"
    [ "$(find . -type f | wc -l)" -eq "$(($(wc -l < SHA256SUMS)+1))" ] || fail "unexpected files"
)
verify "$root"
mkdir -p "$depot/releases" "$bin"
for tool in $tools; do
    if [ -e "$bin/$tool" ] || [ -L "$bin/$tool" ]; then
        [ "$(readlink "$bin/$tool")" = "../opt/aetherlang/current/$tool" ] || fail "unmanaged $bin/$tool"
    fi
done
old=$(readlink "$depot/current" || :)
case "$old" in releases/*) ;; "") [ ! -e "$depot/current" ] || fail "unmanaged current";; *) fail "unmanaged current";; esac
tmp=$(mktemp -d "$depot/.stage.XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
dst="$depot/releases/$sum"
if [ ! -d "$dst" ]; then
    cp -R "$root" "$tmp/tree"
    verify "$tmp/tree"
    for tool in $tools; do chmod 700 "$tmp/tree/$tool"; done
    mv -T "$tmp/tree" "$dst"
fi
verify "$dst"
"$dst/aethc" --version
"$dst/jxz" --version
for tool in $tools; do
    if [ ! -L "$bin/$tool" ]; then ln -s "../opt/aetherlang/current/$tool" "$bin/$tool"; fi
done
ln -s "releases/$sum" "$tmp/next"
mv -fT "$tmp/next" "$depot/current"
printf 'previous=%s\nactive=%s\n' "$old" "$(readlink "$depot/current")"
