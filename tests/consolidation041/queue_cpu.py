#!/usr/bin/env python3
"""Single-owner CPU vQPU queue. One process per size and block, block zero warmup."""
import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import platform
from statistics import median
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
SIZES = (1, 10, 50, 100)
TURNS = 16
FIELDS = "ticket slot owner seed draws bits steps admitted taken begin ended released".split()


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def measured_word(seed, turn):
    # H from either collapsed basis gives equal masses. The implementation's
    # midpoint sample is >= 0.5 exactly when the random word's top bit is 1.
    bits = 0
    for bit in range(16):
        x = (seed + (16*turn + bit + 1)*2654435769) & 0xffffffff
        x = ((x ^ (x >> 16))*2146121005) & 0xffffffff
        x = ((x ^ (x >> 15))*2221713035) & 0xffffffff
        bits |= ((x ^ (x >> 16)) >> 31) << bit
    return bits


def verify(path, n, rotation):
    lines = path.read_text().splitlines()
    count = n*TURNS
    require(len(lines) == count+1 and lines[-1] == f"done,{count},{count},{count},0,{n*4096},32",
            f"{path}: release or byte accounting")
    events, tasks = [], []
    for k, line in enumerate(lines[:-1]):
        turn, slot = divmod(k, n)
        fields = list(map(int, line.split(",")))
        owner = (slot+rotation) % n + 1
        seed = 246811+owner*2053
        last = turn == TURNS-1
        expected = [k+1, slot, owner, seed, (turn+1)*16+int(last),
                    measured_word(seed, turn), 2+32*(turn+1)+3*int(last)]
        require(len(fields) == len(FIELDS) and fields[:7] == expected,
                f"{path}: identity, order, progress or result at dispatch {k}")
        require(fields[7:] == sorted(fields[7:]) and fields[7] > 0,
                f"{path}: timestamp order at dispatch {k}")
        e = dict(zip(FIELDS, fields))
        if k:
            require(events[-1]["released"] <= e["taken"], f"{path}: overlapping serial service")
        if turn:
            require(events[k-n]["released"] <= e["admitted"] <= events[k-n+1]["taken"]
                    if n > 1 else events[k-n]["released"] <= e["admitted"],
                    f"{path}: missing immediate requeue")
        events.append(e)
    require(max(e["admitted"] for e in events[:n]) <= events[0]["taken"], f"{path}: staggered readiness")
    for slot in range(n):
        chain = events[slot::n]
        wait = [e["taken"]-e["admitted"] for e in chain]
        service = [e["ended"]-e["begin"] for e in chain]
        gaps = [b["ticket"]-a["ticket"]-1 for a,b in zip(chain, chain[1:])]
        require(len(chain) == TURNS and min(gaps) == max(gaps) == n-1, f"{path}: round-robin gap")
        tasks.append(dict(owner=chain[0]["owner"], slot=slot, seed=chain[0]["seed"], grants=len(chain),
                          max_other_grants=max(gaps), first_wait=wait[0], total_wait=sum(wait),
                          total_run=sum(service), admission_to_release=chain[-1]["released"]-chain[0]["admitted"]))
    return events, tasks


def stats(a):
    xs = sorted(a)
    out = dict(n=len(xs), min=xs[0], median=median(xs), max=xs[-1])
    for p, floor in ((95, 100), (99, 500)):
        if len(xs) >= floor:
            out[f"p{p}"] = xs[math.ceil(p*len(xs)/100)-1]
    return out


def summarize(root, blocks):
    sizes, table = {}, []
    for n in SIZES:
        waits, runs, pooled = [], [], []
        for r in range(blocks+1):
            events, tasks = verify(root/f"n{n}-r{r}.csv", n, r)
            if r == 0:
                continue
            waits.extend(e["taken"]-e["admitted"] for e in events[n:])
            runs.extend(e["ended"]-e["begin"] for e in events)
            pooled.extend(tasks)
            table.extend(dict(instances=n, block=r, **t) for t in tasks)
        metrics = {k:stats(t[k] for t in pooled) for k in
                   ("first_wait", "total_wait", "total_run", "admission_to_release")}
        metrics.update(requeue_wait=stats(waits), slice_run=stats(runs))
        tickets = len(runs)
        sizes[str(n)] = dict(tasks=len(pooled), accepted=tickets, released=tickets, remaining_bytes=0,
                             reserved_peak_per_block=n*4096, state_peak_per_task=32,
                             grants_per_task=TURNS, max_other_grants=max(t["max_other_grants"] for t in pooled),
                             ns=metrics)
    return sizes, table


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kit", type=Path)
    parser.add_argument("--work-dir", type=Path)
    parser.add_argument("--backend", default="llvm", choices=("llvm", "c"))
    parser.add_argument("--rounds", type=int, default=8)
    parser.add_argument("--audit-only", type=Path, metavar="COMPLETED_DIR")
    args = parser.parse_args()
    if args.audit_only:
        prior = json.loads((args.audit_only/"summary.json").read_bytes())
        sizes, _ = summarize(args.audit_only, prior["rounds"])
        require(sizes == prior["sizes"], "summary differs from original dispatches")
        print("verified", args.audit_only)
        return
    if not args.kit or not args.work_dir or not 1 <= args.rounds <= 100:
        parser.error("provide --kit and --work-dir, and 1..100 rounds")
    kit = args.kit.resolve()
    if not (kit/"aethc-native").is_file():
        kit = (kit/"bin").resolve(strict=True)
    cc, src = kit/"aethc-native", HERE/"queue_cpu.aeth"
    manifest = json.loads((kit/"manifest.json").read_bytes())
    args.work_dir.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="queue-cpu-", dir=args.work_dir.resolve()))
    print(root, flush=True)
    exe = root/"tasks"
    env = {k:v for k,v in os.environ.items() if not k.startswith(("AETHER_", "AETHC"))}
    env.update(AETHER_PATH=str(kit/"stdlib"), AETHER_SYSROOT=str(kit), TMPDIR=str(root))
    subprocess.run([cc, "build", src, "--sysroot", kit, "--backend", args.backend, "-O2", "-o", exe],
                   env=env, cwd=root, timeout=120, check=True)
    order = []
    for r in range(args.rounds+1):
        sizes = SIZES[r%4:] + SIZES[:r%4]
        order.append(list(sizes))
        for n in sizes:
            with (root/f"n{n}-r{r}.csv").open("wb") as raw:
                subprocess.run([exe, str(n), str(r)], cwd=root, env=env, stdout=raw, timeout=30, check=True)
    results, table = summarize(root, args.rounds)
    with (root/"tasks.csv").open("w", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=list(table[0]))
        writer.writeheader()
        writer.writerows(table)
    report = dict(schema="aether.queue-cpu/1", platform=platform.platform(), backend=args.backend,
                  opt="-O2", commit=manifest["source_commit"], version=manifest["version"],
                  sha256={p.name:sha(p) for p in (kit/"manifest.json", cc, exe, src, Path(__file__))},
                  rounds=args.rounds, block_zero="verified, excluded", order=order, sizes=results,
                  raw="n{instances}-r{block}.csv", fields=FIELDS,
                  footer="done,admitted,terminal_ok,released,outstanding_bytes,queue_peak,pool_peak_max",
                  method=["CPU only. One cooperative owner. TaskQueue tickets are QISA slices, not VQService slots.",
                          "All tasks ready before first take. Owner order rotates. Timestamps in host monotonic ns.",
                          "Wait = take minus submission call timestamp. Slice run brackets vq_run only.",
                          "One 1q image per task, 16 turns of 16 H/MZ pairs plus allocation, init, reset, free and end.",
                          "No timing of process startup, vq_start, capacity controls, output or destruction.",
                          "Equal grants by order, not equal CPU time or OS scheduling. Charges exclude host objects.",
                          "Raw observations within processes are correlated. Nearest-rank P95 at 100, P99 at 500."])
    (root/"summary.json").write_text(json.dumps(report, indent=2)+"\n")
    print("passed", root/"summary.json")


if __name__ == "__main__":
    main()
