"""Exercise the host graphics tool and its optional read-only MCP adapter."""
import argparse
import json
import os
from pathlib import Path
import shutil
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from device_support import ROOT, Runner, options

PACKED = {"srcWidth": 960, "srcHeight": 540, "width": 1920, "height": 1080, "ops": 73}
IMAGE = ["--src-width", 960, "--src-height", 540, "--width", 1920, "--height", 1080, "--ops", 73]
BASE = ["aether_check", "aether_definition", "aether_references", "aether_symbols"]


def check_plan(t, tool):
    assert t.run([tool]) == t.run([tool, "--help"], needle="replay")
    if (ROOT/"Cargo.toml").is_file():
        version = next(line.split('"')[1] for line in (ROOT/"Cargo.toml").read_text().splitlines()
                       if line.startswith("version = "))
    else:
        version = json.loads((ROOT/"manifest.json").read_bytes())["version"]
    assert t.run([tool, "--version"]).strip() == "aether-graphics " + version
    plain = t.run([tool, "plan", *IMAGE], needle="passes=4 steps=1 bytes=0")
    assert "fused" in plain and "external" in plain and "group=1" in plain

    def plan(*args):
        return json.loads(t.run([tool, "plan", "--json", *args]))

    fused = plan(*IMAGE, "--mode", "fused")
    assert fused["schemaVersion"] == 1 and fused["ok"] is True
    assert fused["requestedOps"] == 73 and fused["ops"] == 585
    assert fused["steps"] == 1 and fused["bytes"] == 0 and fused["passes"] == 4
    assert fused["dispatches"] == [
        {"index": 0, "ops": 585, "pixels": 2073600, "sourceWords": 518400,
         "baseWords": 2073600, "targetWords": 2073600, "sourceOffset": None, "targetOffset": None}]
    separate = plan(*IMAGE, "--mode", "separate")
    assert separate["bytes"] == 16588800 and separate["unfusedBytes"] == 24883200
    assert separate["steps"] == separate["passes"] == 4
    assert [row["targetOffset"] for row in separate["dispatches"]] == [0, 8294400, 0, None]
    assert plan("--width", 17, "--height", 19, "--ops", 512)["ops"] == 0
    xrgb = plan("--ops", 4096|1|32|64|1024)
    assert xrgb["ops"] == 4096 and xrgb["dispatches"][0]["baseWords"] == 0
    translucent = plan("--ops", 4096|1|32|64|2048|1024)
    assert translucent["ops"] == 4096|1|64|2048|1024 and translucent["dispatches"][0]["baseWords"] > 0
    assert plan("--budget", 2**64-1)["budget"] == 2**64-1
    for args in (["--width", 0], ["--width", 16385], ["--height", -1], ["--src-width", ""],
                 ["--budget", 2**64], ["--ops", 8192], ["--ops", 0, "--ops", 0],
                 ["--mode", "metal"], ["--json"], ["--unknown", 1]):
        assert t.run([tool, "plan", "--json", *args], 2, "invalid plan option") == ""
    assert t.run([tool, "plan", *IMAGE, "--mode", "separate", "--budget", 1, "--json"],
                 1, "transient budget exceeded") == ""
    assert t.run([tool, "plan", "--ops", 3], 1, "incompatible pixel operations") == ""
    return fused


def check_capture(t, tool):
    path = t.out / "scene Ω.agc"
    records = [(1, 0, 7, 0, 0, 0, 0, 0), (1, 0, 7, 0, 0, 0, 0, 0),
               (5, 4, 0, 1, 2, 3, 256, 0), (6, 1, 0, 0, 0, 0, 0, 0),
               (0xfedcebaf, 2, 0, 11, 13, 17, 19, 23)]
    raw = (struct.pack("<4s5I", b"AGC1", 24, 32, len(records), 1, 0)
           + b"".join(struct.pack("<8I", *r) for r in records) + struct.pack("<I", 42))
    path.write_bytes(raw)
    inspect = json.loads(t.run([tool, "inspect", path, "--json"]))
    replay = json.loads(t.run([tool, "replay", path, "--json"]))
    assert inspect["inputs"] == inspect["count"] == 5 and replay["count"] == 4
    assert inspect["commands"][2]["args"][0] == replay["commands"][1]["args"][0] == 42
    assert replay["deviceExecution"] is False and replay["reasons"] == [0, 1, 0, 0, 10]
    assert inspect["commands"][-1] == replay["commands"][-1]
    assert "repeated pipeline" in t.run([tool, "replay", path], needle="opaque operation preserved")
    assert path.read_bytes() == raw
    for data in (b"", raw[:23], raw[:-1], raw+b"x", b"\x00"*(24+65536*36+1)):
        path.write_bytes(data)
        assert t.run([tool, "replay", path, "--json"], 1, "AGC1") == ""
    path.write_bytes(raw)


def wire(t, server, root, flags, cases):
    messages = [
        {"id": 0, "method": "initialize", "params": {
            "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "graph", "version": "1"}}},
        {"method": "notifications/initialized"},
        {"id": 1, "method": "tools/list"},
    ]
    for i, args in enumerate(cases):
        messages.append({"id": i+2, "method": "tools/call",
                         "params": {"name": "graphics_plan", "arguments": args}})
    stdin = "".join(json.dumps({"jsonrpc": "2.0", **msg}) + "\n" for msg in messages)
    output = t.run([sys.executable, "-B", server, "--compiler", t.args.compiler, "--root", root, *flags],
                   stdin=stdin)
    replies = list(map(json.loads, output.splitlines()))
    assert [r["id"] for r in replies] == list(range(len(cases)+2))
    return replies[1]["result"]["tools"], replies[2:]


def check_mcp(t, tool, expected):
    project = t.out / "mcp-project"
    project.mkdir(exist_ok=True)
    (project / "Jxz.toml").write_text("invalid manifest must not be read by graphics_plan")
    before = {p.name: p.read_bytes() for p in project.iterdir()}
    server = ROOT / "tools/mcp/aether_mcp.py"
    good = {**PACKED, "mode": "fused"}
    cases = [good, {"entry": "main.aeth"}, {"path": "scene.agc"}, {"mode": "replay"},
             {"mode": "f;echo"}, {"ops": True}, {"height": 0}, {"width": 16385}, {"budget": -1},
             {"cmd": "whoami"}, {"mode": "separate", **PACKED, "budget": 1}, good]
    tools, replies = wire(t, server, project, ["--graphics", tool], cases)
    assert [x["name"] for x in tools] == BASE + ["graphics_plan"]
    assert tools[-1]["annotations"] == {"readOnlyHint": True, "openWorldHint": False}
    assert tools[-1]["inputSchema"]["additionalProperties"] is False
    assert set(tools[-1]["inputSchema"]["properties"]) == set(PACKED) | {"mode", "budget"}
    assert tools[-1]["inputSchema"]["properties"]["ops"]["maximum"] == 8191
    for i, response in enumerate(replies):
        result = response["result"]
        assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
        if i in (0, len(cases)-1):
            assert not result["isError"] and result["structuredContent"] == expected
        else:
            assert result["isError"] and result["structuredContent"]["error"]

    # Recreate only the discovery layout, never a system installation.
    bundle = t.out / "bundle"
    adapter = bundle / "tools/mcp"
    adapter.mkdir(parents=True, exist_ok=True)
    for file in ("aether_mcp.py", "queries.py"):
        shutil.copy2(server.parent / file, adapter / file)
    (bundle / "manifest.json").write_text("{}")
    shutil.copy2(tool, bundle / ("aether-graphics.exe" if os.name == "nt" else "aether-graphics"))
    tools, replies = wire(t, adapter / server.name, project, [], [good])
    assert [x["name"] for x in tools] == BASE + ["graphics_plan"]
    assert replies[0]["result"]["structuredContent"] == expected
    tools, replies = wire(t, adapter / server.name, project, ["--no-graphics"], [good])
    assert [x["name"] for x in tools] == BASE and replies[0]["error"]["code"] == -32602
    assert before == {p.name: p.read_bytes() for p in project.iterdir()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    options(parser)
    args = parser.parse_args()
    t = Runner(args)
    plans = {}
    for backend in args.backends:
        tool = t.out / ("aether-graphics-" + backend + (".exe" if os.name == "nt" else ""))
        t.run([args.compiler, "build", "tools/graphics/main.aeth", "--sysroot", ROOT,
               "--backend", backend, "-O2", "-o", tool])
        plans[backend] = check_plan(t, tool)
        check_capture(t, tool)
        check_mcp(t, tool, plans[backend])
        print(backend, "graphics plan, AGC1 and MCP discovery, validation and isolation passed")
    assert all(v == next(iter(plans.values())) for v in plans.values())
    (t.out / "cli.json").write_text(json.dumps(plans, indent=2)+"\n")


if __name__ == "__main__":
    main()
