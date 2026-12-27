# Shared by POSIX acceptance scripts. Read a single file on stdin so escaping
# in the filename cannot affect the digest. Keep command failures observable.
if command -v sha256sum >/dev/null 2>&1; then
    aether_sha256sum() { sha256sum "$@"; }
elif command -v shasum >/dev/null 2>&1; then
    aether_sha256sum() { shasum -a 256 "$@"; }
else
    echo 'need sha256sum or shasum -a 256' >&2
    return 1
fi

aether_file_sha256() {
    line=$(aether_sha256sum < "$1") || return 1
    digest=${line%% *}
    case "$digest" in *[!0-9a-f]*) return 1;; esac
    [ "${#digest}" = 64 ] || return 1
    printf '%s\n' "$digest"
}
