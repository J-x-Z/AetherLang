#!/usr/bin/env python3
"""Interleave two SDKs' cold selection vs the *same* fixed CPU on a held-out case.

Supply two schedule/run.sh full directories and their respective SDK bin dirs.
Each timed sample comes from a new process. Selection time is the scheduler's
reported entry-to-first-result sum. It excludes loading the executable and IPC.
"""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import tempfile


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inputs(kit, src, case):
    program = src / "inputs" / (case + ".aqi")
    cache = src / "costs.json"
    meta = dict(program=digest(program), runtime=digest(kit / "aether-schedule"),
                jxz=digest(kit / "jxz"), cache=digest(cache),
                bytes=cache.stat().st_size, points=len(json.loads(cache.read_bytes())["points"]))
    return meta


def run(kit, src, case, engine, meta):
    argv = [kit / "jxz", "qisa", "schedule", "bench", engine, f"inputs/{case}.aqi",
            "fp32", "--repeat", "21", "--scope", "cold", "--prefer", "latency",
            "--work", "fresh", "--batch", "1", "--shots", "0", "--seed", "731"]
    if engine == "auto":
        argv.extend(["--cache", "costs.json"])
    env = dict(os.environ, PATH=str(kit), AETHER_SCHEDULE=str(kit / "aether-schedule"),
               MVK_CONFIG_LOG_LEVEL="1")
    data = json.loads(subprocess.check_output(argv, cwd=src, env=env, timeout=60))
    if not (data["status"] == "ok" and data["fallback"] is False and
            data["requested"] == engine and data["selected"] == "cpu" and
            data["reason"] == ("measured_with_setup" if engine == "auto" else "pinned") and
            data["program_sha256"] == meta["program"] and data["runtime_sha256"] == meta["runtime"] and
            data["scope"] == "with_setup" and data["warm_repetitions"] == 21 and
            len(data["samples"]) == 22 and all(x["submits"] == 0 for x in data["samples"]) and
            data["cold_including_selection_ns"] > 0 and 0 <= data["norm_error"] <= 1e-5):
        raise RuntimeError("changed selection, workload, runtime or result")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path, nargs=2, metavar=("BIN", "SCHEDULE"), required=True)
    parser.add_argument("--after", type=Path, nargs=2, metavar=("BIN", "SCHEDULE"), required=True)
    parser.add_argument("--case", default="test-single-16-7-cold-latency")
    parser.add_argument("--pairs", type=int, default=24)
    parser.add_argument("--work-dir", required=True, type=Path)
    args = parser.parse_args()
    if args.pairs < 4 or args.pairs % 4 or Path(args.case).name != args.case:
        parser.error("use a plain case name and a positive multiple of four pairs")
    kits = {name: [p.resolve() for p in paths]
            for name, paths in (("before", args.before), ("after", args.after))}
    meta = {k: inputs(*v, args.case) for k, v in kits.items()}
    if meta["before"]["program"] != meta["after"]["program"]:
        raise ValueError("held-out programs differ")
    d = Path(tempfile.mkdtemp(dir=args.work_dir, prefix="cold-selection-"))
    print(d, flush=True)
    (d / "context.json").write_text(json.dumps(meta, indent=2) + "\n")
    rows = []
    arms = [(k, e) for k in kits for e in ("auto", "cpu")]
    fields = ("cache_ns", "identity_ns", "probe_ns", "decision_ns", "plan_ns", "cold_ns",
              "cold_including_selection_ns", "rss_peak_bytes", "norm_error")
    # Balance both temporal position and adjacency in each four-pair block.
    for pair in range(args.pairs):
        for position, offset in enumerate((0, 1, 3, 2)):
            k, e = arms[(offset + pair) % 4]
            data = run(*kits[k], args.case, e, meta[k])
            (d / f"{pair:02}-{k}-{e}.json").write_text(json.dumps(data) + "\n")
            rows.append(dict(pair=pair, position=position, sdk=k, engine=e,
                             **{key: data[key] for key in fields}))
    if any(inputs(*v, args.case) != meta[k] for k, v in kits.items()):
        raise RuntimeError("inputs changed during measurement")
    with (d / "samples.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    for k, e in arms:
        group = [r for r in rows if (r["sdk"], r["engine"]) == (k, e)]
        print(k, e, {field: statistics.median(r[field] for r in group) for field in fields})


if __name__ == "__main__":
    main()
