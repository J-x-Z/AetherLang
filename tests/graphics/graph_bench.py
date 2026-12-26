"""Measure host-only frame graph latency through the packaged static ABI."""
import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import subprocess

MODES = {
    "minimal": "Fresh graph without dead passes, fusion off, unlimited budget.",
    "dce": "Fresh graph with two dead writes per window, fusion off, unlimited budget.",
    "fused": "Same graph as dce with legal fusion enabled, unlimited budget.",
    "exact_budget": "Fresh fused graph, budget exactly equal to its planned bytes.",
    "reject_budget": "Same as exact_budget with one byte less, must return AG_BUDGET.",
    "cached": "Unchanged resident graph and exact budget. Reacquire the same plan.",
    "tag": "Update only the upload tag and acquire a new snapshot sharing the schedule.",
    "replan": "Alternate the first window's render pipeline ID and recompile the schedule."
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def summarize(raw):
    with raw.open(newline="") as f:
        rows = [{k: v if k == "mode" else int(v) for k, v in row.items()} for row in csv.DictReader(f)]
    if len(rows) != 3*256*len(MODES):
        raise ValueError("incomplete frame graph trials")
    summary = {}
    for windows in (1, 4, 8):
        results = {}
        for mode in MODES:
            group = [r for r in rows if r["windows"] == windows and r["mode"] == mode]
            if [r["round"] for r in group] != list(range(256)):
                raise ValueError(f"missing or repeated trials for {windows} windows, {mode}")
            stable = {k: v for k, v in group[0].items() if k not in ("windows", "mode", "elapsed_ns", "round", "position")}
            if any(r[k] != v for r in group for k, v in stable.items()):
                raise ValueError(f"inconsistent result for {windows} windows, {mode}")
            times = sorted(r["elapsed_ns"]/r["batch"] for r in group)
            dist = {f"p{q}": times[math.ceil(len(times)*q/100)-1] for q in (50, 95, 99)}
            results[mode] = dict(**stable, samples=len(times), ns_per_call=dist)
        if (len({r["checksum"] for r in results.values() if not r["status"]}) != 1 or
                results["reject_budget"]["status"] != -7 or
                results["dce"]["bytes"] != results["minimal"]["bytes"] or
                results["dce"]["declared"] - results["dce"]["live"] != 2*windows):
            raise ValueError("unexpected plan, checksum or budget outcome")
        summary[str(windows)] = results
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    args = parser.parse_args()
    sdk, out = args.sdk.resolve(), args.work_dir.resolve()
    if out.is_relative_to(sdk):
        parser.error("choose a work directory outside the SDK")
    out.mkdir(parents=True, exist_ok=True)
    src = Path(__file__).resolve().with_suffix(".c")
    archive, header = sdk/"lib/libaether_graphics.a", sdk/"include/gfx_graph.h"
    meta = json.loads((sdk/"sdk.json").read_bytes())
    for path in (archive, header):
        if digest(path) != meta["files"][path.relative_to(sdk).as_posix()]:
            raise ValueError(f"SDK inventory mismatch for {path.name}")
    cc = os.getenv("CC", "clang")
    binary, raw = out/"graph_bench", out/"graph_bench.csv"
    build = [cc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-I", header.parent, src, archive, "-o", binary]
    env = dict(os.environ, TMPDIR=str(out), CLANG_MODULE_CACHE_PATH=str(out/"modules"))
    subprocess.run(build, check=True, env=env, timeout=120)
    with raw.open("w", encoding="utf-8") as f:
        subprocess.run([binary], check=True, env=env, stdout=f, timeout=120)
    data = dict(status="passed", platform=platform.platform(), arch=platform.machine(),
                sdk={k: meta[k] for k in ("abi", "backend", "opt", "compiler", "compiler_sha256")},
                build=list(map(str, build)), run=[str(binary)], cc=subprocess.check_output([cc, "--version"], text=True).splitlines()[0],
                sha256={p.name: digest(p) for p in (src, Path(__file__), archive, header, binary, raw)},
                measurement={
                    "clock": ("CLOCK_UPTIME_RAW" if platform.system()=="Darwin" else "CLOCK_MONOTONIC")
                             + ", wall time in nanoseconds with no clock cost subtraction.",
                    "scope": "Compile and acquire a plan, including the named mutation. Excludes graph construction, caller releases, validation and output.",
                    "sampling": "16 warmup and 256 recorded rounds per window count. Rotate mode order each round. Fresh means a new graph in the same process.",
                    "percentiles": "Nearest rank of elapsed_ns / batch. Cached and tag are batch means, not individual call tail latencies.",
                    "resident": "Exact budget, fusion enabled. An earlier plan stays live. References acquired in a batch are released after timing.",
                    "scene": "Shared upload, then three compute stages and a render per window. One upload queue and two distinct queues per window. Images model 1920x1080x4 bytes.",
                    "validation": "Replay one representative word per image through planned slots and groups, check every output, interqueue waits, cache counters and old snapshots. No GPU or full rasterization.",
                    "modes": MODES},
                windows=summarize(raw))
    report = out/"graph_bench.json"
    report.write_text(json.dumps(data, indent=2)+"\n")
    print(report)
    for windows, rows in data["windows"].items():
        print(windows, "windows, P50 ns/call", {k: v["ns_per_call"]["p50"] for k, v in rows.items()})


if __name__ == "__main__":
    main()
