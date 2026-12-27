#!/usr/bin/env python3
"""Read completed queue_cpu.py and representations.py runs. No compiler or SDK needed."""
import argparse
import csv
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

DIRECT = ("blocks", "tableau", "sparse", "mps")
REASON = {1:"clifford", 2:"low_support", 3:"general", 4:"local_chain"}
REFUSALS = {
    ("invalid",1,"prepare"): "invalid_mode",
    ("sparse-budget",3,"prepare"): "sparse_capacity_over_budget",
    ("mps-cap1",3,"execute"): "exact_bond_exceeds_one",
    ("density",3,"prepare"): "default_density_limit_8q",
    ("tableau",25,"prepare"): "non_clifford_gate",
    ("mps",25,"prepare"): "non_adjacent_gate",
    ("blocks-to-tableau",25,"convert"): "unsupported_tableau_target",
    ("density-to-blocks",25,"convert"): "unsupported_density_source",
}


def need(ok, name):
    if not ok:
        raise ValueError(f"inconsistent evidence: {name}")


def read(f):
    return json.loads(f.read_bytes())


def digest(f):
    return hashlib.sha256(f.read_bytes()).hexdigest()


def table(f):
    with f.open(newline="") as src:
        return list(csv.DictReader(src))


def queue(folder, report):
    tasks = defaultdict(list)
    for row in table(folder/"tasks.csv"):
        task = {k:int(v) for k,v in row.items()}
        tasks[task["instances"]].append(task)
    rounds = report["rounds"]
    need(sorted(tasks) == [1,10,50,100], folder.name)
    for n, rows in sorted(tasks.items()):
        s = report["sizes"][str(n)]
        grants = s["grants_per_task"]
        need(len(rows) == s["tasks"] == n*rounds and s["remaining_bytes"] == 0 and
             s["released"] == s["accepted"] == grants*len(rows), folder.name)
        seen = {(r["block"],r["owner"]) for r in rows}
        need(seen == {(i,j) for i in range(1,rounds+1) for j in range(1,n+1)}, folder.name)
        need(all(r["max_other_grants"] == n-1 and r["grants"] == grants and
                 r["admission_to_release"] >= r["total_wait"]+r["total_run"] for r in rows), folder.name)
        item = dict(run=folder.name,backend=report["backend"],commit=report["commit"],
                    instances=n,blocks=rounds,tasks=len(rows),grants_per_task=grants,
                    max_other_grants=max(r["max_other_grants"] for r in rows),
                    tickets=s["accepted"],released=s["released"],outstanding_bytes=s["remaining_bytes"],
                    peak_reserved_bytes=s["reserved_peak_per_block"],peak_state_bytes=s["state_peak_per_task"])
        for key,stats in s["ns"].items():
            if key in rows[0]:
                need(median(t[key] for t in rows) == stats["median"], folder.name)
            for pct in ("median","p95","p99","max"):
                item[f"{key}_{pct}_ns"] = stats.get(pct)
        start = report["sizes"]["1"]["ns"]["total_wait"]["median"]
        item["wait_delta_vs_1_ns"] = item["total_wait_median_ns"] - start
        item["median_wait_share_pct"] = round(median(100*t["total_wait"]/t["admission_to_release"]
                                                        for t in rows if t["admission_to_release"]), 4)
        yield item


def route_event(base, row):
    mode = row["mode"]
    if row["status"] == "rejected":
        reason = REFUSALS.get((mode, int(row["error"]), row["stage"]), "unclassified")
    else:
        reason = "dense_to_noisy_matrix" if mode == "lindblad" else "migration"
    result = dict(base, mode=mode, reason=reason)
    for k in ("status","stage","error","output_kind","output_bytes","budget_bytes",
              "convert_median_ns","before_conversion","after_conversion","peak_execute",
              "peak_conversion","peak_final","max_error","max_observable_error"):
        result[k] = row[k]
    if row["status"] == "ok":
        result["live_delta_bytes"] = int(row["after_conversion"])-int(row["before_conversion"])
        result["new_high_water_bytes"] = int(row["peak_conversion"])-int(row["peak_execute"])
    return result


def choice(base, modes, traces):
    auto = modes["auto"]
    selected = auto["selected"]
    check = base["run"]+"/"+base["circuit"]
    need(auto["status"] == "ok" and selected in DIRECT, check)
    pins = {name:modes[name] for name in DIRECT if name in modes and modes[name]["status"] == "ok"}
    for name,row in [("auto",auto), *pins.items()]:
        need(row["output_kind"] == "state" and row["noisy"] == "False" and row["shots"] == "0"
             and (name == "auto" or row["selected"] == name) and
             all(row[k]==auto[k] for k in ("budget_bytes","output_bytes","samples","qubits","gates"))
             and max(float(row["max_error"]),float(row["max_observable_error"])) <= 1e-12, check)
    missing = [name for name in DIRECT if name not in modes]
    same = pins.get(selected)
    if same:
        need(traces["auto"] == traces[selected] and len(traces[selected]) == base["rounds"], check)
    result = dict(base, selected=selected, rule=REASON[int(auto["reason"])],
                  coverage="partial" if missing else "full", missing="|".join(missing),
                  accepted="|".join(pins), rejected="|".join(m for m in DIRECT if m in modes and m not in pins),
                  samples_per_arm=auto["samples"], budget_bytes=auto["budget_bytes"])
    fastest = pool = None
    if not missing:
        need(same and pins, check)
        fastest = min(pins.values(),key=lambda r:float(r["wall_median_ns"]))
        pool = min(pins.values(),key=lambda r:int(r["peak_final"]))
    for tag, row in (("auto",auto),("fixed",same),("fast",fastest)):
        row = row or {}
        for k in ("mode","wall_median_ns","through_observation_median_ns","export_median_ns",
                  "peak_execute","peak_final","max_error","max_observable_error"):
            result[f"{tag}_{k}"] = row.get(k)
    result["auto_minus_fixed_ns"] = (float(auto["wall_median_ns"])-float(same["wall_median_ns"])) if same else None
    result["fixed_over_fast"] = (float(same["wall_median_ns"])/float(fastest["wall_median_ns"])) if fastest else None
    result["min_pool_mode"] = pool["mode"] if pool else None
    result["min_pool_bytes"] = pool["peak_final"] if pool else None
    return result

def structures(folder, meta, choices, changes):
    entries = defaultdict(dict)
    fingerprints = defaultdict(lambda: defaultdict(list))
    for row in table(folder/"cost.csv"):
        entries[row["arm"],row["circuit"]][row["mode"]] = row
    for line in (folder/"raw.jsonl").read_text().splitlines():
        raw = json.loads(line)
        circuit, mode = raw["key"].split("/")
        for arm,r in raw["results"].items():
            fingerprints[arm,circuit][mode].append((raw["pair"],raw["seed"],r.get("semantic_sha256")))
    matrix = {(c,m):(err,budget) for c,m,err,budget in meta["matrix"]}
    need(set(entries) == set(fingerprints), folder.name)
    for (arm,circuit), modes in entries.items():
        identity = meta["builds"]["binaries"][arm]["compiler"]
        base = dict(run=folder.name,backend=meta["backend"],arm=arm,commit=identity["source"],
                    batch=meta.get("batch",1),rounds=meta["rounds"],circuit=circuit)
        for mode,row in modes.items():
            expected,budget = matrix[circuit,mode]
            raw = fingerprints[arm,circuit][mode]
            need(int(row["budget_bytes"]) == budget and len(raw) == (1 if expected else meta["rounds"]), folder.name)
            if expected:
                need(row["status"] == "rejected" and int(row["error"]) == expected[0] and
                     row["stage"] == ("prepare","execute","convert")[expected[1]], folder.name)
            else:
                need(row["status"] == "ok" and int(row["samples"]) == meta["rounds"]*meta["samples"]
                     and all(d for _,_,d in raw) and int(row["peak_final"]) <= budget, folder.name)
            if expected or "-to-" in mode or mode == "lindblad":
                event = route_event(base, row)
                event["rounds"] = len(raw)
                changes.append(event)
        if "auto" in modes:
            choices.append(choice(base, modes, fingerprints[arm,circuit]))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, required=True, help="raw/ for one release")
    ap.add_argument("--out", type=Path, required=True, help="destination for new tables")
    args = ap.parse_args()
    queues, choices, events, sources = [], [], [], {}
    for folder in sorted(args.root.glob("queue-cpu-*")):
        info = read(folder/"summary.json")
        need(info["schema"] == "aether.queue-cpu/1", folder.name)
        queues.extend(queue(folder, info))
        sources[folder.name] = {f:digest(folder/f) for f in ("summary.json","tasks.csv")}
    for folder in sorted(args.root.glob("representations-*")):
        meta = read(folder/"context.json")
        if meta["measured"]:
            structures(folder, meta, choices, events)
            sources[folder.name] = {f:digest(folder/f) for f in ("context.json","cost.csv","raw.jsonl")}
    need(sources, "no completed measured inputs")
    outputs = {}
    args.out.mkdir(parents=True,exist_ok=True)
    for filename,rows in (("queue.csv",queues),("choices.csv",choices),("transitions.csv",events)):
        if rows:
            dest = args.out/filename
            with dest.open("x",encoding="utf-8",newline="") as out:
                writer = csv.DictWriter(out,lineterminator="\n",fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
                writer.writeheader()
                writer.writerows(rows)
            outputs[filename] = dict(rows=len(rows),sha256=digest(dest))
    index = dict(outputs=outputs,source_sha256=sources,coverage=dict(Counter(r["coverage"] for r in choices)),
                 events=dict(Counter(r["reason"] for r in events)))
    with (args.out/"index.json").open("x",encoding="utf-8") as out:
        json.dump(index,out,indent=2,sort_keys=True)
        out.write("\n")
    print({f:info["rows"] for f,info in outputs.items()})


if __name__ == "__main__":
    main()
