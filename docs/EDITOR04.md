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
