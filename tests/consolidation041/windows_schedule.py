#!/usr/bin/env python3
"""One native Windows GPU, pinned Vulkan FP32, one initial run and three warm runs.

Copy tests/schedule/circuit.aeth beside this file when running outside the tree.
Use the unpacked Windows kit root and a native GNU-style Clang executable.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


PROGRAM = "8e07d28084108ef4bd24aadf987c55a803a6c6e8c3d1990032cdcb69204177a6"
GENERATE = ["22", "48", "1", "8", "deep.aqi"]
BENCH = ("bench vulkan deep.aqi fp32 --repeat 3 --scope cold --prefer latency "
         "--work fresh --batch 1 --shots 0 --seed 731").split()
# sv_upload sends four header words, eleven per gate and 1024 group counters.
# State output returns all complex amplitudes. Each launch initializes then runs 48 gates.
TRANSFER = dict(bytes_up=4 * (4 + 11 * 48 + 1024), bytes_down=8 << 22, compute_submits=1, passes=49)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check(obj, **expected):
    for key, value in expected.items():
        if type(obj.get(key)) is not type(value) or obj[key] != value:
            raise ValueError(f"{key}: expected {value!r}, got {obj.get(key)!r}")


def verify(raw, vendor, runtime, readback):
    check(raw, schema="aether.schedule/1", status="ok", stage="complete", error=0,
          requested="vulkan", selected="vulkan", fallback=False, reason="pinned",
          scope="with_setup", preference="latency", seed=731, output="state",
          program_sha256=PROGRAM, runtime_sha256=runtime, warm_repetitions=3)
    gpu, = [c for c in raw["candidates"] if c["engine"] == "vulkan"]
    check(gpu, reason="eligible", provider_status=0)
    pci = gpu["device_id"] >> 32
    if pci != int(vendor, 16) or not gpu["device"] or not gpu["signature"]:
        raise ValueError(f"unexpected Vulkan GPU: {pci:04x} {gpu['device']!r}")
    for key, limit in (("norm_error", 1e-5), ("max_cpu_delta", 2e-6)):
        if type(raw[key]) not in (float, int) or not 0 <= raw[key] <= limit:
            raise ValueError(f"{key} outside [0, {limit}]")
    rows = raw["samples"]
    if len(rows) != 4:
        raise ValueError("expected one initial sample and three warm samples")
    # The 1 MiB readback windows each own one copy command submission.
    # Do not infer the expected path from the observations being tested.
    staged = TRANSFER["bytes_down"] if readback == "staged" else 0
    copies = staged // (1 << 20)
    transfer = dict(TRANSFER, transfer_bytes=staged, transfer_submits=copies, submits=1 + copies)
    for row in rows:
        check(row, **transfer)
        if type(row["total_ns"]) is not int or row["total_ns"] <= 0:
            raise ValueError("invalid sample duration")
    warm = sorted(row["total_ns"] for row in rows[1:])
    profile = raw["profile"]
    check(profile, engine=3, algorithm=1, precision=32, qubits=22, gates=48,
          rotations=24, controlled=16, batch=1, shots=0, readout=0, resident=0,
          signature=gpu["signature"], setup_ns=gpu["init_ns"] + raw["pipeline_ns"],
          first_ns=rows[0]["total_ns"], p50_ns=warm[1], p95_ns=warm[2])
    check(raw, cold_ns=profile["first_ns"] + profile["setup_ns"])
    return dict(device=gpu["device"], device_id=gpu["device_id"], driver=gpu["driver"],
                device_available_bytes=gpu["device_available_bytes"],
                selected=raw["selected"], fallback=raw["fallback"], profile=profile,
                norm_error=raw["norm_error"], max_cpu_delta=raw["max_cpu_delta"],
                cold_ns=raw["cold_ns"], cold_including_selection_ns=raw["cold_including_selection_ns"],
                queue_peak_bytes=raw["queue_peak_bytes"], samples=len(rows), per_sample=transfer)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("kit", "cc", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--vendor", required=True, type=lambda s: int(s, 16), help="nonzero PCI vendor in hex")
    parser.add_argument("--readback", choices=("staged", "mapped"), required=True)
    args = parser.parse_args()
    if not 0 < args.vendor <= 0xffff:
        parser.error("expected a nonzero 16-bit PCI vendor")
    args.vendor = format(args.vendor, "04x")
    kit, cc, out = args.kit.resolve(), args.cc.resolve(), args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    report = dict(status="failed", stage="preflight", vendor=args.vendor, readback=args.readback,
                  heap_requested=os.environ.get("AETHER_VK_HEAP") or "default",
                  generate=GENERATE, bench=BENCH, exit_codes={})
    env = dict(os.environ, CC=str(cc), AETHER_PATH=str(kit / "stdlib"), AETHER_VK_VENDOR=args.vendor,
               TMP=str(out), TEMP=str(out), TMPDIR=str(out), PATH=str(cc.parent) + os.pathsep + os.environ["PATH"])
    for key in ("AETHER_VK_DEVICE", "AETHER_VK_INDEX"):
        env.pop(key, None)

    def run(stage, exe, *argv, expected=0):
        report["stage"] = stage
        stdout = out / ("bench.json" if stage == "bench" else stage + ".stdout")
        with stdout.open("wb") as data, (out / (stage + ".stderr")).open("wb") as err:
            code = subprocess.run([exe, *argv], cwd=out, env=env, stdout=data, stderr=err,
                                  timeout=300).returncode
        report["exit_codes"][stage] = code
        if code != expected:
            raise RuntimeError(f"{stage} returned {code}, expected {expected}")

    try:
        if sys.platform != "win32" or not cc.is_file():
            raise ValueError("requires native Windows and --cc pointing to a Clang executable")
        here = Path(__file__).resolve().parent
        source = here / "circuit.aeth"
        if not source.is_file():
            source = here.parent / "schedule" / "circuit.aeth"
        scheduler = kit / "aether-schedule.exe"
        provider = kit / "runtime/device/vulkan.dll"
        report.update(source_sha256=digest(source), runtime_sha256=digest(scheduler),
                      provider_sha256=digest(provider))
        if (kit / "manifest.json").is_file():
            manifest = json.loads((kit / "manifest.json").read_bytes())
            report.update(version=manifest.get("version"), source_commit=manifest.get("source_commit"))
            pins = {entry["name"]: entry["sha256"] for entry in manifest["files"]}
            check(pins, **{"aether-schedule.exe": report["runtime_sha256"],
                           "runtime/device/vulkan.dll": report["provider_sha256"]})
        generator = out / "generate.exe"
        run("compile", kit / "aethc.exe", "build", source, "--sysroot", kit, "--cc", cc,
            "--backend", "llvm", "-O2", "-l", "bcrypt", "-l", "shell32", "-o", generator)
        run("generate", generator, *GENERATE)
        report["program_sha256"] = digest(out / GENERATE[-1])
        check(report, program_sha256=PROGRAM)
        run("bench", scheduler, *BENCH)
        report["stage"] = "verify"
        raw = json.loads((out / "bench.json").read_bytes())
        report.update(verify(raw, args.vendor, report["runtime_sha256"], args.readback))
        run("cache", scheduler, "cache", "costs.json", "bench.json")
        cost = json.loads((out / "costs.json").read_bytes())
        check(cost, schema="aether.cost/1", points=[raw["profile"]])
        original = digest(out / "costs.json")
        invalid = out / "invalid.json"
        for key, value in (("transfer_bytes", 4), ("transfer_submits", 1), ("compute_submits", 2),
                           ("bytes_down", TRANSFER["bytes_down"] + 4), ("bytes_up", 0)):
            corrupt = dict(raw, samples=raw["samples"].copy())
            corrupt["samples"][1] = dict(corrupt["samples"][1], **{key: value})
            invalid.write_text(json.dumps(corrupt), encoding="utf-8")
            stage = "reject_" + key
            run(stage, scheduler, "cache", "costs.json", "invalid.json", expected=2)
            check(json.loads((out / (stage + ".stdout")).read_bytes()), status="error", stage="cache")
            if digest(out / "costs.json") != original:
                raise ValueError("invalid measurement replaced the cost table")
        report.update(status="ok", stage="complete")
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        report["error"] = str(exc)
    finally:
        summary = out / "summary.json"
        summary.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(summary)
    return int(report["status"] != "ok")


if __name__ == "__main__":
    sys.exit(main())
