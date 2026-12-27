#!/usr/bin/env python3
"""Export Chromium C/D rows from one completed web.py gate. CSV on stdout."""
import argparse
import csv
import json
import sys
from math import isclose
from pathlib import Path
from statistics import mean, median


def require(ok, where):
    if not ok:
        raise SystemExit(f"Web evidence mismatch: {where}")


def export(folder):
    def read(name):
        return json.loads((folder / name).read_bytes())

    raw, done = read("browser.json"), read("complete.json")
    contexts, cases = read("context.json")["programs"], read("summary.json")["cases"]
    require(done["bench"] and done["browser"] and raw["engine"].startswith("Chromium "), folder)
    sites = raw["sites"]
    require(len(sites) == 2 and sites[0]["source"] == sites[1]["source"], "caller")
    for side, site in zip("CD", sites):
        sdk, = read(side + "-sdk.json")
        require(site["manifest"] == contexts[side]["lab"]["manifest"], side + " manifest")
        require(sdk["engine"] == "chromium" and sdk["gpu"]["isFallbackAdapter"] is False,
                side + " adapter")
    workloads = {v["name"]: v for v in raw["cases"]}
    seen, rows = set(), []
    for item in raw["rows"]:
        backend, name = item["variant"], item["name"]
        key = f"browser.{backend}.{name}"
        case, spec = cases[key], workloads[name]
        task, (c, d) = spec["task"], item["raw"]
        require(key not in seen and len(c) == len(d) == raw["rounds"], key)
        seen.add(key)
        require(all(a["signature"] == b["signature"] for a, b in zip(c, d)), key + " output")
        gains = [100 * (mean(a["times"]) / mean(b["times"]) - 1) for a, b in zip(c, d)]
        require(isclose(median(gains), case["throughput_gain_pct"]["median"], abs_tol=1e-9), key)
        row = dict(engine=raw["engine"], backend=backend, workload=name, q=task["program"]["qubits"],
                   fp=task["precision"], batch=task["batch"], pairs=len(c), warmup=spec["warmup"],
                   n_per_arm=len(c)*spec["samples"], paired_gain_pct=median(gains),
                   min_gain_pct=min(gains), max_gain_pct=max(gains), faster_pairs=sum(g > 0 for g in gains),
                   p95_rise_pct=case["p95_rise_pct"], peak_rise_pct=case["wasm_peak_rise_pct"],
                   investigate=case["investigate"])
        for side, arm, site in zip("CD", (c, d), sites):
            stats = case[side]
            require(all(len(r["records"]) == len(r["times"]) == spec["samples"] for r in arm)
                    and stats["ms"]["n"] == row["n_per_arm"], key + " samples")
            records = [m for r in arm for m in r["records"]]
            require(all(m["requested"] == m["selected"] == backend and m["fallback"] is False
                        for m in records), key + " backend")
            fields = dict(load_ms=stats["load_ms"]["median"], first_ms=stats["first_ms"]["median"],
                          p50_ms=stats["ms"]["median"], p95_ms=stats["ms"].get("p95"),
                          p99_ms=stats["ms"].get("p99"), wasm_peak_B=stats["wasm_peak_bytes"]["median"],
                          manifest=site["manifest"])
            if backend == "webgpu":
                require(all(r["diagnostics"]["gpu"]["isFallbackAdapter"] is False for r in arm),
                        key + " adapter")
                fields.update(stats["gpu"], plan_hits=sum(m["planHit"] for m in records),
                              resident_calls=sum(m["resident"] for m in records),
                              roundtrip_p50_ms=median(m["deviceRoundtripMs"] for m in records),
                              queue_wait_p50_ms=median(m["queueWaitMs"] for m in records))
            row.update({f"{side}_{k}": v for k, v in fields.items()})
        x, y = row["C_p99_ms"], row["D_p99_ms"]
        row["p99_rise_pct"] = 100*(y/x-1) if x and y is not None else None
        rows.append(row)
    require(seen == {k for k in cases if k.startswith("browser.")} and
            any(r["backend"] == "webgpu" for r in rows), "browser coverage")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gate", type=Path, help="web-… directory containing browser.json")
    rows = export(parser.parse_args().gate)
    writer = csv.DictWriter(sys.stdout, fieldnames=list(dict.fromkeys(k for r in rows for k in r)),
                            lineterminator="\n")
    writer.writeheader()
    for r in rows:
        writer.writerow({k: round(v, 6) if isinstance(v, float) else v for k, v in r.items()})
    for metric, pick in [("paired_gain_pct", min), ("paired_gain_pct", max), ("p99_rise_pct", max)]:
        available = [r for r in rows if r[metric] is not None]
        if available:
            r = pick(available, key=lambda x: x[metric])
            print(pick.__name__, metric, r["backend"], r["workload"], f"{r[metric]:+.3f}%", file=sys.stderr)


if __name__ == "__main__":
    main()
