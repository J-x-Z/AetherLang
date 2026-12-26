#!/usr/bin/env python3
"""Build both Aether backends. Check shared-memory rotation and deterministic policy traces."""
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

ROOT = Path(__file__).resolve().parents[2]
GFX = ROOT / "runtime/graphics"
EX = ROOT / "examples/graphics"
TEST = ROOT / "tests/graphics"
MIB = 1 << 20
STATS = "inflight peak submissions completions errors late replaced skipped backpressure inputs superseded expired".split()


def require(test, message):
    if not test:
        raise ValueError(message)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def percentiles(values):
    ordered = sorted(values)
    return {f"p{p}": ordered[math.ceil(len(ordered) * p / 100) - 1] for p in (50, 95, 99)}


def rows(path):
    with path.open(newline="") as stream:
        return [{k: int(v) for k, v in row.items()} for row in csv.DictReader(stream)]


def replay(raw, trace, mb, extra, frames):
    data = rows(trace)
    require(len(data) == frames and raw["frames"] == frames, "frame count")
    initial = 51412992 + extra * 81920
    peak = initial + (8 * MIB if mb == 58 else 0)
    rotations = (frames - 1) // 493
    checksum = written = 0
    for f, v in enumerate(data, 1):
        count, age = divmod(f - 1, 493)
        blocked = mb == 50 and count and not age
        overlap = int(mb == 58 and count > 0 and age < 3)
        offset = initial if mb == 58 and count % 2 else 9502720
        size = 7680 * (1080 if f % 128 == 0 else 64)
        tag = (4 + count) % 256
        expect = [f, -4 if blocked else 0, 3 if blocked else 0, offset,
                  initial + overlap * 8 * MIB, overlap, size, tag]
        require([v[k] for k in "frame request wait_events offset bytes deferred written tag".split()]
                == expect, f"unexpected rotation {trace} frame {f}")
        written += size
        checksum = (checksum * 31 + f % 256 + tag) % (1 << 64)
    expected = dict(budget=mb * MIB, window=64 * MIB, initial=initial, peak=peak,
                    peak_end=peak, allocations=11 + extra + rotations, reclaimed=11 + extra + rotations,
                    submissions=frames * 2, rollbacks=1, rotations=rotations,
                    waited=rotations if mb == 50 else 0, overlapped=rotations if mb == 58 else 0,
                    image_bytes_written=written, checksum=checksum)
    for key, value in expected.items():
        require(raw[key] == value, f"{trace} {key} mismatch")
    return dict(raw, host_frame_ns=percentiles(v["ns"] for v in data), frame494=data[493],
                trace=trace.name, trace_sha256=sha(trace))


def pacing(raw, trace, policy):
    stats = dict(zip(STATS, raw["stats"]))
    data = rows(trace)
    require(raw["policy"] == policy and stats["completions"] == stats["submissions"] == len(data),
            "inconsistent policy totals")
    require(not stats["inflight"] and stats["peak"] <= 4 and stats["inputs"] == 586, "depth/input")
    require(sum(raw["submissions"]) + stats["replaced"] + stats["skipped"] + stats["expired"] == 3072,
            "snapshot accounting")
    ready, latency, latest = [], [], [0, 0]
    for i, row in enumerate(data, 1):
        w, f = row["window"], row["frame"]
        require(row["ticket"] == i and f > latest[w] and row["offer_ns"] <= row["start_ns"],
                "frame order")
        latest[w] = f
        require(not row["deadline_ns"] or row["start_ns"] < row["deadline_ns"], "expired dispatch")
        ready.append(row["start_ns"] - row["offer_ns"])
        if row["input_ns"] and not row["error"]:
            latency.append(row["done_ns"] - row["input_ns"])
    require(sum(v["error"] for v in data) == stats["errors"], "error accounting")
    return dict(raw, stats=stats, model_ready_to_submit_ns=percentiles(ready),
                model_input_to_successful_finish_ns=percentiles(latency), input_samples=len(latency),
                trace=trace.name, trace_sha256=sha(trace))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", default=os.environ.get("AETHC", "aethc-native"))
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--frames", type=int, default=4096)
    args = parser.parse_args()
    if not 494 <= args.frames <= 100000:
        parser.error("expected 494..100000 frames")
    out = args.work_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        parser.error("use a new or empty work directory")
    compiler = Path(shutil.which(args.compiler) or args.compiler).resolve()
    cc = shutil.which(os.environ.get("CC", "clang"))
    if not cc:
        parser.error("set CC to a C compiler")
    tmp = out / "tmp"
    tmp.mkdir()
    env = dict(os.environ, TMPDIR=str(tmp), CLANG_MODULE_CACHE_PATH=str(tmp / "modules"))

    def run(*argv):
        proc = subprocess.run(argv, cwd=out, env=env, text=True, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=180)
        with (out / "run.jsonl").open("a", encoding="utf-8") as stream:
            print(json.dumps(dict(argv=list(map(str, argv)), stdout=proc.stdout, stderr=proc.stderr,
                                  status=proc.returncode)), file=stream)
        if proc.returncode:
            raise SystemExit(f"{argv[0]} returned {proc.returncode}\n{proc.stderr}\n{proc.stdout}")
        return proc.stdout.strip()

    src = [ROOT / "stdlib/gfx_pool.aeth", ROOT / "stdlib/gfx_pacing.aeth", GFX / "gfx_pool.h",
           EX / "pool.aeth", EX / "pool.c", EX / "pool_pacing.c", TEST / "pool_checks.c", Path(__file__).resolve()]
    report = dict(host=platform.platform(), compiler=run(compiler, "--version"),
                  compiler_sha256=sha(compiler), cc=run(cc, "--version"),
                  sources={str(p.relative_to(ROOT)): sha(p) for p in src}, backends={},
                  measurement="host replay on shared pages, simulated queue watermarks and policy clock")
    for backend in ("llvm", "c"):
        obj = out / f"pool-{backend}.o"
        run(compiler, "build", EX / "pool.aeth", "--sysroot", ROOT,
            "--backend", backend, "-O2", "--emit-obj", "-o", obj)
        binaries = {}
        for source in (TEST / "pool_checks.c", EX / "pool.c", EX / "pool_pacing.c"):
            binary = out / f"{source.stem}-{backend}"
            run(cc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-I", GFX,
                source, obj, "-o", binary)
            binaries[source.stem] = binary
        r = dict(oracle=json.loads(run(binaries["pool_checks"])), rotations=[], policies=[])
        for mb in (50, 58):
            for extra in (0, 1):
                trace = out / f"pages-{backend}-{mb}-{extra}.csv"
                summary = run(binaries["pool"], str(mb), str(extra), str(args.frames), trace)
                r["rotations"].append(replay(json.loads(summary), trace, mb, extra, args.frames))
        for policy in range(5):
            trace = out / f"policy-{backend}-{policy}.csv"
            summary = run(binaries["pool_pacing"], str(policy), trace)
            r["policies"].append(pacing(json.loads(summary), trace, policy))
        report["backends"][backend] = r
    llvm, c = report["backends"].values()
    require(llvm["oracle"] == c["oracle"], "oracle backend mismatch")
    require([v["trace_sha256"] for v in llvm["policies"]] == [v["trace_sha256"] for v in c["policies"]],
            "policy backend mismatch")
    require(len({v["checksum"] for b in (llvm, c) for v in b["rotations"]}) == 1, "byte mismatch")
    (out / "pool.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(dict(report=str(out / "pool.json"), backends=["llvm", "c"], frames=args.frames,
                          cases=8, policies=5, oracle=llvm["oracle"], checksum=c["rotations"][0]["checksum"])))


if __name__ == "__main__":
    main()
