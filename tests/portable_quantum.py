#!/usr/bin/env python3
"""Run the Windows or Linux arm64 observation kit built by quantum_scale_cross.py."""

import argparse
import hashlib
import json
import os
import platform
from pathlib import Path
import subprocess
import tempfile

from quantum_observe import verify
from quantum_scale import MIB, allowance, headroom


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--backends", nargs="+", choices=["c", "llvm"], default=["c", "llvm"])
    parser.add_argument("--vendor", help="require Vulkan on this PCI vendor in hexadecimal, e.g. 10de")
    args = parser.parse_args()
    windows = os.name == "nt"
    if not windows and (platform.system(), platform.machine()) != ("Linux", "aarch64"):
        parser.error("requires Windows x64 or Linux arm64")
    if not __debug__:
        parser.error("requires enabled assertions")
    suffix = ".exe" if windows else ""
    provider = "vulkan.dll" if windows else "vulkan.so"
    root = args.dir.resolve()
    env = dict(os.environ)
    vendor = args.vendor
    if vendor:
        if not 0 < int(vendor, 16) <= 65535:
            parser.error("invalid PCI vendor")
        env["AETHER_VK_VENDOR"] = vendor
    for entry in (root / "SHA256SUMS").read_text().splitlines():
        digest, name = entry.split("  ", 1)
        file = (root / name).resolve()
        assert file.is_relative_to(root) and hashlib.sha256(file.read_bytes()).hexdigest() == digest, name
    rows = json.loads((root / "two_spin.json").read_text())["bindings"]
    assets = root / "runtime/device"
    mode = "vulkan" if vendor else "cpu"
    evidence = root / f"results-{vendor or 'cpu'}.json"
    report = []

    with tempfile.TemporaryDirectory(dir=root) as scratch:
        for backend in args.backends:

            def run(name, *argv, data=None, rc=0, backend=backend):
                if vendor and allowance(*headroom(), 512 * MIB) < 512 * MIB:
                    raise RuntimeError("insufficient physical memory for 22q checks")
                exe = root / f"{name}-{backend}{suffix}"
                result = subprocess.run(
                    [exe, *map(str, argv)], cwd=scratch, input=data, env=env, check=False, capture_output=True, timeout=180
                )
                report.append(
                    dict(
                        program=exe.name,
                        code=result.returncode,
                        stdout=result.stdout.decode("utf-8", "replace"),
                        stderr=result.stderr.decode("utf-8", "replace"),
                    )
                )
                evidence.write_text(json.dumps(report, indent=2), encoding="utf-8")
                assert result.returncode == rc, report[-1]
                return result.stdout

            if not vendor:
                if windows:
                    run("win_fd")
                run("json_roundtrip")
                doc = b'{"shots":3,"mask":1,"counts":[2,1]}'
                assert json.loads(run("shot_parity", data=doc)) == 1 / 3
                assert run("shot_parity", data=doc + b"\x1a", rc=1) == b""
                assert run("vqobserve", "cpu", root / "two_spin.aqi", "missing.json", rc=1) == b""
                assert "file or stream error" in report[-1]["stderr"]

            result = json.loads(run("vqobserve", mode, root / "two_spin.aqi", root / "two_spin.json"))
            verify(result, rows, [0.1, 0.3, 0.125], True, mode, 2)
            name = result["device"]
            if vendor:
                assert name != "CPU"
                raw = run(
                    "observe",
                    assets / provider,
                    assets / "vqpu-vulkan.adk",
                    "vulkan",
                    assets / "pauli-vulkan.adk",
                    "wide",
                )
                assert b"q=22 terms=8 submits=1 passes=2 read=36" in raw
                assert b"replay q=22 runs=11 submits=22 read=108 matrices=10" in raw
                assert b"retained=0" in raw
                print(next(line for line in raw.decode().splitlines() if line.startswith("observe q=22")))

            shots = run(
                "vqsample",
                "--json",
                mode if vendor else "blocks",
                root / "bell_service.aqi",
                4096,
                731,
                6,
                7,
                1,
            )
            hist = json.loads(shots)
            assert hist["retained"] == 0 and hist["device"] == name
            counts = hist["counts"]
            assert len(counts) == 4 and counts[1:3] == [0, 0] and sum(counts) == 4096
            assert abs(counts[0] / 4096 - 0.5) < 0.05
            if vendor:
                ref = run("vqsample", "--json", "blocks", root / "bell_service.aqi", 4096, 731, 6, 7, 1)
                assert counts == json.loads(ref)["counts"]
            banks = (root / "four_banks.aqi", 1021, 4294967280, 255)
            ref = json.loads(run("vqsample", "--json", "blocks", *banks))
            assert len(ref["counts"]) == 256 and sum(ref["counts"]) == 1021 and ref["retained"] == 0
            if vendor:
                cond = (root / "conditional.aqi", 33, 4294967280, 2147483655)
                branch = json.loads(run("vqsample", "--json", "vulkan-branch", *cond))
                assert branch["counts"] == [5, 0, 0, 3, 3, 0, 0, 5, 7, 3, 0, 0, 3, 4, 0, 0]
                assert (branch["forks"], branch["components"], branch["retained"]) == (5, 3, 0)
                shared = json.loads(run("vqsample", "--json", "vulkan-shared", *banks))
                assert shared["counts"] == ref["counts"] and shared["device"] == name
                assert (shared["widest"], shared["components"], shared["retained"]) == (8, 4, 0)

            assert json.loads(run("shot_parity", data=shots)) == 1
            noise = json.loads(
                run(
                    "vqsample",
                    "--json",
                    "vulkan-parity" if vendor else "parity",
                    root / "noisy_clifford.aqi",
                    257,
                    4294967295,
                    7,
                    0.25,
                )
            )
            assert noise["device"] == name and noise["retained"] == 0
            assert sum(noise["counts"]) == 257 and noise["events"] > 0
            print("PASS", backend, name, "rows", len(rows), "submits", result["submits"], "retained=0")


if __name__ == "__main__":
    main()
