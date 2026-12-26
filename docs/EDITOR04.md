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

## Formatting and fixes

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

The self-hosted compiler accepts `-g` for hosted C generation. Select
`--backend c` for an executable or `--emit-obj`. A standalone `--emit-c -g`
also emits the source directives and descriptive identifiers. Compile
that file with debug information enabled in the host C compiler. LLVM,
Web, bare-metal targets, check-only commands and `--strip` reject `-g`.

```sh
"$AETHC" build tests/regressions/debug04/app.aeth --backend c -g -O0 -o "$OUT/example"
lldb "$OUT/example"
```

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
  Core and Script lines. Columns belong to the generated C expressions.
  Lowering helpers can appear under `<aether-generated>`. Some statements,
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
The JSON report leaves `live` null for an offline run.

```sh
python3 -B tests/debug04.py --compiler "$AETHC" --sysroot "$ROOT" --work "$OUT/debug" --report "$OUT/debug.json"
```

A second live test works on an emulated ARM64 CPU. It compiles the same
debug-mapped output for an application with no hosted calls. The startup stub
provides a stack, a byte copy and a stop after main. LLDB connects to QEMU's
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

The bootstrap C compiler emits the line mapping. Clang emits DWARF, with
`-mstrict-align` because the guest starts with address translation disabled.
This checks an ELF fixture under emulation. It leaves debugger permissions
and security settings on the host unchanged.
