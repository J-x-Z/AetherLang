#!/usr/bin/env python3
"""ADL1 correctness and in-memory workload measurements. No network or VM."""
import argparse
import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from sdk_build import tool_argv

TESTS = ROOT / "tests/surface"
NATIVE = ROOT / "runtime/surface"


def run(*args, timeout=120):
    result = subprocess.run(list(map(str, args)), text=True, capture_output=True, timeout=timeout)
    if result.returncode:
        raise SystemExit(f"{Path(args[0]).name} returned {result.returncode}\n{result.stderr[-3000:]}")
    return result.stdout


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def distribution(values):
    ordered = sorted(values)
    return {f"p{p}": ordered[math.ceil(len(values)*p/100)-1] for p in (50, 95, 99)}


def summarize(rows):
    first = rows[0]
    total = lambda name: sum(r[name] for r in rows)
    report = {k: first[k] for k in ("scene", "width", "height", "scale", "windows", "mbps")}
    report["samples"] = len(rows)
    for i, row in enumerate(rows, 1):
        assert row["trial"] == i
        assert row["total_ns"] == row["encode_ns"] + row["decode_ns"] + row["finish_ns"]
        assert row["full_bytes"] == row["width"]*row["height"]*4
        assert row["fulls"]+row["patches"]+row["repeats"]+row["refs"] == row["windows"]
        assert row["wire_bytes"] <= row["raw_bytes"] + 112*row["windows"]
        assert row["lz4"]+row["zstd"] <= row["attempts"] <= row["windows"]
        assert row["peak_rss"] <= 512*1024**2
    for k in ("encode_ns", "decode_ns", "finish_ns", "total_ns", "cpu_ns", "raw_memcpy_ns",
              "wire_bytes", "copied_bytes", "copies", "compared_bytes", "rects"):
        report[k] = distribution([r[k] for r in rows])
    report["totals"] = {k: total(k) for k in (
        "fulls", "patches", "repeats", "refs", "scrolls", "lz4", "zstd", "attempts",
        "full_bytes", "raw_bytes", "wire_bytes", "copied_bytes", "copies", "restart")}
    report["wire_over_full"] = round(total("wire_bytes") / total("full_bytes"), 9)
    report["projected_mbps_at_60fps"] = round(total("wire_bytes") * 8*60/len(rows)/1e6, 6)
    report["context_bytes"] = first["context_bytes"]
    report["peak_rss"] = max(r["peak_rss"] for r in rows)
    report["interrupt_wakeups"] = (total("interrupt_wakeups")
                                   if all(r["interrupt_wakeups"] >= 0 for r in rows) else None)
    return report


def benchmark(binary, args, out):
    cases = [(size, scale, scene, args.samples) for size in range(3)
             for scale in (1, 2) for scene in range(10)]
    if args.soak:
        cases.append((0, 2, 10, args.soak))
    records = []
    samples = out / "samples.csv"
    with samples.open("x", encoding="utf-8") as csvfile:
        for size, scale, scene, n in cases:
            # Bound allocator retention and isolate ru_maxrss per case.
            start = time.monotonic_ns()
            data = run(binary, size, scale, scene, n, timeout=600)
            elapsed = time.monotonic_ns() - start
            csvfile.write(data if not records else data.split("\n", 1)[1])
            rows = [{k: v if k == "scene" else int(v) for k, v in row.items()}
                    for row in csv.DictReader(io.StringIO(data))]
            assert len(rows) == n
            group = summarize(rows)
            group["case_wall_ns"] = elapsed
            records.append(group)
    return {
        "input": "synthetic physical u32 frames, one process per case, one warmup per window",
        "measured": "local encode, decode and TX ACK, summed across serial windows. Pixel-checked every frame",
        "excluded": "generation, comparison oracle, restart allocation, link, presentation and GPU",
        "raw_memcpy_ns": "one local full copy, alternating before/after the codec; no protocol",
        "cpu_ns": "process CPU around encode/decode/ACK including timer reads; coarse for short calls",
        "interrupt_wakeups": "Darwin process interrupt wakeups across complete sample including fixture, null if unavailable",
        "copied_bytes": "explicit pixel memcpy/memmove for TX including ACK plus RX; excludes codec internals",
        "compared_bytes": "nominal comparison span including early exits, not hardware traffic",
        "peak_rss": "per-process high-water bytes including test inputs, baseline, warmup and codec workspaces",
        "projection": "wire bytes at hypothetical 60 fps only, no network benchmark",
        "percentiles": "nearest rank per case; p99 equals max below 100 samples",
        "samples_sha256": digest(samples), "trials": sum(r["samples"] for r in records),
        "peak_rss": max(r["peak_rss"] for r in records), "cases": records,
    }


def compile_test(cc, source, archive, libs, out):
    run(*cc, source, archive, *libs, "-o", out)
    return run(out).strip()


def metal_test(cc, archive, libs, sdk, out):
    shader = out / "delta.metal"
    kernel = ROOT / "examples/surface/delta_gpu.aeth"
    run(sdk / "bin/devicec", "metal", kernel, shader)
    binary = out / "delta-metal"
    run(*cc, "-I", sdk / "include", TESTS / "delta_metal.c", archive, *libs,
        sdk / "lib/libaether_graphics.a", "-framework", "Metal", "-framework", "Foundation",
        "-framework", "IOSurface", "-o", binary)
    report = json.loads(run(binary, shader))
    report["kernel_sha256"] = digest(kernel)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--compiler", type=Path)
    src.add_argument("--sdk", type=Path)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--codecs", choices=["none", "lz4", "zstd", "both"], default="none")
    parser.add_argument("--codec-include", type=Path)
    parser.add_argument("--codec-lib", type=Path)
    parser.add_argument("--metal-sdk", type=Path, help="optional Graphics SDK with bin/devicec")
    parser.add_argument("--samples", type=int, default=31)
    parser.add_argument("--soak", type=int, default=4096)
    parser.add_argument("--quick", action="store_true", help="omit workload measurements")
    args = parser.parse_args()
    if not (1 <= args.samples <= 1000 and 0 <= args.soak <= 65536):
        parser.error("expected --samples 1..1000 and --soak 0..65536")
    if args.metal_sdk and platform.system() != "Darwin":
        parser.error("--metal-sdk requires a macOS host")
    out = args.work_dir.resolve()
    out.mkdir(exist_ok=True, parents=True)
    if any(out.iterdir()):
        parser.error("work directory must be empty")
    inc = args.sdk.resolve() / "include" if args.sdk else NATIVE
    cc = [*tool_argv(os.environ.get("CC") or "cc"), "-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", inc]
    flags, libs = [], []
    if args.codec_include:
        flags.extend(["-I", args.codec_include.resolve()])
    if args.codec_lib:
        libs.extend(["-L", args.codec_lib.resolve()])
    for name in ("lz4", "zstd"):
        if args.codecs in ("both", name):
            flags.append("-DADELTA_WITH_" + name.upper())
            libs.append("-l" + name)
    archives = {}
    if args.sdk:
        archives["sdk"] = args.sdk.resolve() / "lib/libaether_delta.a"
    else:
        run(*cc, *flags, "-c", NATIVE / "delta_codec.c", "-o", out / "codec.o")
        for backend in ("llvm", "c"):
            obj = out / f"delta-{backend}.o"
            run(args.compiler.resolve(), "build", ROOT / "stdlib/gfx_delta.aeth", "--sysroot", ROOT,
                "--backend", backend, "-O2", "--emit-obj", "-o", obj)
            archive = out / f"libaether_delta-{backend}.a"
            run("ar", "rcs", archive, obj, out / "codec.o")
            archives[backend] = archive
    report = {"abi": 1, "host": platform.system(), "arch": platform.machine(),
              "header_sha256": digest(inc / "adelta.h"), "requested_codecs": args.codecs,
              "checks": {}, "unmeasured": ["physical mobile device", "network transport", "hardware video encoder"]}
    for backend, archive in archives.items():
        check = compile_test(cc, TESTS / "delta.c", archive, libs, out / f"check-{backend}")
        example = compile_test(cc, ROOT / "examples/surface/delta.c", archive, libs, out / f"example-{backend}")
        expected = {"none": 9, "lz4": 11, "zstd": 13, "both": 15}[args.codecs]
        accepted = (expected, expected | 16) if args.sdk else (expected | 16,)
        assert check in {f"abi=1 caps={caps} random_frames=512 verified=1" for caps in accepted}
        assert example.splitlines() == ["mode=1 bytes=8304", "mode=2 bytes=132", "mode=3 bytes=112"]
        report["checks"][backend] = {"verification": check, "example": example.splitlines(),
                                     "library_sha256": digest(archive)}
    backend = next(iter(archives))
    archive = archives[backend]
    if args.metal_sdk:
        report["metal"] = metal_test(cc, archive, libs, args.metal_sdk.resolve(), out)
    else:
        report["unmeasured"].append("Metal GPU")
    if not args.quick:
        binary = out / "bench"
        run(*cc, TESTS / "delta_bench.c", archive, *libs, "-o", binary)
        report["benchmark"] = {"backend": backend, **benchmark(binary, args, out)}
    path = out / "delta.json"
    path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{path}  samples={report.get('benchmark', {}).get('trials', 0)}")


if __name__ == "__main__":
    main()
