# JXZ local project driver

This checkout is the 0.4 development candidate. The workspace, scoped
resolver and incremental build commands below require matching development
tools. The published 0.3.3 SDK can still consume exact single-version graphs.

JXZ's active implementation is `src/main.aeth` and its imported Aether modules.
Build it with either current compiler. Generate C in a separate build directory if needed.

The 0.4 source tree retires the unconnected global installation prototype
(`cache`, `database`, `deps`, `http`, `install`, `platform`, `publish`, `query`,
`resolver`, `sources`). No current command uses these internal modules. Projects
that directly import them from an old checkout should pin that source revision.
Use the workspace, registry and dependency commands below for local projects.
They do not provide global installation or publishing.

```sh
AETHC=/absolute/path/to/aethc ./jxz/build.sh /external/build/jxz
python3 jxz/tests/integration.py --jxz /external/build/jxz \
  --aethc /absolute/path/to/aethc --work-dir /external/build/jxz-tests
# Optional backend comparison:
AETHER_BACKEND=c AETHC=/absolute/path/to/aethc ./jxz/build.sh /external/build/jxz-c
python3 jxz/tests/integration.py --jxz /external/build/jxz-c \
  --aethc /absolute/path/to/aethc --backend c --work-dir /external/build/jxz-tests-c
```

`jxz init [name]` creates a project in the current directory without overwriting
sources. `build [--release]`, `run [-- args...]`, `test`, and `clean` operate on
its `Jxz.toml`. JXZ invokes the normal `aethc build` entry point, inheriting the
compiler's default backend (LLVM in a build with LLVM enabled). `AETHER_BACKEND`
can select `llvm` or `c` explicitly. `AETHC` selects the compiler executable and
`CC` selects its linker/C compiler; neither accepts shell text or flag strings.
Compiler diagnostics and nonzero exit codes are preserved. `run` returns the program's exit status (or 128 + terminating signal).

Use `jxz build --release --strip` or `aethc build src/main.aeth -O2 --strip`
for a hosted executable. Linking drops private symbols and debug records on
macOS and Linux, and the COFF symbol table on Windows with LLVM-MinGW.
Explicit exports and string literals can remain visible. Keep a separate
unstripped build for debugging. The compiler rejects the flag for checks,
bare targets and intermediate outputs. Zig cross builds already use `-s`.

### Debugging a package

```sh
cd examples/verified
jxz workspace app build -g --frozen
lldb app/target/.jxz-debug/program
```

Run from the source or installed SDK root. `-g` and `--debug` select a
whole native build and the self-hosted compiler. Set `AETHC` to its path
if it is outside PATH. The default is LLVM. Set `AETHER_BACKEND=c` to use
C. On Windows the executable is `program.exe`. This dedicated directory
uses the configured target root and its existing lock. A normal build or
`run` still uses the ordinary executable. `--strip`, `--incremental` and
foreign targets conflict with project debugging. `--release -g` is legal,
though optimizations can eliminate variables.

The compiler publishes its macOS symbol bundle beside the executable.
`jxz clean` removes the managed debug files and preserves unrelated entries.
Remove a leftover directory only after checking its contents. JXZ refuses
to overwrite an unowned debug directory or follow redirected build paths.
See [source debugging](../docs/EDITOR04.md) for LLDB examples.

### Incremental native builds

```sh
export AETHC=/absolute/path/to/aethc-native
export CC=/absolute/path/to/clang
jxz build --release --frozen --incremental --jobs=3 --explain
```

This mode uses the self-hosted compiler, Clang, and the shared LLVM emitter.
It still resolves the active graph, checks every source file and relinks all
objects. The CPU build needs no Python process. Normal builds remain available
for C, hosted cross builds and the Rust seed. Select 1 to 16 parallel compiler
children, default 2. Set `JXZ_ARENA_MIB` for an explicitly larger frontend
budget with the self-hosted compiler, also for non-incremental checks and builds.
Use absolute tool paths, especially on Windows. This mode has been executed
on macOS arm64.

The cache also hashes the expanded Clang code generation plan obtained
with `-###` on the same IR options and stable input/output placeholders.
This detects effective option changes behind a fixed wrapper, including
response files. A driver that cannot report its plan fails the incremental
build and leaves the last executable intact. Use a normal build for that
driver. Set `JXZ_BUILD_SALT` for inputs invisible in the dry run, such as an
external compiler plugin changing in place or path-specific wrapper logic.
Keep all inputs and options stable until a build finishes.

Each small function gets a translation unit. Larger programs use consecutive
power-of-two batches capped at 64 code units plus one data unit. Internal
references use hidden linkage. Optimizations and binary size can differ from
whole-program builds. A change to a private function typically remakes its
unit. Changing an ABI remakes units containing its users. Changed shared
types, import maps, package pins, compiler images, Clang version or target,
ABI environment and build flags can invalidate every unit. Changes that
renumber declarations or alter batch boundaries may cause extra misses.
The emitted bytes include specialized generics, constants and any generated
sources. Emit generated inputs before starting the build. JXZ never runs
package-provided generators. External link objects participate in every link.
Use stable inputs throughout a build.

`target/.jxz-llvm-v1` is a trusted local build directory, separate from
`JXZ_CACHE`. Keep it out of source distributions. Each hit rechecks the
object and stamp SHA-256. These hashes detect damage, including interrupted
publication. They do not authenticate a malicious cache owner. A second
publisher fails while the output lock is held. A failed child leaves the prior
executable available. The next lock holder removes abandoned temporaries.
`jxz clean` removes owned units and preserves unrelated files.

`--explain` emits per-unit hit or miss reasons. `graph.txt` records modules
(`M` with hex UTF-8 paths and import IDs), units (`U`), lowered symbols
(`F` or `G` with owner, local ID, public flag, generic origin, name, signature
and body hashes), references (`R` with caller ID, referenced ID, module and
name), and `K` with unit ID and six digests for tools, options, package
inputs, common layout, referenced ABI, and definitions. Signatures are
lowered ABI summaries. Source-level checking always runs. The stream limit
is 256 MiB. The final link keeps the Mach-O UUID reproducible on Apple ld.

### Data assets

Use `jxz asset pin FILE -o src/asset_pin.aeth` with trusted build inputs.
To encrypt data for a recipient, run `jxz asset seal FILE --recipient device.crt -o data.cms`.
Both commands require a fresh output path. The [asset guide](../docs/SECURITY.md)
covers the runtime, OpenSSL dependency and optional FileVeil reference checks.

### Quantum programs

With the SDK directory on `PATH`, `jxz qisa build` and `dump` use
`qisac`. The `run`, `sample` and `observe` subcommands use `vqrun`, `vqsample`
and `vqobserve`. Override these executables with `AETHER_QISAC`,
`AETHER_VQRUN`, `AETHER_VQSAMPLE` and `AETHER_VQOBSERVE`. Use
`jxz qisa observe --help` or `jxz qisa sample --help` for arguments.
The [worked examples](../docs/VQPU.md) cover state budgets, observation
before measurement, JSON counts and device requirements. When building from
source, install the tools together using `sh scripts/build_qisa.sh "$OUT/bin"`.

### Hosted cross builds

Set `AETHC` to the self-hosted compiler or the Rust seed and install Zig
on the build host. The LLVM code path also requires a Clang with support for
the requested target. Both compilers can now build JXZ itself and the three
hosted targets below. The self-hosted driver accepts the JXZ Windows alias
and emits the canonical `x86_64-pc-windows-gnu` LLVM triple.

```sh
jxz check --target x86_64-w64-windows-gnu
jxz build --release --target x86_64-w64-windows-gnu
jxz build --target x86_64-unknown-linux-gnu
jxz build --target aarch64-unknown-linux-gnu
jxz clean --target x86_64-w64-windows-gnu
```

`build`, `check`, `symbols` and `clean` accept these three triples.
Their shorter Zig spellings (`x86_64-windows-gnu`, `x86_64-linux-gnu`,
`aarch64-linux-gnu`) and `x86_64-pc-windows-gnu` resolve to the corresponding
four-part triples shown above.
An explicit triple selects a subdirectory of `[build].target`, with its own
lock, inventory and recovery journal. For example, the first build writes
`target/x86_64-w64-windows-gnu/<package>.exe` with the default output root.
Use the same triple to clean that directory. Omitting the flag or passing
`--target native` selects the host output. `run` and `test` use the host.

For cross builds the compiler emits an LLVM object by default, or C source
with `AETHER_BACKEND=c`. C compilation uses `-std=c11` and the same
[floating-point options](../stdlib/native_cc.flags) as native builds. JXZ runs `zig cc` for the selected target, stripping
symbols to keep a single executable. Set `ZIG` to the Zig executable path if
needed. Analysis uses the same compiler target and requires no Zig installation.
Cross builds accept source dependencies and reject `link_objects` in the
project or its dependencies because those paths have no target qualification.

On a POSIX host, verify both backends, linked PE and ELF architectures,
publication rollback and target isolation with the following command.

```sh
python3 jxz/tests/cross.py --jxz /external/build/jxz \
  --aethc /absolute/path/to/aethc --work-dir /external/build/jxz-cross
```

### Machine-readable project analysis

With the 0.4 development kit, `jxz fmt [--check] [file]` and
`jxz lint [--fix] [file]` use the self-hosted compiler and resolve dependencies
as for `check`. Both support `--frozen`, `--features`, a hosted `--target` and
a single workspace member. The default input is the package entry.
`fmt` and `lint --fix` print complete source to stdout. Redirect to a separate
file for review. `fmt --check` is silent and `lint` emits JSON. Both return 2
on differences or findings. See [source tools](../docs/EDITOR04.md#formatting-and-fixes).

Run `jxz check [file]` or `jxz symbols [file]` in the manifest directory. Both
select the build entry by default, resolve the same locked modules as the
language server and skip native link inputs. A successful check is silent.
Symbols are JSON on stdout. Compiler diagnostics are JSON on stderr with exit
status 1. Project configuration errors are reported on stderr. For paged
source queries from an MCP client, see the [local server](../docs/MCP.md).

### Editor language server

Run `jxz lsp` with the directory containing `Jxz.toml` as the working directory.
Configure the editor's server command as the absolute JXZ executable, with
`["lsp"]` as its arguments; `AETHC` selects the compiler as for builds.
The command loads the same manifest and local dependency graph, forwarding
`module_paths` and the exact package entries to `aethc lsp`. Cross-package
definitions and unsaved documents therefore use the project's module mapping.
Restart the server after changing manifest paths or dependency declarations.

Startup neither builds sources nor creates the target directory, locks, or
dependency records. Standard output contains only LSP messages; configuration
and dependency errors go to standard error. Native link flags are not passed to
the language server, and dependency native objects need not exist yet; their
manifest fields still undergo normal syntax validation. JXZ replaces itself with the server process, preserving
its PID, exit status and signal handling. `jxz lsp` accepts no extra arguments.

```toml
[package]
name = "example"
version = "0.1.0"

[build]
src = "src"
target = "target"
# If omitted, main defaults to <src>/main.aeth.
main = "src/application.aeth"
# Additional search roots, in order; relative to this project directory.
module_paths = ["src", "build/generated", "/external/pinned-stdlib"]
# Existing native objects/archives. JXZ does not compile these files.
link_objects = [
    "build/native/platform.o",
    "build/native/ui.o", # comments and trailing commas are supported
    "build/native/events.o",
]
```

The manifest reader supports quoted basic/literal strings, whitespace, comments,
and the fields above. `module_paths` and `link_objects` are optional arrays of
nonempty quoted path strings, defaulting to `[]`. Arrays may span lines and use
comments and a trailing comma; nested arrays, non-string entries, duplicate keys,
control characters and trailing garbage are rejected before the compiler runs.
The existing basic-string escapes (`\\`, `\"`, `\n`, `\r`, `\t`) are decoded;
control characters are then rejected in paths. Raw UTF-8 is preserved; TOML
Unicode escape sequences and multiline strings are not supported.

`build`, `run` and every `test` compilation forward these arrays as repeated
`-I PATH` and `--link-object PATH` arguments, preserving each array's order.
Paths are relative to the directory containing the current `Jxz.toml`, or may be
absolute. Spaces, Unicode, quotes and shell metacharacters remain literal; no
glob, environment or shell expansion occurs. A relative path beginning with `-` or `@`
is prefixed with `./` so neither the compiler nor linker interprets it as an
option or response file. `src` still selects the default main file; add it to `module_paths` when
other entry points (including tests) need that search root. Native files must
already exist, match the target, and expose the declared ABI. Their build policy
remains with the project; this setting does not introduce arbitrary build hooks.
`build` and the build phase of `run` preserve compiler exit codes. `test` retains
its existing aggregate status: 1 if any compilation or test program fails.

### Local path dependencies

```toml
[dependencies]
geometry = { path = "../geometry" }
```

By default the dependency key must match the library's `[package] name`. Its entry is
`<build.src>/lib.aeth` (default `src/lib.aeth`). Paths are relative to the
declaring package. Each canonical package is loaded once, including a library
reached through both sides of a diamond. Cycles and conflicting unaliased
identities are errors. Use `package` to opt into scoped identities and make
the key the import name. The alias only applies inside the declaring package.

```toml
[dependencies]
first = { package = "mathx", path = "../v1" }
second = { package = "mathx", path = "../v2", target = "macos", feature = "bonus" }
```

Activate optional dependencies with `--features=bonus`. Unknown features
are errors. `features = "x,y"` forwards features to a dependency. The same
physical package must receive the same selection via every parent. `target`
can be `macos`, `linux`, `windows` or an accepted hosted target triple. Use
the same flags for `fetch`, `check`, `build`, `verify` and `lsp`. A lock records
the active graph. Run `fetch` first when changing the selection. Pin and test
each configuration separately when their active graphs differ.

### Workspaces

```toml
[workspace]
members = ["queue", "shape", "app"]
```

Member directories must be distinct and resolve under the workspace root.
Each retains its own project, lock and target directory. A virtual workspace
needs no `[package]`. From `examples/verified` run the following commands.

```sh
jxz workspace --all check --frozen
jxz workspace app build --frozen --incremental
jxz workspace app verify --strict --json
jxz workspace app run --frozen
```

`--all` dispatches check, build, test, fetch or update in member order.
Use a single member for interactive or machine-readable commands. If a
library has no main, `check` and `symbols` default to `src/lib.aeth`.

Build, run, test and LSP pass exact library entries to the compiler. Dependencies
can provide module search directories and native link inputs relative to their
own project. In scoped graphs, each package keeps its own ordered search roots. The sorted
`target/.jxz-dependencies` record describes the most recently resolved local
graph. Compilation reads the actual sources on every build. Clean removes the
project's owned outputs. Package names are single filenames of at most 255
bytes. JXZ reserves the `.jxz-` prefix for its records.

### Local verification

Use `jxz verify --strict --json` for the supported integer and array proof
fragment. With an explicit function, `jxz verify --function NAME --exhaustive`
runs the reference interpreter over the entire declared input domain up to
16 bits. This mode reports returns and excluded inputs separately, and stops
on the first trap or unknown. Inspect a witness with
`jxz verify --function NAME --execute '[117]'`. See the [scope and worked
examples](../docs/VERIFY.md) for certificate replay and trusted components.
Normal builds work without the optional Python checker.

### Locked HTTP(S) packages

```toml
[dependencies]
geometry = "1.2.3"
vectors = { version = '2.0.0' }
# Local path dependencies can coexist with registry dependencies.
local_helpers = { path = '../local_helpers' }
```

Set `JXZ_REGISTRY=https://example.org/aether` (no trailing slash) for first
resolution. Set `JXZ_CACHE=/external/build/jxz-cache` to choose cache storage;
the default is `$HOME/.cache/jxz`. `jxz fetch` resolves and verifies the complete
graph without compiling. Build, run and test fetch missing packages through the
same graph. Versions are exactly three unsigned decimal components `x.y.z`,
without leading zeros, prereleases or build metadata. A string or `version`
continues to require an exact version. Use `require` instead of `version`
for up to 16 comma-separated constraints with `< <= = >= > ^ ~`.
`~x.y.z` stays on that minor line, `^x.y.z` keeps the first nonzero
component and all more significant components fixed.

```toml
[dependencies]
old = { package = "mathx", require = ">=1.0.0, <2.0.0" }
new = { package = "mathx", require = "^2.1.0" }
```

Existing pins are preferred. For fresh selection or update, the resolver
tries descending numeric versions from the validated registry index.
Explicit aliases may select different versions. Unaliased edges agree on
one release. Only constraint conflicts permit backtracking. Integrity or
publisher failures stop resolution. The search has a 128-attempt limit and
a cumulative manifest budget. Conflict diagnostics include the dependency
chain. The lock preserves an origin and a manifest digest for each release.

The first successful resolution writes sorted `Jxz.lock` pins containing each
name, version, package-manifest SHA-256 and registry origin. Check this file into
the project. Normal commands retain existing pins even if the registry publishes
new bytes for that version. A changed version/origin requires `jxz update`, which
explicitly reselects pins for the versions currently requested by `Jxz.toml`.
It reuses pinned origins unless `JXZ_REGISTRY` explicitly selects a new origin.
Update does not edit the manifest or publish anything. A failed graph leaves the
old lock intact; unrecognized, symbolic or concurrently changed lock files are
preserved. New dependencies may add pins; successful resolution drops unused pins.

`JXZ_OFFLINE=1` forbids downloads and requires matching pins plus intact cache
contents. Every cache hit verifies the manifest, every file hash and the complete
file set. Corrupt files, additional files and symlinks are rejected. Online repair
preserves corrupt entries in `.jxz-corrupt-*` directories before downloading a
verified replacement. Downloads use isolated `.jxz-fetch-*` directories; only
complete verified packages are atomically published. Process interruption cannot
publish partial packages or locks. Retrying fetch recovers; interrupted staging
directories and quarantines are retained for inspection, with no automatic cache
collector. `clean` preserves the cache and `Jxz.lock`.

Use `jxz fetch --locked` to fill the cache from a checked-in lock without
reselecting versions or rewriting the lock. Missing, unused or changed pins
fail the command, including pins left over after removing the last registry
dependency. A local-only project needs no lock. `--offline` forbids downloads
and `--frozen` combines both restrictions. For example:

```sh
jxz fetch --locked
jxz build --release --frozen
jxz test --frozen
jxz run --frozen -- --flags-for-my-program
```

These options also work on `check`, `symbols` and `lsp`. Analysis always resolves
without fetching. Place program arguments after `--` so that JXZ passes them
through verbatim. Offline mode controls the resolver, not network access by your
program or tests.

LSP resolution only reads existing pins and verified cache entries. It neither
fetches nor updates the lock; run `jxz fetch` before opening an uncached project.
Registry packages require matching `[package] name/version`, relative source,
module and native-object paths without dot/up-level components, and registry-only
dependency edges. Downloaded packages cannot introduce arbitrary local paths.

A registry is an ordinary static HTTP(S) directory. It needs no executable server
API. All files below are UTF-8, tab-separated, LF-terminated, without blank rows:

```text
# index.jxz (the explanatory comment is not part of the file):
JXZ-REGISTRY-1
geometry<TAB>1.2.3<TAB><sha256 of geometry/1.2.3/files.jxz>

# geometry/1.2.3/files.jxz:
JXZ-PACKAGE-1
<sha256><TAB>Jxz.toml
<sha256><TAB>src/lib.aeth
```

Each listed file is served at `<name>/<version>/<relative-path>`; JXZ percent-
encodes spaces and Unicode in URL paths. Files may be binary. The package list
must include `Jxz.toml`. Absolute paths, empty/dot/up-level components, backslashes,
control bytes, duplicate paths and root `.jxz-*` metadata names are rejected.
There is no archive extraction. Index and file-list limits are 1 MiB/4096 rows;
files are at most 16 MiB each and packages at most 64 MiB in total. JXZ requires `curl` 8.4 or newer (older versions did not bound downloads
without Content-Length), with only HTTP(S), no redirect following, bounded time/size and default HTTPS
certificate verification; Aether streams SHA-256 over bounded file reads and `find` enumerates
files. Selection, validation, locks, cache policy and graph handling are Aether.
For compatibility, the default first resolution of source packages trusts the
configured registry. Lock hashes pin later reads. Use the policy below for
publisher authentication, including the first download.

#### Signed dependencies and native objects

Publishers sign the **exact bytes** of each package's `files.jxz` and serve the
detached signature beside it as `files.jxz.sig`. For example, with a dedicated
Ed25519 key and OpenSSL 3:

```sh
openssl pkeyutl -sign -rawin -inkey /secure/publisher.pem -in files.jxz -out files.jxz.sig
```

Consumers provision the public PEM and policy independently of the project and
registry. Each rule has four tab-separated fields. For example:

```sh
printf 'JXZ-TRUST-1\ngeometry\thttps://example.org/aether\t%s\tsource\n' \
    "$HOME/keys/geometry-public.pem" > "$HOME/keys/publishers.tsv"
export JXZ_TRUST="$HOME/keys/publishers.tsv"
export JXZ_REGISTRY=https://example.org/aether
jxz fetch --trusted
jxz build --trusted --release --frozen
```

Use absolute file paths. A configured `JXZ_TRUST` enables checks on every
registry edge. Pass `--trusted` in CI to require the policy even on first use.
Select OpenSSL via `JXZ_OPENSSL` when needed (required absolute path on
Windows). ML-DSA-65 public keys use the same interface with OpenSSL 3.5+.
Every selected package needs one rule for its exact name and origin. The
signature covers the manifest digest entries, including `Jxz.toml` with the
explicit package name and version. The local rule authorizes the origin. The
registry index is a lookup aid. Prefer HTTPS and protect the local key store.

`jxz fetch --trusted` verifies an existing v1 graph before upgrading its lock to
v2. A v2 lock requires the policy. Cached signatures are checked again during
builds, offline resolution and editor analysis. An explicit update cannot
replace a signed version in place. Publish a new version instead. This scheme
does not implement a registry freshness service, delegated revocation or a
sandbox for package code.

**Migration.** Downloaded packages declaring `link_objects`, including indirect
dependencies, now require a valid publisher signature and a fourth field of
`native:<sha256-of-files.jxz>` instead of `source`. Review the actual objects
before approving that digest. A new manifest requires new approval. Local path
packages retain their existing behavior. Cross builds still reject unqualified
objects. Source-only rules do not restrict FFI calls in compiled source.

Real loopback HTTP validation (including interruption and offline rebuild):

```sh
python3 jxz/tests/registry.py --jxz /external/build/jxz \
  --aethc /absolute/path/to/aethc --backend llvm \
  --work-dir /external/build/jxz-registry-tests
```

Tests are `tests/**/test_*.aeth` programs; zero means pass, compile/link/runtime
failure means fail. Paths are discovered as NUL-delimited records, so spaces and
newlines are preserved. Test binaries are rebuilt before execution. `clean`
removes every output recorded by successful JXZ builds and reserved intermediates;
it never recursively deletes the target directory or removes source `.c` files.

The default host implementation requires a 64-bit POSIX host with `find` and
the linker required by `aethc`. macOS is exercised by the integration suite.
The separate Windows x64 adapter passed native project and registry-cache tests
on Windows 11. Online registry commands additionally require `curl`. The dependency-edit/install commands `add`, `remove` and `install`
remain unsupported and return an explicit error; remote publication is not implemented.

Migration: `build` now defaults to debug (`-O0`); pass `--release` for `-O2`.
`run` forwards arguments, `test` reports failures, and `clean` preserves unrelated
files. A successful build atomically updates the deduplicated `.jxz-outputs` collection
in the target directory, so cleanup retains ownership across package renames.
A failed metadata write preserves the previous collection.
Cleanup also reads the previous `.jxz-output-name` format, rejects corrupt or
incomplete records, and preserves unrelated files. Path and process operations
are provided by `stdlib/path.aeth` and `stdlib/process.aeth`.

### Windows x64 build and acceptance

The native Windows adapter is Aether code using Win32/UCRT. Project parsing,
package verification and build publication share the POSIX implementation.
Build preparation (does not execute Windows binaries):

```sh
python3 scripts/bootstrap_jxz_windows.py --compiler /path/to/native/aethc --work-dir /external/windows-jxz
```

The runner freezes sources and emits C/LLVM at O0/O2, links real x64 PE files
with Zig, and checks imports and the SDK enumeration layout. Select
`host_windows.aeth` as `host.aeth` only in that frozen build; the normal source
checkout uses POSIX. `windows_api.aeth` and command quoting are shared with the
self-hosted compiler. No Wine or Windows host is contacted.

On an actual Windows host with native Clang/SDK configured:

```powershell
python jxz/tests/windows_native.py --jxz C:\bundle\jxz.exe --compiler C:\bundle\aethc.exe --cc C:\LLVM\bin\clang.exe --stdlib C:\bundle\stdlib --host-source C:\bundle\source\jxz --work-dir C:\aether-tests
```

That entry validates local/transitive dependencies, changes and deterministic
records, test discovery, output preservation, inherited directory locks,
verified offline cache, and the project LSP. On other hosts it exits **77** with
an explicit skip. Cross-linking is not native runtime acceptance.

Windows uses UTF-8 project paths with wide native APIs and `.exe` output names.
Test discovery and cache verification do not require `find`, `tar`, a shell,
or symlink privileges. Online fetch requires **curl 8.4+**. Windows curl
8.22.0 fetched a three-package graph from a loopback registry with UTF-8 paths.
After the server stopped, both backends rebuilt from the verified cache.
Ownership markers are regular files published atomically through a hard link.
Killing a writer before marker publication can leave a random `.jxz-marker-*`
sibling in the parent directory; it is preserved as an uncommitted artifact,
never treated as ownership or recursively deleted. A filesystem without hard
links fails that operation without replacing existing files.

JXZ acquires the Windows lock by exclusively creating
`.jxz-directory-lock`. Windows removes it when the last owning or inherited
handle closes. A pre-existing file with that name makes the operation fail
and retains its contents. The native suite kills the parent, observes the
child still holding the lock, and builds again after the child exits.
