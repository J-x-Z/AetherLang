# Editing Core and Script with the self-hosted compiler

Run the server on standard input and output. Use the same `--module`
bindings as a compiler invocation. A module points to its exact entry file,
so two package versions can coexist even if their files have the same name.

```sh
"$AETHC" lsp --sysroot "$ROOT" --module alpha="$OLD/mod.aeth" --module beta="$NEW/mod.aeth"
```

Open documents supply in-memory overlays. Source positions use UTF-16 code
units. An incremental update that splits a surrogate pair, goes beyond a line
or addresses a nonexistent line is rejected as a unit. Stale document
versions do not replace newer content.

## Package navigation and rename

Definitions and references include the imported name and its explicit
`as` alias in a grouped use tree. Completion follows the selected module
and its public re-exports. A partial qualified path can be completed after
its dependency has loaded, even when the current function body is incomplete.
Completion lists are bounded at 4,096 labels. Wildcard traversal visits each
selected module once with an import nesting limit of 128.

### Core members and type annotations

Both the self-hosted server and the Rust seed can complete an ordinary Core
record receiver. For `let p: Packet = ...;`, `p.` offers named fields and
visible inherent methods with a `self` receiver. `p.si` filters those names
to the typed prefix. Module paths such as `wire::` use the public bindings
of the selected module. A missing member can be checked on a temporary
in-memory copy. The copy never changes the document version, diagnostics,
or rename index. An unresolved receiver can yield an empty list. Completing
a name does not check the arguments or borrowing rules of the eventual call.

Definition and reference queries include explicit named Core types on
locals, parameters, return values and record fields. For `p: wire::Packet`,
place the cursor on `Packet`. These editor references leave CLI `symbols`
output unchanged. This coverage excludes inferred type spellings, arbitrary
generic projections, Script-generated type spans and union field completion.
The Rust seed supports navigation and completion. The editing operations
below require the self-hosted server.

```sh
python3 -B tests/engineering04/editor_parity.py \
    --compiler "$AETHC_NATIVE" --seed "$AETHC_RUST" --work-dir "$OUT/editor"
```

Either compiler option can be omitted to exercise only the available server.

### Rename scope

Use `textDocument/prepareRename` and `textDocument/rename` on the exported
spelling or an unaliased use. The server analyses the requested root, open
document roots and their transitive dependencies. Open any other consumer
roots before a project-wide rename. The server does not crawl unrelated
directories or guess package versions.

The edit includes the matching declaration and the uses bound to it,
preserving explicit aliases and their calls. Supported targets include
functions, constants, statics, parameters, local bindings and named fields.
Generated methods, foreign and unmangled entry points, `main`, type names
and ambiguous aliases are excluded. Open roots must check successfully.
Save all affected documents first. The server compares their actual bytes
with disk, including after replaying the proposed edit on private overlays.
It rejects name collisions, captured references and missing uses. An index
truncated at 262,144 occurrences cannot authorize a rename. Renames allow
up to 4,096 sites and 16 MiB each of source and proposed text.

## Command-line symbol index

Use `aethc-native symbols FILE.aeth --sysroot "$ROOT"` for a standalone
source graph, or `jxz symbols --frozen` from a package to resolve its exact
dependency identities. The JSON has two arrays, `symbols` and `references`.
Join a reference's `symbol` to its declaration's `id` in **that document**.
Positions include zero-based UTF-8 byte offsets and UTF-16 columns, plus
one-based physical lines and Unicode scalar columns. The end is exclusive.

The CLI interns original declarations by file, line and byte column. It
does not use a specialization's address as the symbol identity. Source
tools cache positions at scalar boundaries roughly every 256 bytes.
A request exceeding the traversal bounds (262,144 occurrences or depth
512), output limit (128 MiB CLI) or arena budget returns an error rather
than publishing an incomplete index. LSP frames are limited to 16 MiB.

```sh
python3 -B tests/engineering04/symbols.py --compiler "$AETHC" --work-dir "$OUT/symbols"
```

To compare byte-for-byte with an older native driver add
`--reference-compiler "$OLD" --repeat 5`. Paths and inputs must be the
same for both programs. The regression also checks each reference in a
single line with 88,000 Unicode identifiers, a supplementary character in a
comment, CRLF and a second line. A separate oversized case must fail with
no JSON output.

## Formatting and fixes

The self-hosted CLI also works without an editor. Check a complete source
entry with its imports. The selected file is the only one formatted or linted.
JXZ supplies the same locked package graph as the build. For a workspace,
select a single member so the output describes exactly one file.

```sh
aethc-native fmt src/main.aeth > "$OUT/preview.aeth"
aethc-native fmt --check src/main.aeth
aethc-native lint src/main.aeth
aethc-native lint --fix src/main.aeth > "$OUT/review.aeth"
jxz workspace app fmt --check --frozen
jxz workspace app lint --fix --frozen > "$OUT/app.aeth"
```

These commands never write to the source file. Always redirect to a different
file as the shell opens it before starting the command. `fmt` prints formatted
bytes (four spaces, preserve line endings and final empty lines, add a missing
final newline). `fmt --check` is silent. `lint` returns one `aether.lint.v1`
JSON object with `path`, `encoding` and `diagnostics` using zero-based UTF-16
ranges. `lint --fix` prints the complete edited source. A clean check, a
successful preview or successful fixes exit 0. Formatting drift under
`--check` and findings without `--fix` exit 2. The compiler exits 1 on error,
with diagnostics on stderr. JXZ also uses 2 for its own usage errors.

Both source modes require a valid program, accept hosted targets and leave
code generation disabled. Edited bytes are checked again in memory with
the selected target, mapping and loaded dependency snapshots. The CLI
rejects incomplete scans above 262,144 findings, buffers above 128 MiB
and lexer arena exhaustion (128 MiB per separate lex). This path uses
`aethc-native` on POSIX or self-hosted `aethc.exe` on Windows.

`textDocument/formatting` uses the open document. Core indentation follows
delimiters. Script retains its original indentation. Horizontal spacing is
normalized around tokens while preserving existing physical lines, literal
spellings, comment text and line endings. Ambiguous single angle brackets
keep their spacing. The formatter compares the resulting token kinds, values
and lines against the input. The second request on formatted text returns
an empty edit list. Supported options are `tabSize` from 1 to 16,
`insertSpaces`, `trimTrailingWhitespace`, `insertFinalNewline` and
`trimFinalNewlines`. Comment tails and tokenless lines retain their whitespace.

Valid documents receive two kinds of warning where applicable.

- `unused_mut` applies to Core scalar locals. The AST analysis distinguishes
  shadowed bindings and excludes assigned and address-taken values. Proposed
  deletions are checked together by the compiler on an isolated overlay.
- `trailing_whitespace` removes spaces and tabs after the final source token,
  including in Script. A trailing comment is left intact.

Use `textDocument/codeAction` with `context.only` containing `quickfix`
for individual warnings or `source.fixAll.aether` for the entire document.
The server returns up to 512 warnings and declines a truncated fix-all.
An explicit outdated version is rejected for formatting and code actions.
Clients that advertise `workspace.workspaceEdit.documentChanges` receive
versioned text edits. Other clients receive a URI-keyed `changes` map.
The client applies the edits. The server never writes source files.

## Source debugging with LLDB

The self-hosted compiler accepts `-g` with its default LLVM backend or
`--backend c`. Hosted builds support executables, objects and direct
source emission. Explicit Linux, Windows GNU and bare-metal targets support
LLVM IR and objects. Web, check-only commands, `--strip`, incremental units
and cross-target C reject this flag. The Rust seed has a separate driver.

```sh
"$AETHC" build tests/regressions/debug04/app.aeth -g -O0 -o "$OUT/example"
lldb "$OUT/example"
```

[Direct LLVM emission](../src_aether/core/debug_llvm.aeth) writes statement
positions, lexical scopes, function signatures and storage locations from
the checked program. It uses the [LLVM variable-location intrinsics](https://llvm.org/docs/SourceLevelDebugging.html#debug-intrinsics)
and DWARF 4 with C11 debugger expression syntax. The ABI symbols stay unchanged.
The visible types describe storage, including pointer representations of
references, the discriminant and aligned payload of an enum, packed field
offsets and fixed arrays. Ownership, active enum alternatives and a source
language expression evaluator are outside the debugger's model.
`--emit-c -g` still uses line directives and descriptive identifiers.
Compile a standalone generated C file with debug information enabled.

Set breakpoints by file and line. In this example the first stop is in a
generic function, followed by an imported function, a second generic
instantiation and finally the resumed async task.

```text
breakpoint set -f number.aeth -l 3
breakpoint set -f number.aeth -l 10
breakpoint set -f app.aeth -l 7
run
frame variable -r "__(value|copy)$"
thread backtrace
continue
frame variable -r "__(input|adjusted)$"
continue
continue
frame variable -r "__(saved|resumed)$"
thread backtrace
continue
```

- Source paths refer to the files used at build time. The mapping covers
  Core and Script lines. LLVM uses statement token columns and line zero
  for synthetic instructions. C columns refer to the generated expressions
  and helpers can appear under `<aether-generated>`. Some statements,
  including a yield, may have no individual stopping point.
- Internal names retain a unique ID before a suffix such as `__adjusted`.
  Use `frame variable -r` to find a local or inspect a field by its suffix.
  Separate generic instantiations can resolve to the same source line.
  A resumed task exposes a poll frame such as `__resume__poll` and restored
  locals. The backtrace shows the physical callers active at this stop.
  It cannot reconstruct callers from an earlier suspension.
- Use `-O0` to inspect locals. Optimization can remove variables and frames.
  Debug output contains source paths and symbol names.
- On macOS, keep the adjacent `example.dSYM` with the executable. The
  compiler checks the two UUIDs and serializes debug publication. It
  rejects unmanaged or redirected bundles. A failed executable rename
  restores the previous debug image. The two paths are updated separately,
  so a reader should wait for the build to finish before attaching.

## Reproduce

```sh
python3 -B tests/engineering04/source_tools.py --compiler "$AETHC" --jxz "$JXZ" --work-dir "$OUT/cli"
python3 -B tests/editor04.py --compiler "$AETHC" --work-dir "$OUT/editor"
python3 -B tests/bootstrap_lsp.py --compiler "$AETHC" --work-dir "$OUT/legacy" --no-injection
```

The focused runner opens two mapped versions, checks exact UTF-16 ranges,
applies proposed edits to independent copies and checks the copies through
the CLI. It covers capture in both directions, stale and unsaved content,
nested comments, CRLF, Script and nine formatting round trips. Raw protocol
frames, response hashes and the compiler digest are under the work directory.

The debug runner executes its own fixtures normally and inspects LLDB
breakpoint locations offline. Supply `--launch` on a host with debugger
authorization to check all four live stops, local values and caller frames.
The JSON report leaves `live` null for an offline run. On macOS, the
runner starts its newly built child with `POSIX_SPAWN_START_SUSPENDED`,
attaches LLDB to that child and verifies exit status independently. This
avoids a loader stall observed with debugserver launching on a removable
volume. Normal debugger authorization is required. On the M4, both C and
LLVM reached the two generic instances, the nested call and the resumed
poll. LLDB read `saved = 14` and `resumed = 17` before a single return stop
completed and both programs exited with status zero. Generated task stores
keep diagnostic origins without introducing duplicate source breakpoints.

```sh
python3 -B tests/debug04.py --compiler "$AETHC" --sysroot "$ROOT" --work "$OUT/debug" --report "$OUT/debug.json"
```

The emulated ARM64 test runs twice, first with the mapped C program,
then with a direct LLVM object built for `aarch64-unknown-none`. The latter
adds `#![no_std]` on the first line of the fixture. Both use the project's
freestanding memory primitives and a startup stub with a stop after main. LLDB connects to QEMU's
loopback GDB endpoint. It checks both instantiations of `keep`, `offset`, the
resumed async poll, local values and the complete expected caller prefix at
each stop. It checks register `w0` after return. The run uses 64 MiB of guest
RAM, one TCG CPU, no guest NIC and no disk. The `emulated` record is separate
from a host debugger launch. Set `AETHER_DEBUG_CC`, `AETHER_DEBUG_LD`,
`LLDB` and `QEMU_AARCH64` to select the four tools if needed.

```sh
python3 -B tests/debug04.py --compiler "$AETHC" --work "$OUT/debug" \
  --emulated --report "$OUT/guest-lldb.json"
```

Both guests use strict alignment because address translation starts disabled.
The C and LLVM records are `emulated` and `llvm_emulated`. This checks ELF
execution under emulation. Host attachment remains a separate result.
