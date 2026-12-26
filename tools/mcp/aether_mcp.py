#!/usr/bin/env python3
"""Serve Aether compiler queries over newline-delimited MCP stdio."""
import argparse
import json
import os
import sys
from pathlib import Path

VERSIONS = ("2025-11-25", "2025-06-18")
MAX_LINE = 256 * 1024


def string(description, maximum=4096):
    return {"type": "string", "minLength": 1, "maxLength": maximum, "description": description}


def integer(description, minimum=0, maximum=2**31 - 1, **options):
    return {"type": "integer", "minimum": minimum, "maximum": maximum,
            "description": description, **options}


ENTRY = {"entry": string("Project-relative source entry. Omit to use the configured project entry.")}
POSITION = {"file": string("Project-relative source file containing the occurrence."),
            "line": integer("Zero-based source line."),
            "character": integer("Zero-based UTF-16 code unit offset on that line.")}
PAGE = {"offset": integer("Number of matching results to skip.", default=0),
        "limit": integer("Maximum number of matching results to return.", 1, 100, default=20)}


def object_schema(properties):
    return {"type": "object", "properties": properties, "required": list(properties)}


PROFILE_GOALS = ["performance", "low-latency", "balanced", "energy-saving",
                 "background", "battery-powered", "headless"]


def sdk_output(name):
    text = {"type": "string"}
    number = {"type": "integer", "minimum": 0}
    optional_number = {"type": ["integer", "null"], "minimum": 0}
    origin = {"enum": ["local", "external", "synthetic"]}
    if name == "vdevice_check":
        fields = {"abi": {"const": 1}, "name": text, "version": number,
                  "registers": number, "layout": text}
    elif name == "protocol_check":
        fields = {"protocol": text, "id": number, "first": number, "version": number,
                  "messages": number, "features": number}
    elif name == "wayland_check":
        fields = {"wire": {"const": "wayland"}, "name": text, "interfaces": number,
                  "messages": number, "arguments": number, "enums": number, "entries": number,
                  "unresolved_references": number}
    elif name == "wayland_compat":
        fields = {"compatible": {"const": True}}
    elif name == "transport_check":
        fields = {"protocol": text, "id": number, "messages": number, "routes": number,
                  "fixed": number}
    elif name == "input_check":
        fields = {"schema": {"const": "AIN1"}, "abi": {"const": 1}, "kinds": number,
                  "sinks": number, "window_ns": number}
    elif name == "profile_analyze":
        counts = {"type": "array", "items": number, "minItems": 16, "maxItems": 16}
        hot = object_schema({"source": number, "key": number, "hits": number})
        fields = {"abi": {"const": 1}, "origin": origin, "workload": number, "window_ns": number,
                  "events": number, "dropped": number, "filtered": number, "counts": counts,
                  "sampled": counts, "exit_path": hot, "device_register": hot, "memory_page": hot,
                  "cpu_bp": optional_number, "gpu_bp": optional_number, "hints": number,
                  "recommendations": {"type": "array", "items": text}}
    else:
        fields = {"abi": {"const": 1}, "origin": origin, "workload": number,
                  "goal": {"enum": PROFILE_GOALS}, "basis": {"enum": ["model", "meter", "synthetic-nj"]},
                  "id": number, "score": number, "eligible": number, "batch": number, "threads": number,
                  "gpu_percent": number, "depth": number, "wait": {"enum": ["poll", "event"]},
                  "per_job_ns": number, "p50_ns": number, "p95_ns": number, "p99_ns": number,
                  "model_points_per_job": optional_number, "meter_nj_per_job": optional_number}
    success = object_schema(fields)
    if name == "profile_select":
        # Only synthetic trials with an explicit energy value include this field.
        success["properties"]["fixture_nj_per_job"] = number
    return {"type": "object", "oneOf": [success, object_schema({"error": text})]}


def output_schema(name):
    text = {"type": "string"}
    number = {"type": "integer", "minimum": 0}
    if name == "graphics_plan":
        offset = {"type": ["integer", "null"], "minimum": 0}
        step = object_schema({"index": number, "ops": number, "pixels": number,
                              "sourceWords": number, "baseWords": number, "targetWords": number,
                              "sourceOffset": offset, "targetOffset": offset})
        plan = object_schema({"schemaVersion": {"const": 1}, "ok": {"const": True},
                              "mode": {"enum": ["auto", "fused", "separate"]},
                              "srcWidth": number, "srcHeight": number, "width": number, "height": number,
                              "requestedOps": number, "ops": number, "budget": number, "passes": number,
                              "steps": number, "bytes": number, "unfusedBytes": number,
                              "dispatches": {"type": "array", "items": step}})
        return {"type": "object", "oneOf": [plan, object_schema({"error": text})]}
    loc = {"$ref": "#/$defs/location"}
    pos = {"$ref": "#/$defs/position"}
    defs = {"position": object_schema({"line": number, "character": number}),
            "location": {"oneOf": [object_schema({"external": {"const": True}}),
                                    object_schema({"file": text, "range": object_schema({"start": pos, "end": pos})})]}}
    diagnostic = object_schema({"code": {"type": ["string", "null"]}, "severity": {"type": ["string", "null"]},
                                "message": text, "location": {"anyOf": [loc, {"type": "null"}]}})
    diagnostic["properties"]["messageTruncated"] = {"type": "boolean"}
    fields = {"schemaVersion": {"const": 1}, "positionEncoding": {"const": "utf-16"},
              "compiler": text, "entry": {"type": ["string", "null"]}, "ok": {"type": "boolean"}}
    common = list(fields)
    fields["diagnostics"] = {"type": "array", "items": diagnostic}
    success = []
    if name == "aether_check":
        success = ["diagnostics"]
    else:
        defs["symbol"] = object_schema({"name": text, "kind": text, "type": text, "definition": loc})
        defs["symbol"]["properties"]["typeTruncated"] = {"type": "boolean"}
        symbol = {"$ref": "#/$defs/symbol"}
        if name != "aether_symbols":
            fields["symbol"] = {"anyOf": [symbol, {"type": "null"}]}
            success.append("symbol")
        if name != "aether_definition":
            fields.update(items={"type": "array", "items": symbol if name == "aether_symbols" else loc},
                          total=number, nextOffset={"type": ["integer", "null"], "minimum": 0})
            success.extend(("items", "total", "nextOffset"))
    fields["error"] = text
    # A completed analysis can have compiler diagnostics. Tool invocation failures
    # (e.g. invalid path or position) carry a separate, actionable error message.
    return {"type": "object", "$defs": defs, "properties": fields,
            "oneOf": [{"required": ["error"]},
                      {"required": common, "if": {"properties": {"ok": {"const": True}}},
                       "then": {"required": success}, "else": {"required": ["diagnostics"]}}]}


def tool(name, description, properties, required=(), output=None):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties,
                            "required": list(required), "additionalProperties": False},
            "outputSchema": output or output_schema(name),
            "annotations": {"readOnlyHint": True, "openWorldHint": False}}


TOOLS = {item["name"]: item for item in (
    tool("aether_check", "Type-check the entry and imported modules. Return compiler diagnostics.", ENTRY),
    tool("aether_definition", "Resolve the declaration at a source position in the entry's module graph.",
         {**ENTRY, **POSITION}, POSITION),
    tool("aether_references", "Find references to the declaration at a source position in the entry's module graph.",
         {**ENTRY, **POSITION, **PAGE}, POSITION),
    tool("aether_symbols", "Search declarations by name in the entry's module graph.",
         {**ENTRY, "query": string("Name or substring to search for.", 512), **PAGE}, ["query"]),
)}


GRAPHICS_PLAN = tool(
    "graphics_plan", "Plan a packed image pipeline and estimate transient bytes. No device execution.",
    {"srcWidth": integer("Source width in pixels.", 1, 16384),
     "srcHeight": integer("Source height in pixels.", 1, 16384),
     "width": integer("Output width in pixels.", 1, 16384),
     "height": integer("Output height in pixels.", 1, 16384),
     "ops": integer("Image operation mask. Scaling is inferred. Bit 4096 ignores XRGB/XBGR padding.", 0, 8191, default=0),
     "mode": {**string("Execution grouping policy.", 8), "enum": ["auto", "fused", "separate"],
              "default": "auto"},
     "budget": integer("Transient bytes, zero for unlimited.", 0, 2**64-1, default=0)})


def sdk_tool(name, description, suffix, properties=None, required=()):
    inputs = {"file": string(f"Project-relative {suffix} file."), **(properties or {})}
    return tool(name, description, inputs, ["file", *required], output=sdk_output(name))


SYSTEMS_TOOLS = {item["name"]: item for item in (
    sdk_tool("vdevice_check", "Validate a device schema and report register count and layout.", ".json"),
    sdk_tool("protocol_check", "Validate a protocol schema and report versions and features.", ".ap"),
    sdk_tool("profile_analyze", "Summarize a saved AVP1 event capture. No live collection.", ".avp",
                 {"windowNs": integer("Event grouping window in nanoseconds.", 0, 10**18-1, default=250000)}),
    sdk_tool("profile_select", "Rank saved AVT1 trials for a goal without applying the policy.", ".avt",
                 {"goal": {**string("Scheduling objective.", 32), "enum": PROFILE_GOALS},
                  "basis": {**string("Use model points or metering. Omit to honor the trial file.", 5),
                            "enum": ["model", "meter"]}}, ["goal"]),
)}


SURFACE_TOOLS = {item["name"]: item for item in (
    sdk_tool("wayland_check", "Inspect a Wayland XML bundle. Unresolved references block generation.",
                 ".xml", {"dependencies": {"type": "array", "items": string("Project-relative XML file."),
                                            "maxItems": 15}}),
    sdk_tool("wayland_compat", "Compare an original XML protocol to a proposed revision.",
                 ".xml", {"revision": string("Project-relative proposed XML revision.")}, ["revision"]),
    sdk_tool("transport_check", "Check routes against an APR1 schema without opening a channel.",
                 ".ap", {"routes": string("Project-relative .atr route file.")}, ["routes"]),
    sdk_tool("input_check", "Validate input routing, sinks and coalescing window.", ".aip"),
)}


def inspection_tools():
    text, record = {"type": "string"}, {"type": "object"}
    count = {"type": "integer", "minimum": 0}
    strings = {"type": "array", "items": text}
    page = object_schema({"items": {"type": "array", "items": record}, "total": count,
                          "nextOffset": {"type": ["integer", "null"], "minimum": 0}})

    def inspect(name, description, properties, fields):
        success = object_schema({"schemaVersion": {"const": 1}, **fields})
        return tool(name, description, properties,
                    output={"type": "object", "oneOf": [success, object_schema({"error": text})]})

    return {t["name"]: t for t in (
        inspect("llvm_toolchain", "Show startup LLVM versions, target, CPU and reported tool availability.", {},
                dict(compiler=text, llvm=text, seed_llvm=text, target=text, cpu=text,
                     tools={"type": "object", "additionalProperties": {"type": "boolean"}})),
        inspect("composite_sdk", "Show AC1 components and whether listed SDK files match their manifest.", {},
                dict(abi={"const": 1}, system=text, arch=text, backend=text, target=text, manifestSha256=text,
                     manifestMatches={"type": "boolean"}, mismatchCount=count, files=count,
                     headers=strings, libraries=strings, tools=strings, toolVersions=record, features=record)),
        inspect("competition_explain", "Inspect a saved plan and recorded measurements. No compilation or execution.",
                dict(shape=integer("Element count. Defaults to the smallest recorded shape.", 1, 2**32-1),
                     candidate=integer("Optional candidate ID to inspect.", 1, 2**32-1),
                     offset=integer("Entries to skip in each of the two result pages.", default=0),
                     limit=integer("Maximum entries per page.", 1, 16, default=8)),
                dict(format={"const": "aether.competition.1"}, reportSha256=text, metadata=record, toolchain=record,
                     hardware=record, backends=strings, graph={"type": "array", "items": record},
                     shape={"type": ["integer", "null"], "minimum": 1}, shapes={"type": "array", "items": count},
                     plan={"type": ["object", "null"]}, sampling=record, candidateCount=count,
                     verifiedCount=count, candidates=page, rejections=page)),
    )}


INSPECTION_TOOLS = inspection_tools()


def arguments_for(schema, arguments):
    properties = schema["properties"]
    for key in arguments:
        if key not in properties:
            raise ValueError(f"Unknown argument {key[:80]!r}.")
    for key in schema["required"]:
        if key not in arguments:
            raise ValueError(f"Missing required argument {key!r}.")
    result = {}
    for key, spec in properties.items():
        if key not in arguments:
            if "default" in spec:
                result[key] = spec["default"]
            continue
        value = arguments[key]
        if spec["type"] == "array":
            if not isinstance(value, list) or len(value) > spec["maxItems"]:
                raise ValueError(f"{key} must be a list with at most {spec['maxItems']} items.")
            item_schema = object_schema({key: spec["items"]})
            value = [arguments_for(item_schema, {key: item})[key] for item in value]
        elif spec["type"] == "string":
            if not isinstance(value, str) or not spec["minLength"] <= len(value) <= spec["maxLength"]:
                raise ValueError(f"{key} must be a string of 1 to {spec['maxLength']} characters.")
            if "enum" in spec and value not in spec["enum"]:
                raise ValueError(f"{key} must be one of {', '.join(spec['enum'])}.")
            if "\x00" in value:
                raise ValueError(f"{key} contains a null character.")
            try:
                value.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise ValueError(f"{key} contains an unpaired surrogate.") from exc
        elif type(value) is not int or not spec["minimum"] <= value <= spec["maximum"]:
            raise ValueError(f"{key} must be an integer from {spec['minimum']} to {spec['maximum']}.")
        result[key] = value
    return result


def compact(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def tool_result(data, failed=False):
    return {"content": [{"type": "text", "text": compact(data)}],
            "structuredContent": data, "isError": failed}


class Session:
    def __init__(self, project):
        self.project = project
        self.tools = dict(TOOLS)
        if getattr(project, "graphics", None):
            self.tools["graphics_plan"] = GRAPHICS_PLAN
        if getattr(project, "systems", None):
            self.tools.update(SYSTEMS_TOOLS)
        if getattr(project, "surface", None):
            self.tools.update(SURFACE_TOOLS)
        for name in getattr(project, "inspections", {}):
            self.tools[name] = INSPECTION_TOOLS[name]
        self.phase = "new"

    def dispatch(self, message):
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return error(None, -32600, "Expected a JSON-RPC 2.0 request.")
        method = message.get("method")
        if not isinstance(method, str):
            # This server never sends requests. A response has no reply.
            if "id" in message and ("result" in message or "error" in message):
                return None
            return error(None, -32600, "Expected a request method.")
        params = message.get("params", {})
        if "id" not in message:
            if method == "notifications/initialized" and self.phase == "negotiated" and isinstance(params, dict):
                self.phase = "ready"
            return None
        request_id = message["id"]
        if type(request_id) not in (int, str):
            return error(None, -32600, "Request id must be an integer or a string.")
        if not isinstance(params, dict):
            return error(request_id, -32602, "Expected a parameter object.")
        if method == "ping":
            result = {}
        elif method == "initialize":
            if self.phase != "new":
                return error(request_id, -32600, "Session already initialized.")
            version = params.get("protocolVersion")
            client = params.get("clientInfo")
            if not (isinstance(version, str) and isinstance(params.get("capabilities"), dict)
                    and isinstance(client, dict) and isinstance(client.get("name"), str)
                    and isinstance(client.get("version"), str)):
                return error(request_id, -32602, "Expected protocolVersion, capabilities and clientInfo.")
            result = {"protocolVersion": version if version in VERSIONS else VERSIONS[0],
                      "capabilities": {"tools": {}},
                      "serverInfo": {"name": "aether-mcp", "version": "0.4.0-dev"}}
            self.phase = "negotiated"
        elif self.phase != "ready":
            return error(request_id, -32002, "Initialize the session and send notifications/initialized first.")
        elif method == "tools/list":
            if "cursor" in params:
                return error(request_id, -32602, "All tools are returned in one page. Omit cursor.")
            result = {"tools": list(self.tools.values())}
        elif method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments", {})
            if not isinstance(name, str) or name not in self.tools:
                return error(request_id, -32602, "Unknown tool. Use tools/list.")
            if not isinstance(arguments, dict):
                return error(request_id, -32602, "Expected an arguments object.")
            try:
                values = arguments_for(self.tools[name]["inputSchema"], arguments)
                data = self.project.call(name, values)
                if name in SYSTEMS_TOOLS or name in SURFACE_TOOLS or name in INSPECTION_TOOLS:
                    required = self.tools[name]["outputSchema"]["oneOf"][0]["required"]
                    if not all(key in data for key in required):
                        raise ValueError(f"Incomplete {name} response.")
                result = tool_result(data)
            except (ValueError, OSError) as exc:
                result = tool_result({"error": str(exc)[:2048]}, failed=True)
            except Exception as exc:
                # Keep unrelated requests alive after an unexpected compiler-adapter failure.
                print(f"aether-mcp: {type(exc).__name__}: {str(exc)[:2048]}", file=sys.stderr)
                return error(request_id, -32603, "Compiler query failed unexpectedly. See server stderr.")
        else:
            return error(request_id, -32601, "Method not found.")
        return {"jsonrpc": "2.0", "id": request_id, "result": result}


def invalid_constant(value):
    raise ValueError(f"Invalid JSON literal {value}")


def serve(project, source, sink):
    session = Session(project)
    while True:
        line = source.readline(MAX_LINE + 1)
        if not line:
            return
        if len(line) > MAX_LINE:
            while line and not line.endswith(b"\n"):
                line = source.readline(MAX_LINE + 1)
            reply = error(None, -32700, "Input line exceeds the 256 KiB limit.")
        else:
            try:
                message = json.loads(line.decode("utf-8"), parse_constant=invalid_constant)
            except (ValueError, RecursionError):
                reply = error(None, -32700, "Invalid UTF-8 or JSON.")
            else:
                reply = session.dispatch(message)
        if reply is not None:
            # backslashreplace preserves JSON escapes for unpaired surrogates in request ids.
            sink.write(compact(reply).encode("utf-8", errors="backslashreplace") + b"\n")
            sink.flush()


def default_command(name):
    # Installed tools and unpacked archives have their matched drivers beside the manifest.
    bundle = Path(__file__).resolve().parent.parent.parent
    bundled = bundle / (name + ".exe" if os.name == "nt" else name)
    if (bundle / "manifest.json").is_file() and bundled.is_file():
        return str(bundled)
    return name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="Project directory")
    parser.add_argument("--entry", help="Default entry relative to the project directory")
    parser.add_argument("--compiler", default=default_command("aethc"), help="Compiler executable (default: bundled aethc or PATH)")
    parser.add_argument("--jxz", default=default_command("jxz"), help="JXZ executable (default: bundled jxz or PATH)")
    parser.add_argument("--systems-sdk", type=Path, help="Trusted absolute Systems SDK root for read-only queries")
    parser.add_argument("--surface-sdk", type=Path, help="Trusted absolute Surface SDK root for read-only queries")
    parser.add_argument("--toolchain", type=Path, help="Trusted absolute aether04 executable for LLVM information")
    parser.add_argument("--composite-sdk", type=Path, help="Trusted absolute Composite SDK root for manifest checks")
    parser.add_argument("--competition-report", type=Path, help="Absolute path to one saved competition report")
    graphics = parser.add_mutually_exclusive_group()
    graphics.add_argument("--graphics", help="Trusted aether-graphics executable for graphics_plan")
    graphics.add_argument("--no-graphics", action="store_true", help="Disable the optional graphics_plan tool")
    args = parser.parse_args()
    if not args.no_graphics and args.graphics is None:
        # Only auto-enable a matched bundle. Never discover a project-local executable.
        candidate = default_command("aether-graphics")
        if Path(candidate).is_absolute():
            args.graphics = candidate
    # Launching from a verified, unpacked release must preserve its inventory.
    sys.dont_write_bytecode = True
    from queries import Project

    try:
        project = Project(args.root, args.compiler, args.entry, jxz=args.jxz, graphics=args.graphics,
                          systems_sdk=args.systems_sdk, surface_sdk=args.surface_sdk,
                          toolchain=args.toolchain, composite_sdk=args.composite_sdk,
                          competition_report=args.competition_report)
    except (ValueError, OSError) as exc:
        parser.exit(2, f"{parser.prog}: {exc}\n")
    try:
        serve(project, sys.stdin.buffer, sys.stdout.buffer)
    except BrokenPipeError:
        pass


if __name__ == "__main__":
    main()
