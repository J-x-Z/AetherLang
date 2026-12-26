#!/usr/bin/env python3
"""Build the CPU queue archive, run ABI and concurrency tests, time resident rings."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
NATIVE = ROOT / "runtime/systems"
APPLE = sys.platform == "darwin"
COLUMNS = "backend trial engine format batch requests elapsed_ns checksum".split()


def summarize(lines, backend, trials, requests):
    groups = {}
    rows = []
    for row in csv.reader(lines.splitlines()):
        trial, engine, ring, batch, count, elapsed, checksum = row
        key = (engine, ring, int(batch))
        samples = groups.setdefault(key, [])
        if (int(trial) != len(samples) or int(count) != requests or int(elapsed) <= 0
                or int(checksum) != (0xabcd9876 * 128 + 7 * sum(range(128))) * (requests // 128)):
            raise ValueError(row)
        samples.append(int(elapsed))
        rows.append([backend, *row])
    summary = []
    for engine in ("aether", "aether-fixed", "c-direct"):
        for ring in ("split", "packed"):
            for batch in (1, 32):
                data = sorted(groups[engine, ring, batch])
                if len(data) != trials:
                    raise ValueError("incomplete samples")
                pct = {f"p{p}_ns_per_request": round(data[(p*trials-1)//100] / requests, 4)
                       for p in (50, 95, 99)}
                summary.append(dict(engine=engine, format=ring, batch=batch, **pct))
    if len(groups) != len(summary):
        raise ValueError("unexpected engine")
    return rows, summary


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler", default=os.environ.get("AETHC", "aethc-native"))
    p.add_argument("--sdk",type=Path,help="link the existing queue archive, without invoking an Aether compiler")
    p.add_argument("--work-dir", required=True, type=Path)
    p.add_argument("--cc", default=os.environ.get("CC", "clang"))
    p.add_argument("--backend", choices=["llvm", "c", "both"], default="both")
    p.add_argument("--quick", action="store_true", help="small correctness run, no timings")
    args = p.parse_args()
    sdk=args.sdk.resolve(strict=True) if args.sdk else None
    compiler = None if sdk else shutil.which(args.compiler)
    if not sdk and not compiler:
        p.error("missing compiler")
    out = args.work_dir.resolve()
    if sdk and (sdk==out or sdk in out.parents):
        p.error("use an output directory outside the SDK")
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        p.error("provide an empty output directory")
    report = dict(machine=platform.machine(), system=platform.platform(), backends={},
                  compiler_sha256=hashlib.sha256(Path(compiler).read_bytes()).hexdigest() if compiler else None,
                  quick=args.quick, commands=[])
    env = dict(os.environ, TMPDIR=str(out))

    def run(*cmd):
        report["commands"].append(list(map(str,cmd)))
        result = subprocess.run(cmd, env=env, cwd=ROOT, text=True, stdout=subprocess.PIPE,
                                check=True, timeout=120)
        return result.stdout.strip()

    report["compiler"] = run(compiler, "--version") if compiler else None
    report["cc"] = run(args.cc, "--version").splitlines()[0]
    if APPLE:
        report["cpu"] = run("sysctl", "-n", "machdep.cpu.brand_string")
    report["method"] = dict(trials=0 if args.quick else 31, requests=131072, warmup=1,
        wall_clock="CLOCK_UPTIME_RAW" if APPLE else "CLOCK_MONOTONIC",
        measure="one thread, submit + read + complete one 8-byte record, resident RAM, no OS wakeup",
        summary="nearest-rank over trial mean ns/request; 12 cases rotate; c-direct supports only the fixture")
    cc = [args.cc, "-std=c11", "-O2","-UNDEBUG", "-Wall", "-Wextra", "-Werror",
          "-I", sdk/"include" if sdk else NATIVE, "-pthread"]
    if not sdk:
        run(*cc, "-c", NATIVE / "queue_wait.c", "-o", out / "queue_wait.o")
    raw, writes, reference = [], [], None
    backends=("llvm", "c") if args.backend=="both" else (args.backend,)
    for backend in (("sdk",) if sdk else backends):
        work = out / backend
        work.mkdir()
        obj, lib = work / "queue.o", work / "libasys_queue.a"
        if sdk:
            lib=sdk/"lib/libaether_queue.a"
        else:
            run(compiler, "build", ROOT / "stdlib/sys_queue.aeth", "--sysroot", ROOT,
                "--backend", backend, "-O2", "--emit-obj", "-o", obj)
            ar = ["libtool", "-static", "-o"] if APPLE else ["ar", "rcs"]
            run(*ar, lib, obj, out / "queue_wait.o")
        checks = {}
        for name, src, count in (
            ("example", sdk/"examples/queue.c" if sdk else ROOT / "examples/systems/queue.c", []),
            ("wire", HERE / "queue.c", []),
            ("schedule", HERE / "queue_schedule.c", ["256" if args.quick else "32768"]),
            ("threads", HERE / "queue_threads.c", ["2048" if args.quick else "65552"]),
        ):
            run(*cc, src, lib, "-o", work / name)
            checks[name] = run(work / name, *count)
            print(backend, checks[name], flush=True)
        if reference is not None and checks != reference:
            raise ValueError("C and LLVM results differ")
        reference = checks
        data = dict(checks=checks, archive_sha256=hashlib.sha256(lib.read_bytes()).hexdigest())
        if not args.quick:
            run(*cc, HERE / "queue_bench.c", lib, "-o", work / "bench")
            trials, requests = report["method"]["trials"], report["method"]["requests"]
            samples, data["summary"] = summarize(run(work / "bench", str(trials), str(requests)),
                                                 backend, trials, requests)
            raw.extend(samples)
        run(*cc, HERE / "queue_input.c", lib, "-o", work / "input")
        trials, count = report["method"]["trials"], 256 if args.quick else report["method"]["requests"]
        records = list(csv.reader(run(work / "input", str(trials), str(count)).splitlines()))
        if len(records) != 12*trials:
            raise ValueError("missing input records")
        writes.extend([[backend, *row] for row in records])
        report["backends"][backend] = data
    if raw:
        with (out / "input.csv").open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(COLUMNS[:-1])
            w.writerows(writes)
        with (out / "samples.csv").open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(COLUMNS)
            w.writerows(raw)
    (out / "queue.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
