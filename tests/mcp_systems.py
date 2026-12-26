#!/usr/bin/env python3
"""Exercise the opt-in Systems SDK queries over MCP stdio without a running VM."""
import argparse
import json
import os
from pathlib import Path
import struct
import subprocess
import sys

from mcp_protocol import READY, hello, request

ROOT = Path(__file__).resolve().parents[1]
SYSTEMS = ["vdevice_check", "protocol_check", "profile_analyze", "profile_select"]


def fixtures(root):
    samples = ROOT / "examples/systems"
    # Two equal MMIO reads 100 ns apart and one synthetic verified recipe.
    records = b"".join(struct.pack("<4Q4I", ts, 42, 7, 0, 3, 1, 0, 0) for ts in (100, 200))
    stats = struct.pack("<16Q6Q4I", 0, 0, 0, 2, *([0]*12), 2, 0, 0, 2, 1, 77, 3, 1, 2, 0)
    capture = struct.pack("<4sI", b"AVP1", 200+len(records)) + stats + records
    policy = struct.pack("<12Q8I", 77, 0, 1, *([0]*9), 1, 1, 3, 0, 2, 8, 1, 1)
    row = struct.pack("<10IQ2I6Q2I10Q", 9, 2, 1, 0, 0, 4, 2, 0, 0, 1, 77, 3, 2,
                      100, 10000, 100, 150, 500, 1000, 17, 0, 2000, *([0]*9))
    trials = struct.pack("<4sIII", b"AVT1", 336, 1, 0) + policy + row
    files = {"console 1.json": (samples / "devices/console.json").read_bytes(),
             "guest.ap": (samples / "protocol/guest.ap").read_bytes(),
             "test.avp": capture, "test.avt": trials, "bad.json": b"{", "bad.ap": b"?",
             "bad.avp": capture[:-1], "large.ap": b" " * 262145,
             "Jxz.toml": b"invalid manifest, not needed by Systems queries"}
    for name, data in files.items():
        (root / name).write_bytes(data)


def wire(command, cases):
    frames = [hello(), READY, request("tools/list", 2)]
    frames.extend(request("tools/call", i, name=name, arguments=args)
                  for i, (name, args) in enumerate(cases, 3))
    data = "".join(json.dumps(f) + "\n" for f in frames)
    process = subprocess.run(command, input=data, text=True, stdout=subprocess.PIPE, timeout=30, check=True)
    replies = [json.loads(line) for line in process.stdout.splitlines()]
    assert [m["id"] for m in replies] == list(range(1, len(cases)+3))
    tools = replies[1]["result"]["tools"]
    return {t["name"]: t for t in tools}, replies[2:]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sdk", type=Path, required=True)
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--compiler", default="aethc-native")
    p.add_argument("--server", type=Path, default=ROOT / "tools/mcp/aether_mcp.py")
    args = p.parse_args()
    if not __debug__:
        p.error("run without -O")
    work = args.work_dir.resolve()
    root = work / "project"
    root.mkdir(parents=True)
    fixtures(root)
    dev, proto, analyze, select = SYSTEMS
    valid = [(dev, {"file": "console 1.json"}), (proto, {"file": "guest.ap"}),
             (analyze, {"file": "test.avp"}), (analyze, {"file": "test.avp", "windowNs": 99}),
             (select, {"file": "test.avt", "goal": "balanced"}),
             (select, {"file": "test.avt", "goal": "headless", "basis": "meter"})]
    invalid = [(dev, {}), (dev, {"file": "bad.json"}), (proto, {"file": "bad.ap"}),
               (proto, {"file": "large.ap"}), (dev, {"file": "guest.ap"}),
               (proto, {"file": str(root / "guest.ap")}), (proto, {"file": "../guest.ap"}),
               (proto, {"file": "guest.ap", "out": "code"}), (analyze, {"file": "bad.avp"}),
               (analyze, {"file": "test.avp", "windowNs": False}),
               (analyze, {"file": "test.avp", "windowNs": 10**18}),
               (select, {"file": "test.avt", "goal": "--help"}),
               (select, {"file": "test.avt", "goal": "balanced", "basis": "auto"})]
    (work / "guest.ap").write_bytes((root / "guest.ap").read_bytes())
    if os.name != "nt":
        (root / "outside.ap").symlink_to(work / "guest.ap")
        invalid.append((proto, {"file": "outside.ap"}))
    before = {f.name: f.read_bytes() for f in root.iterdir()}
    cmd = [sys.executable, "-B", args.server, "--compiler", args.compiler, "--root", root, "--no-graphics"]
    base, denied = wire(cmd, valid[:1])
    assert len(base) == 4 and denied[0]["error"]["code"] == -32602
    cases = valid + invalid + valid[:1]
    tools, replies = wire([*cmd, "--systems-sdk", args.sdk.resolve(strict=True)], cases)
    assert list(tools) == list(base) + SYSTEMS
    for name in SYSTEMS:
        assert tools[name]["annotations"] == {"readOnlyHint": True, "openWorldHint": False}
        assert tools[name]["inputSchema"]["additionalProperties"] is False
    assert "fixture_nj_per_job" in tools[select]["outputSchema"]["oneOf"][0]["properties"]
    success = []
    for i, ((name, _), reply) in enumerate(zip(cases, replies)):
        payload = reply["result"]
        result = payload["structuredContent"]
        assert json.loads(payload["content"][0]["text"]) == result
        if len(valid) <= i < len(valid) + len(invalid):
            assert payload["isError"] and result["error"] and str(root) not in result["error"]
        else:
            assert not payload["isError"], result
            assert set(tools[name]["outputSchema"]["oneOf"][0]["required"]) <= set(result)
            success.append(result)
    device, protocol, trace, short, model, fixture, again = success
    assert device == again and device["name"] == "console" and device["registers"] == 12
    assert protocol["protocol"] == "guest" and protocol["messages"] == 10
    assert trace["origin"] == "synthetic" and trace["repeats"] == 1 and short["repeats"] == 0
    assert model["id"] == 9 and model["basis"] == "model" and model["model_points_per_job"] == 20
    assert fixture["basis"] == "synthetic-nj" and fixture["fixture_nj_per_job"] == 10
    assert fixture["meter_nj_per_job"] is None and fixture["model_points_per_job"] is None
    assert before == {f.name: f.read_bytes() for f in root.iterdir()}
    print(json.dumps(dict(tools=SYSTEMS, successful=len(success), rejected=len(invalid), unchanged=True)))


if __name__ == "__main__":
    main()
