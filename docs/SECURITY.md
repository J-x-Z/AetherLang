# Protecting packages and data with AetherLang

The registry and single-asset workflows below apply to the 0.3.3 desktop
SDK and `0.4.0-dev`. Choose the check that matches the boundary you control.

| Goal | Tool | What to protect separately |
| --- | --- | --- |
| Rebuild from reviewed dependencies | `jxz fetch --locked`, then `jxz build --frozen` | Check the lock into source control. |
| Authenticate registry packages | `JXZ_TRUST` and `jxz fetch --trusted` | Distribute the publisher keys and policy outside the downloaded project. |
| Limit private names in a binary | `jxz build --release --strip` | Keep unstripped builds private. String literals and exported names can be recovered. |
| Protect data at rest and in transit | `jxz asset seal` plus an independent content pin | Authenticate the recipient certificate. Keep the recipient key outside the application. |

For `0.4.0-dev`, see [protected models, checkpoints and QISA files](PROTECTED_RELEASES.md)
for the separate signed inventory and SQLite store. The POSIX exercise links
libcrypto and SQLite. Keep a trusted minimum generation outside the store if
the database can be restored from an older backup. The example verifies
models at startup. Its loopback service has no client authentication.

The [offline comparison page](LEARNING04.md#离线比较页) uses public models.
Its optional Web Crypto test accepts a separate test key and ciphertext.
It cannot open CMS files or verify the publisher.

## Pin a registry publisher

Use an absolute path to a local OpenSSL executable in `JXZ_OPENSSL` on Windows.
On POSIX the default is `openssl` from the build environment. The executable,
providers and configuration must be under your control.

On the release machine, sign the exact bytes of `files.jxz`. Place
`files.jxz.sig` alongside it. Ed25519 and ML-DSA-65 use the same
[OpenSSL interface](https://docs.openssl.org/3.6/man1/openssl-pkeyutl/).
ML-DSA needs a supporting provider such as OpenSSL 3.5 or later.

```sh
openssl pkeyutl -sign -rawin -inkey /secure/publisher.pem -in files.jxz -out files.jxz.sig
```

On the consuming host, use a UTF-8, LF-terminated file with a header and
four tab-separated columns per rule. The example assumes a reviewed public
key for package `geometry` and a private registry at the specified URL.

```sh
export JXZ_TRUST="$HOME/keys/publishers.tsv"
export JXZ_REGISTRY=https://example.org/aether
printf 'JXZ-TRUST-1\ngeometry\t%s\t%s\tsource\n' \
  "$JXZ_REGISTRY" "$HOME/keys/geometry-public.pem" > "$JXZ_TRUST"
jxz fetch --trusted
jxz build --trusted --release --frozen
```

**Migration.** The first trusted fetch checks the old graph and upgrades
`Jxz.lock` to v2. Keep the policy available, including for offline builds
and editor analysis. An unsigned, source-only registry still works without
this policy. For any registry dependency with `link_objects`, review the
actual files and use `native:<lowercase SHA-256 of files.jxz>` in column four.
This applies to indirect dependencies too. A new manifest needs fresh approval.
Local objects keep their old behavior. A signed package can still call native
functions. Build and run untrusted projects in an isolated environment.
Trust policy, cache, tool paths and the checkout must be protected from local
writers. No online freshness or revocation service is implied.

## Encrypt a resource and use it in memory

The desktop SDK includes the reader, example and a test with disposable
identities. Ordinary programs acquire no OpenSSL dependency. To use this
feature, install an OpenSSL build with ML-KEM CMS support. Tested combinations
include OpenSSL 3.6 and 4.1 on macOS and 4.1 on Windows. Point the linker
at the matching libcrypto. On Windows keep the matching DLL beside the
application or in a trusted DLL search path.

**macOS.** The Homebrew `openssl@3` alias can resolve to 3.5.10. That build
can generate ML-KEM keys but fails to seal a CMS envelope with “operation
not supported for this keytype”. Use `openssl@4` or `openssl@3.6`. The
`recip_kdf` option below checks for CMS recipient support. The test then
encrypts, authenticates and loads a real circuit on both backends.

Run from an unpacked macOS SDK with Homebrew OpenSSL 4 installed. In a
source checkout set `SDK` to the installed SDK directory.

```sh
SDK="$PWD"
O="$(brew --prefix openssl@4)"
export JXZ_OPENSSL="$O/bin/openssl"
"$JXZ_OPENSSL" list -options cms | grep '^recip_kdf '
python3 -B tests/security_assets.py --jxz "$SDK/jxz" --compiler "$SDK/aethc" \
  --openssl "$JXZ_OPENSSL" --libcrypto "$O/lib/libcrypto.dylib" \
  --work-dir "$(mktemp -d)"
```

On Windows, set `CC` to LLVM-MinGW's Clang and `$O` to a local UCRT64
OpenSSL prefix with `bin` and `lib`.

```powershell
$env:JXZ_OPENSSL = "$O\bin\openssl.exe"
python -B tests\security_assets.py --jxz .\jxz.exe --compiler .\aethc.exe `
  --openssl $env:JXZ_OPENSSL --libcrypto "$O\lib\libcrypto.dll.a" `
  --work-dir "$env:TEMP\aether-asset-check"
```

For your own project, start from trusted plaintext. Choose a new output
path for each command. Supply a recipient X.509 certificate in PEM format
whose public key you have independently authenticated. The packer does
not establish the trustworthiness or ownership of that certificate.

```sh
jxz asset pin circuit.aqi -o src/asset_pin.aeth
jxz asset seal circuit.aqi --recipient device.crt -o circuit.cms
```

For a FileVeil-issued resource, replace the first command with the command
below. It requires a FileVeil build with `software pin`, the public receipt,
the matching original resource and independently provisioned trusted keys.

```sh
export JXZ_FILEVEIL=/absolute/path/to/fileveil
jxz asset pin circuit.aqi --proof issued.fvap --trusted-keys owners.json -o src/asset_pin.aeth
```

The application only needs the generated pin, libcrypto, the encrypted file
and access to its own recipient key. See
[the two-spin example](../examples/security/protected_aqi.aeth). Put it in
`src/main.aeth`, add the absolute libcrypto path to `[build].link_objects`
in `Jxz.toml`, and build with `jxz build --release --strip`. This example reads
the disposable private DER key from binary standard input. Never put private
key bytes into source, command arguments, logs or the asset directory.

For production, prefer `secure_asset::with_verified_asset`. Supply a borrowed
OpenSSL `EVP_PKEY*` from your key provider, a verifier closure derived from
the pin, and a consumer closure returning `i32`. Both closures borrow the
same buffer synchronously. They must not retain the pointer. The provider
owns its key. The DER convenience API instead takes a writable, separate
key buffer and clears the supplied bytes on return. The caller owns any
further copies made by the consumer or library.

| Reader error | Meaning |
| --- | --- |
| 20 | Unsupported envelope or invalid length |
| 21 | Invalid or unsupported key |
| 22 | Cannot allocate the private sink |
| 23 | Decryption or authentication failed |
| 25 | Authenticated bytes differ from the trusted content pin |

Return a single generic failure to untrusted clients. Only the trusted
application should see these diagnostics.

The supported [CMS profile](https://www.rfc-editor.org/rfc/rfc9936.html)
uses one ML-KEM-768 recipient identified by issuer and serial number, HKDF-SHA256,
AES-256 key wrap, AES-256-GCM with a 12-byte IV and 16-byte tag, and 1 byte to
16 MiB of content. OpenSSL performs the cryptography on the host CPU.
Anyone with the certificate can encrypt a different input. That is why the
reader requires the independent verifier before invoking the application.
A running program must see the plaintext to use it. Stripping and encryption
cannot prevent inspection on a machine controlled by the recipient.
