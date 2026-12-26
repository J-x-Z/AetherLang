#!/usr/bin/env python3
"""Interleave bit-checked resident image workloads. No front buffer or present."""
import argparse
import collections
import csv
import gzip
import hashlib
import io
import json
import math
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
MAC = sys.platform == "darwin"
SIZES = [(1280,720), (1920,1080), (2560,1440), (3024,1964), (3840,2160)]
CASES = "copy bgra scale alpha layers damage chain blur".split()
FIELDS = """device width height case variant trial rw rh wall cpu gpu dispatches submits
views_required payload_required scratch traffic params metadata rss_peak open_ns
compile_split_ns compile_fused_ns prepare_ns warm_ns checksum resident_bytes
payload_allocations staging_transfers staging_bytes hits lookups context_hits
context_builds context_compile_ns fingerprint""".split()
BACKEND = {1:"cpu", 2:"metal", 3:"vulkan"}


def quantiles(numbers):
    data = sorted(numbers)
    return [data[math.ceil(len(data)*p/100)-1] for p in (50,95,99)]


def compile_bench(sdk, output, devices, vk_include=None):
    opts = ["-I", sdk/"include"]
    if 2 in devices:
        opts.append("-DAG_WITH_METAL")
    if 3 in devices:
        opts.append("-DAG_WITH_VULKAN")
        if vk_include:
            opts += ["-I", vk_include]
    subprocess.run([os.getenv("CC","clang"), "-O3", "-Wall", "-Wextra", "-Werror", "-std=c11",
                    *opts, HERE/"bench.c", "-L", sdk/"lib", "-laether_graphics",
                    "-Wl,-rpath,"+str(sdk/"lib"), "-o", output], check=True)


def measure(binary, sdk, device, w, h, case, count, warm, fixed=""):
    ext = "metal" if device == 2 else "spv"
    env = dict(os.environ, AG_BENCH_FIXED=fixed)
    args = [binary, str(device), str(w), str(h), case, str(count), str(warm),
            sdk/"kernels"/("gfx_image."+ext), sdk/"kernels"/("gfx_tile."+ext), HERE/"manual.metal"]
    proc = subprocess.run(args, env=env, stdout=subprocess.PIPE, text=True, timeout=300, check=True)
    rows = []
    for raw in csv.reader(io.StringIO(proc.stdout)):
        if len(raw) != len(FIELDS):
            raise ValueError("malformed benchmark output")
        d = {key: (v if key in {"case","variant","checksum","fingerprint"} else int(v))
             for key,v in zip(FIELDS, raw)}
        if (d["device"],d["width"],d["height"],d["case"]) != (device,w,h,case) or d["wall"] <= 0:
            raise ValueError("inconsistent sample")
        planes = {"alpha":3,"layers":5,"chain":3,"damage":3,"blur":3}.get(case,2)
        expected = planes*w*h*4 - (3*w*h if case in ("scale","chain","damage") else 0)
        if d["payload_required"] != expected+d["scratch"] or d["views_required"] != planes+bool(d["scratch"]):
            raise ValueError("inconsistent recipe memory")
        rows.append(d)
    if not rows or len(rows) != count*len({r["variant"] for r in rows}):
        raise ValueError("missing sample")
    return rows


def summarize(rows):
    keyed = collections.defaultdict(list)
    for row in rows:
        keyed[row["variant"]].append(row)
    for group in keyed.values():
        if [r["trial"] for r in group] != list(range(len(group))):
            raise ValueError("missing trial")
        d = {k:v for k,v in group[0].items() if k not in ("trial","wall","cpu","gpu")}
        d["n"] = len(group)
        for field in ("wall","cpu","gpu"):
            values = [r[field] for r in group if r[field]>0]
            d[field+"_samples"] = len(values)
            stats = quantiles(values) if values else (None,None,None)
            d.update({f"{field}{p}":v for p,v in zip((50,95,99),stats)})
        d["mean_ns"] = round(statistics.mean(r["wall"] for r in group))
        d["mpixel_s"] = round(1000*d["rw"]*d["rh"]/d["mean_ns"],2)
        yield d


def identity(sdk):
    config = json.loads((sdk/"sdk.json").read_bytes())
    keys = {k:v for k,v in config["files"].items() if k.startswith(("lib/","kernels/"))}
    for k,v in keys.items():
        if hashlib.sha256((sdk/k).read_bytes()).hexdigest() != v:
            raise ValueError("changed SDK input: "+k)
    config["files"] = keys
    return hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest()


def host():
    model = platform.machine()
    if MAC:
        model = subprocess.check_output(["sysctl","-n","machdep.cpu.brand_string"], text=True).strip()
    return dict(model=model, os=platform.platform(), cpu=platform.processor(), arch=platform.machine())


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sdk", type=Path, required=True)
    p.add_argument("--c-sdk", type=Path, help="optional C-backend CPU control")
    p.add_argument("--o0-sdk", type=Path, help="optional unoptimized CPU at 1080p")
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--quick", action="store_true")
    p.add_argument("--vk-include", type=Path, default=Path("/opt/homebrew/include") if MAC else None)
    args = p.parse_args()
    out = args.work_dir.resolve()
    out.mkdir(parents=True,exist_ok=True)
    if any(out.iterdir()):
        p.error("use an empty work directory")
    meta = dict(host=host(), suites={}, quick=args.quick, energy_uj=None,
                clock="CLOCK_UPTIME_RAW" if MAC else "CLOCK_MONOTONIC",
                source_sha256={name:hashlib.sha256((HERE/name).read_bytes()).hexdigest()
                    for name in ("bench.c","manual.metal","benchmark.py")})
    summary, checksums = [], {}
    t0 = time.monotonic()
    with gzip.open(out/"samples.csv.gz","wt",newline="") as raw:
        writer = csv.DictWriter(raw,fieldnames=["suite","warmups",*FIELDS])
        writer.writeheader()
        for folder in (args.sdk,args.c_sdk,args.o0_sdk):
            if folder is None:
                continue
            sdk = folder.resolve()
            config = json.loads((sdk/"sdk.json").read_bytes())
            suite = config["backend"]+str(config["opt"])
            if suite in meta["suites"]:
                p.error("duplicate SDK configuration")
            if ((folder==args.c_sdk and suite!="c2") or (folder==args.o0_sdk and config["opt"]!=0)):
                p.error("wrong CPU control configuration")
            devices = [d for d,k in BACKEND.items() if k in config["devices"] and (d==1 or folder==args.sdk)]
            meta["suites"][suite] = dict(key=identity(sdk),devices=devices,cc=config["cc"],compiler=config["compiler"])
            binary = out/("bench-"+suite)
            compile_bench(sdk,binary,devices,args.vk_include)
            sizes = [(1920,1080)] if args.quick or not config["opt"] else SIZES
            for device in devices:
                for w,h in sizes:
                    print(suite,BACKEND[device],w,h,round(time.monotonic()-t0,1),flush=True)
                    for case in (["chain","damage","blur"] if args.quick else CASES):
                        if args.quick or not config["opt"]:
                            n,warm = 3,1
                        elif (w,case)==(1920,"chain"):
                            n,warm = 101,5
                        else:
                            n,warm = (11,2) if device==1 else (31,4)
                        rows = measure(binary,sdk,device,w,h,case,n,warm)
                        key = (w,h,case)
                        expected = checksums.setdefault(key,rows[0]["checksum"])
                        if any(r["checksum"]!=expected for r in rows):
                            raise ValueError(f"cross-backend output mismatch for {key}")
                        writer.writerows(dict(suite=suite,warmups=warm,**r) for r in rows)
                        summary.extend(dict(suite=suite,**d) for d in summarize(rows))
    with (out/"summary.csv").open("w",newline="") as f:
        writer = csv.DictWriter(f,fieldnames=list(summary[0]))
        writer.writeheader()
        writer.writerows(summary)
    meta.update(seconds=time.monotonic()-t0, configurations=len(summary), scenarios=len(checksums),
                samples=sum(r["n"] for r in summary))
    (out/"bench.json").write_text(json.dumps(meta,indent=2)+"\n")
    print(json.dumps({k:meta[k] for k in ("configurations","scenarios","samples","seconds")}))


if __name__ == "__main__":
    main()
