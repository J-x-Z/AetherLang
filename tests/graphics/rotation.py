#!/usr/bin/env python3
"""Run the real headless Metal replay. Both payload budgets use the same work."""
import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
GFX = ROOT / "runtime/graphics"
EX = ROOT / "examples/graphics"
KERNEL = ROOT / "runtime/device/gfx_image.aeth"
MIB = 1 << 20


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def dist(samples):
    data = sorted(samples)
    if not data:
        return {"samples": 0}
    return dict(samples=len(data), **{f"p{p}": data[math.ceil(len(data) * p / 100) - 1]
                                    for p in (50, 95, 99)})


def summarize(r, trace, mb, frames):
    with trace.open(newline="") as stream:
        rows = [{key: int(value) for key, value in row.items()} for row in csv.DictReader(stream)]
    rotations = (frames - 1) // 493
    peak = 51412992 + (8 * MIB if mb == 58 else 0)
    stalls = rotations if mb == 50 else 0
    expected = dict(frames=frames, submissions=frames, completions=frames, rotations=rotations,
                    verified_pixels=8294400, input_batches=frames, input_events=2 * frames,
                    pool_peak=peak, pool_peak_end=peak, pool_allocations=11 + rotations,
                    pool_reclaimed=11 + rotations, dispatches=frames + 1 + rotations,
                    physical_payload_bytes=mb * MIB, window_bytes=64 * MIB, allocations=1,
                    pool_stalls=stalls, stalls=stalls, overlaps=rotations - stalls, peak_unacknowledged=3,
                    host_payload_copy_bytes=0, host_payload_copies=0, failures=0)
    for key, value in expected.items():
        require(r[key] == value, f"{trace} {key}: {r[key]} != {value}")
    require(len(rows) == frames and r["pace_blocked"] and r["parameter_bytes"] == 128 * r["dispatches"]
            and r["metadata_bytes"] == 32 * r["dispatches"], "event totals")
    require(r["gpu_ns"] == sum(v["gpu_ns"] for v in rows) and
            r["queue_ns"] == sum(v["queue_ns"] for v in rows), "device timing")
    for i, v in enumerate(rows, 1):
        gen, age = divmod(i - 1, 493)
        overlap = mb == 58 and gen and age < 3
        request = -4 if mb == 50 and gen and not age else 0
        offset = 51412992 if mb == 58 and gen % 2 else 9502720
        y = 0 if i % 2 else i * 37 % 1017
        require([v[k] for k in "frame target y rows request offset used dispatches".split()]
                == [i, ((i - 1) // 2) % 4, y, 1080 if i % 2 else 64, request, offset,
                    51412992 + (8 * MIB if overlap else 0), 1 + int(not age)], f"frame {i} layout")
        require(v["input_ns"] <= v["start_ns"] <= v["enqueue_ns"] <= v["callback_ns"] <= v["ack_ns"]
                and v["enqueue_ns"] <= v["return_ns"] <= v["ack_ns"], f"frame {i} clock")
        if i > 1:
            require(v["ack_ns"] >= rows[i - 2]["ack_ns"], "non-contiguous reclamation")
    timing = {key: dist(v[key] for v in rows) for key in ("cpu_ns", "elapsed_ns", "queue_ns")}
    timing["gpu_ns"] = dist(v["gpu_ns"] for v in rows if v["gpu_ns"])
    timing["missing_gpu_timestamps"] = sum(not v["gpu_ns"] for v in rows)
    for name, start, end in (("input_to_callback", "input", "callback"), ("input_to_poll", "input", "start"),
                             ("callback_to_ack", "callback", "ack"), ("encode_submit", "start", "return")):
        timing[name + "_ns"] = dist(v[end + "_ns"] - v[start + "_ns"] for v in rows)
    # A contiguous ACK interval includes coalesced events. It is not display scanout.
    timing["ack_interval_ns"] = dist(b["ack_ns"] - a["ack_ns"] for a, b in zip(rows, rows[1:]))
    for count, label in ((64, "damage"), (1080, "full")):
        timing[label + "_gpu_ns"] = dist(v["gpu_ns"] for v in rows if v["rows"] == count
                                         and v["dispatches"] == 1 and v["gpu_ns"])
    return dict(r, timing=timing, frame494=rows[493], trace=trace.name, trace_sha256=sha(trace),
                headless_frames_per_s=frames * 1e9 / r["wall_ns"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", default=os.environ.get("AETHC", "aethc-native"))
    parser.add_argument("--devicec", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--frames", type=int, default=3000)
    args = parser.parse_args()
    if sys.platform != "darwin" or not 494 <= args.frames <= 100000:
        parser.error("requires macOS Metal and 494..100000 frames")
    out = args.work_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        parser.error("use an empty or new directory")
    tmp = out / "tmp"
    tmp.mkdir()
    env = dict(os.environ, TMPDIR=str(tmp), CLANG_MODULE_CACHE_PATH=str(tmp / "modules"))
    compiler = Path(shutil.which(args.compiler) or args.compiler).resolve()
    devicec = args.devicec.resolve()

    def run(*argv):
        p = subprocess.run(argv, text=True, cwd=out, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=180)
        with (out / "run.jsonl").open("a", encoding="utf-8") as stream:
            print(json.dumps(dict(argv=list(map(str, argv)), status=p.returncode,
                                  stdout=p.stdout, stderr=p.stderr)), file=stream)
        if p.returncode:
            raise SystemExit(f"{argv[0]} returned {p.returncode}\n{p.stderr}\n{p.stdout}")
        return p.stdout.strip()

    msl = out / "gfx_image.metal"
    manifest = json.loads(run(devicec, "metal", KERNEL, msl))
    require(manifest["buffers"] == 4 and manifest["lanes"] == 64, "image kernel interface")
    obj, metal, binary = out / "pool.o", out / "metal.o", out / "rotation"
    run(compiler, "build", EX / "pool.aeth", "--sysroot", ROOT, "--backend", "llvm",
        "-O2", "--emit-obj", "-o", obj)
    cc = ["clang", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-I", GFX]
    run(*cc, "-fobjc-arc", "-fblocks", "-c", GFX / "metal.m", "-o", metal)
    run(*cc, EX / "rotation.c", obj, metal, "-framework", "Metal", "-framework", "Foundation", "-o", binary)
    src = [ROOT / "stdlib/gfx_pool.aeth", ROOT / "stdlib/gfx_pacing.aeth", GFX / "gfx_pool.h",
           GFX / "gfx_metal.h", GFX / "metal.m", EX / "pool.aeth", EX / "rotation.c", KERNEL,
           Path(__file__).resolve()]
    report = dict(host=platform.platform(), compiler=run(compiler, "--version"), cc=run("clang", "--version"),
                  compiler_sha256=sha(compiler), devicec_sha256=sha(devicec), msl_sha256=sha(msl),
                  sources={str(p.relative_to(ROOT)): sha(p) for p in src}, kernel=manifest, runs=[],
                  workload="headless Metal, 1920x1080 alternating full and 64 rows, two logical windows, "
                           "one ordered command queue, synthetic input, no screen or VM")
    for mb in (50, 58):
        trace = out / f"metal-{mb}.csv"
        summary = json.loads(run(binary, msl, str(mb), str(args.frames), trace))
        report["runs"].append(summarize(summary, trace, mb, args.frames))
    require(report["runs"][0]["checksum"] == report["runs"][1]["checksum"], "pixel mismatch")
    (out / "rotation.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(dict(report=str(out / "rotation.json"), frames=args.frames,
                          checksums=[r["checksum"] for r in report["runs"]])))


if __name__ == "__main__":
    main()
