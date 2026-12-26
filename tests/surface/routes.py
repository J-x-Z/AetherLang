#!/usr/bin/env python3
"""Compile the same APR1 schema for fixed and dynamic hosts, then exercise both."""
import hashlib
import json
import os
from pathlib import Path
import platform
import sys

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent / "systems"))
from support import Check, ROOT, options


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def invalid_inputs(t, tool, schema, routes, work):
    text = routes.read_text()
    fixed = text.replace("policy dynamic", "policy fixed ring")
    cases = {
        "name": text.replace("transport surface", "transport unknown"),
        "empty": text[:text.index("route ring")],
        "fixed limit": fixed,
        "unknown path": text.replace("route unix", "route nowhere"),
        "invalid field": text.replace("commit buffer_id", "commit generation"),
        "duplicate": text + "resource commit buffer_id buffer_generation\n",
        "wrong feature": text.replace("peer 24 2", "peer 24 0"),
        "bad uses": text.replace("price 8", "price 0"),
        "negative": text.replace("ring 0", "ring -1"),
        "overflow": text.replace("ring 0 256 80", "ring 0 256 18446744073709551616"),
        "excess": text + ("route ring 0 256 0 1 1 1 1 1 1 1 1 1\n" * 31),
        "embedded NUL": text + "#\x00",
        "too large": text + "#" * 65536,
    }
    bad = work / "invalid.atr"
    target = work / "invalid out"
    for name, src in cases.items():
        bad.write_text(src)
        _ = t.run(tool, "generate", schema, bad, "--out", target, expect=1)
        error = t.logs[-1]["stderr"]
        assert "aether-transport:" in error and "invalid.atr:" in error and not target.exists(), name
        if name == "fixed limit":
            assert "commit at 1152 bytes" in error
    return len(cases)


def main():
    parser = options(__doc__)
    args = parser.parse_args()
    if os.name != "posix":
        parser.error("these integration tests use POSIX socketpairs and fork")
    t = Check(args)
    samples = (t.sdk / "examples") if t.sdk else ROOT / "examples/surface"
    schema = samples / "commit.ap"
    t.cc.append("-UNDEBUG")
    report = {"system": platform.system(), "architecture": platform.machine(), "backends": {}}
    native = []
    if not t.sdk:
        t.cc += ["-I", ROOT / "runtime/surface"]
        for unit in ("surface/transport", "surface/transport_posix", "surface/transport_apr",
                     "systems/protocol_io"):
            obj = t.out / (Path(unit).name + ".o")
            t.run(*t.cc, "-c", ROOT / "runtime" / (unit + ".c"), "-o", obj)
            native.append(obj)
    outputs = {}
    for backend in t.backends:
        folder = t.out / backend
        folder.mkdir()
        if t.sdk:
            protocol = t.sdk / "bin/aether-protocol"
            tool = t.sdk / "bin/aether-transport"
            libs = [t.sdk / "lib" / f"libaether_{n}.a" for n in ("transport", "protocol_io", "protocol")]
        else:
            protocol = t.build(ROOT / "tools/protocol/main.aeth", backend, "aether-protocol", obj=False)
            tool = t.build(ROOT / "tools/transport/main.aeth", backend, "aether-transport",
                           obj=False, flags=["-I", ROOT / "tools/protocol"])
            libs = native + [t.library("transport", "sys_transport", backend),
                             t.library("protocol", "sys_protocol", backend)]
        if sys.platform.startswith("linux"):
            libs.append("-lrt")
        result = {"tool_sha256": digest(tool)}
        assert t.run(tool, "--version").startswith("aether-transport 1")
        t.run(protocol, "generate", schema, "--out", folder / "schema")
        for fixed in (False, True):
            mode = "fixed" if fixed else "dynamic"
            policy = samples / ("routes-fixed.atr" if fixed else "routes.atr")
            package = folder / (mode + " package")
            summary = json.loads(t.run(tool, "check", schema, policy))
            assert summary["fixed"] == int(fixed) and summary["routes"] == 2
            assert json.loads(t.run(tool, "generate", schema, policy, "--out", package)) == summary
            assert digest(package / "protocol.h") == digest(folder / "schema/protocol.h")
            data = json.loads((package / "transport.json").read_text())
            assert data["policy"] == mode and data["wire"] == "APR1"
            commit = data["messages"][0]
            assert commit["minimum"]["path"] == "ring" and commit["maximum"]["path"] == "unix"
            assert commit["maximum"]["rejected"] == [32, 0]
            assert commit["resource"]["optional"] == 1 and commit["required"] == 2
            header = (package / "transport.h").read_text()
            if fixed:
                assert [m["selected"] for m in data["messages"]] == [1, 0, 0]
                assert "at_surface_rows_" not in header
            files = {p.name: digest(p) for p in package.iterdir()}
            assert outputs.setdefault(mode, files) == files
            t.run(tool, "generate", schema, policy, "--out", package, expect=1)
            assert files == {p.name: digest(p) for p in package.iterdir()}
            exe = folder / mode
            t.run(*t.cc, "-I", package, TESTS / "routes.c", *libs, "-o", exe)
            run = json.loads(t.run(exe, timeout=30))
            assert run["fixed"] == int(fixed) and run["frame_preserved"] and run["revoked"]
            result[mode] = run
            if not fixed:
                demo = folder / "cross-process"
                t.run(*t.cc, "-I", package, samples / "routes.c", *libs, "-o", demo)
                sample = json.loads(t.run(demo, timeout=30))
                assert sample["paths"] == ["ring", "unix"] and sample["identical"]
                result["cross_process"] = sample
                result["invalid_inputs"] = invalid_inputs(t, tool, schema, policy, folder)
        report["backends"][backend] = result
    report["generated_sha256"] = outputs
    t.save("routes", report)


if __name__ == "__main__":
    main()
