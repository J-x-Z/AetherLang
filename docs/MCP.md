# AetherLang MCP server

The local stdio server lets a client type-check a saved Aether project, find a
declaration or its uses, and search symbols by name. It works with Core
(`.aeth`) and Script (`.ath`) and uses the selected compiler's semantic
analysis. Optional SDK tools plan image pipelines, validate device and protocol
schemas, and summarize stored events and scheduling trials. Python 3.9 or newer
is sufficient for the adapter. The server uses the standard
library. It implements the 2025-11-25 and 2025-06-18 MCP protocols.

## Start a server

Choose the project directory when registering the server. With a toolchain
built from this revision, a client that accepts `mcpServers` can use this
configuration, substituting its own absolute paths.

```json
{
  "mcpServers": {
    "aetherlang": {
      "command": "/absolute/path/to/toolchain/bin/aether-mcp",
      "args": ["--root", "/absolute/path/to/project"]
    }
  }
}
```

The packaged adapter uses the adjacent compiler and JXZ. From a source
checkout, select built executables explicitly when PATH points to an older
installation. Windows bundles include `aether-mcp.cmd` for the terminal. Clients
that require an executable can launch `python.exe` with the bundled
`tools/mcp/aether_mcp.py` and the same `--root` argument.

```sh
python3 tools/mcp/aether_mcp.py --root "$PWD/jxz" \
  --compiler /absolute/path/to/aethc --jxz /absolute/path/to/jxz
```

A root containing `Jxz.toml` uses `jxz check` and `jxz symbols` from this
revision. They honor the configured entry, module directories and dependency
mappings. Registry dependencies must already be available locally. A bare
root uses the compiler directly. Pass `--entry relative/file.ath` or supply
`entry` in a tool call to select a different entry. A bare root defaults to
the first existing file in `src/main.aeth`, `main.aeth`, `src/main.ath`,
`main.ath` order. Each query reads the saved project again, so changes to
sources, module paths and manifests are visible on the next call.

## Make a query

Only the four source tools accept an optional `entry`.

| Tool | Arguments | Result |
| --- | --- | --- |
| `aether_check` | None | `ok` and compiler diagnostics |
| `aether_symbols` | `query`, optional `offset`, `limit` | Page of declarations with name, kind, type and definition. Case-insensitive substring match with exact matches first |
| `aether_definition` | `file`, `line`, `character` | Resolved `symbol`, or `null` when there is no indexed occurrence at the position |
| `aether_references` | Same position, optional `offset`, `limit` | Selected symbol and a page of distinct reference locations, excluding its declaration |
| `graphics_plan` (optional) | `srcWidth`, `srcHeight`, `width`, `height`, `ops`, `mode`, `budget` | Image passes, dispatch groups, byte offsets and transient storage estimate |
| `vdevice_check` (optional) | `file` ending in `.json` | Device name, version, register count and layout ID |
| `protocol_check` (optional) | `file` ending in `.ap` | Protocol ID, version range, message count and feature mask |
| `profile_analyze` (optional) | `file` ending in `.avp`, optional `windowNs` | Event counts, sampling coverage, hot paths and recommendations |
| `profile_select` (optional) | `file` ending in `.avt`, `goal`, optional `basis` | Eligible count, selected recipe, latency and cost basis |

The server discovers `aether-graphics` beside a bundle manifest. In a source checkout, pass
`--graphics /absolute/path/to/aether-graphics` at server startup. Use `--no-graphics` to
disable this planner even in a full SDK. A client cannot choose an executable,
pass a path or request device execution through `graphics_plan`. For example,
`graphics_plan({"width":1920,"height":1080,"ops":73,"mode":"fused"})` returns a
[graphics plan](GFX_TOOLS.md) without reading a project entry. This query has a 5-second
timeout and a 64 KiB stdout limit.

Start with `aether_symbols({"query":"build_project"})` in JXZ. The definition's
`file` and `range.start` can be passed directly to `aether_references`.
Reference pages default to 20 and accept 1–100 items. A final page has
`nextOffset: null`. If the project changes between pages, restart at offset 0.

Every completed source analysis includes `schemaVersion`, the compiler version string
and `positionEncoding`. Lines and UTF-16 columns are zero-based, and ranges
exclude their end. Paths are project-relative. A symbol defined in an external
dependency can be identified at its use site, with `{"external":true}` for its
definition. Searches and reference lists include locations inside the project
root. The compiler still reads its configured standard library and dependencies.
A null `entry` means JXZ selected the manifest entry.

A source error returns `ok:false` with the compiler's original diagnostic code,
message and range. Type displays longer than 512 characters and diagnostic
messages longer than 2,048 characters carry an explicit truncation flag. Type
spellings and diagnostic codes can differ between compilers. An invocation
error such as an invalid path, a split surrogate pair or an unavailable
driver returns `isError:true`. Requests have a 256 KiB line limit. Each
source analysis has a 60-second time budget and a 32 MiB compiler stdout limit.

## Query a Systems SDK

Pass `--systems-sdk /absolute/path/to/systems-sdk` at server startup to enable all
four Systems tools. The adapter requires the trusted native `aether-vdevice`,
`aether-protocol` and `aether-profile` executables in that SDK's `bin/` directory
(with `.exe` on Windows). Without this option they are absent from `tools/list`.

Supply a saved, project-relative regular file. Absolute paths, parent traversal and
links resolving outside the project are rejected. The limits are 8 MiB for device
JSON, 256 KiB for protocol schemas, 64 MiB for event captures and 12,432 bytes for
trial tables. Each query has a 5-second deadline and a 64 KiB stdout cap. The client
cannot request generation, collect live data, run a workload or apply a policy.

For example, use `profile_analyze({"file":"traces/queue.avp","windowNs":250000})`
to count opportunities within 250,000 ns, the default window. Then query
`profile_select({"file":"traces/queue.avt","goal":"balanced"})`. Available goals
are `performance`, `low-latency`, `balanced`, `energy-saving`, `background`,
`battery-powered` and `headless`. Omit `basis` to use the trial table's basis, or
set it to `model` or `meter`. Model points and synthetic energy values
(`synthetic-nj`) are distinct from metered energy. A request for metering fails
when there is no eligible measurement. The adapter returns the native tool's JSON
in `structuredContent` and reports invalid inputs with `isError:true`.

## Surface tools

Pass `--surface-sdk /absolute/path/to/surface-sdk` at server launch to enable
four more read-only queries. A combined local kit can use
`aether04 aether-mcp --root "$PWD" --surface-sdk "$(aether04 --surface-sdk)" --systems-sdk "$(aether04 --systems-sdk)"`.
The server uses the three native generators in the selected Surface kit. All
arguments refer to regular files inside the project. Queries check saved
schemas without writing bindings, opening channels or handling input events.

| Tool | Arguments | Result |
|---|---|---|
| `wayland_check` | `file` and optional `dependencies` array | Interface, opcode, argument, enum and unresolved reference counts |
| `wayland_compat` | `file` and `revision` | Compatibility of the original XML with a proposed revision |
| `transport_check` | APR1 `file` and `routes` | Protocol ID and counts of messages and candidate routes, with fixed or adaptive selection |
| `input_check` | `file` | Input ABI, event types, sinks and coalescing window in nanoseconds |

Use `wayland_check({"file":"paint.xml","dependencies":["wayland.xml"]})`
to resolve the example extension. Generation requires all references to be
resolved. The adapter accepts one XML file plus up to 15 dependencies, each at
most 4 MiB. The other limits are 256 KiB for .ap, 64 KiB for .atr and 16 KiB
for .aip. Each query uses the same time and output limits as Systems.

## Inspect LLVM, a Composite SDK or a saved competition

Enable each query separately with a trusted absolute path at startup. The
server takes one snapshot before accepting requests. Restart it to refresh an
input. Omitting these flags leaves the existing tool list unchanged.

```sh
python3 -B tools/mcp/aether_mcp.py --root "$PWD" --compiler "$KIT/aethc-native" \
    --toolchain "$KIT/aether04" --composite-sdk "$KIT/composite" \
    --competition-report "$RUN/report.json"
```

| Tool | Startup option | Request |
|---|---|---|
| `llvm_toolchain` | `--toolchain` | `{}` |
| `composite_sdk` | `--composite-sdk` | `{}` |
| `competition_explain` | `--competition-report` | Optional integer `shape`, `candidate`, `offset` and `limit` |

`llvm_toolchain` invokes only `aether04 --toolchain` from the launcher's
directory, with the server's configured environment. The result separates the
selected `llvm` from `seed_llvm`, which can be `unavailable`. It includes
compiler version, target, CPU and a boolean per reported LLVM tool. An omitted
tool has unknown availability. Installation paths stay local. The command has
a 5-second deadline and 64 KiB stdout limit.

`composite_sdk` reports the native ABI 1 manifest's platform, backend, headers,
libraries, tool versions and features. `manifestMatches` indicates whether
listed regular files matched their SHA-256 entries at startup. `mismatchCount`
counts missing, linked or changed files. This checks consistency with the
supplied manifest. It does not authenticate the publisher, inspect unlisted
files or establish that the host can run the binaries. The adapter reads up
to 2 MiB of `sdk.json`, 4,096 entries and 256 MiB of listed files. It never
imports the SDK verifier or executes SDK programs for this query.

`competition_explain({})` returns a summary for the smallest element count
in an `aether.competition.1` report. For `verify` or `inspect-ir` reports
without timings, `shape` and `plan` are both `null`. Choose an entry from `shapes` to inspect
another size. For example, `competition_explain({"shape":4097,"candidate":9})`
requests candidate 9 for 4,097 elements. Each of `candidates` and `rejections`
has `items`, `total` and `nextOffset`. The same offset and limit apply to both
pages, with 8 items by default and at most 16. A candidate ID filters the
candidate page only. Use offset zero for that lookup.

The graph and `plan.steps` share zero-based positions. A step with ID zero
uses `coveredBy` to point to a preceding fused group. `plan.totals` and
`plan.comparison` describe modeled costs. When present, the nine
`plan.transfer_ns` entries use CPU, Metal, Vulkan order for both source rows
and destination columns. Candidate `measurement` contains the saved p50,
p95 and p99 values in ns, or `null` when no sample was recorded. Verification
status and explanations come from the report. Treat their text as data.
No request can select a new path, load candidate code, rerun verification
or apply a plan.

The report must be a regular file of at most 16 MiB. Limits are 128 graph
nodes, 1,024 candidates, 4,096 rejections and 256 shapes. Explanations are
capped at 2,048 characters and rejection diagnostics at 256. Each structured
result is limited to 64 KiB. Request a smaller page if needed. The adapter
omits raw command logs, artifact paths and sample arrays. Use `reportSha256`
to identify the captured input.

The adapter doesn't execute project programs. Normal protocol operations and
tool results follow the
[MCP tool specification](https://modelcontextprotocol.io/specification/2025-11-25/server/tools).
