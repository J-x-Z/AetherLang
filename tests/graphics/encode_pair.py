#!/usr/bin/env python3
"""Compare two trusted ag_present adapters in the same process with one SDK and identical shaders."""
import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys

from sdk_manifest import verify_sdk

HERE = Path(__file__).resolve().parent
GFX = HERE.parents[1]/"runtime/graphics"


def digest(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def percentiles(values):
    values=sorted(values)
    if not values:
        return None
    return {f"p{p}":values[math.ceil(len(values)*p/100)-1] for p in (50,95,99)}


def summarize(path):
    results={}
    with path.open() as stream:
        samples=list(csv.DictReader(stream))
    if len(samples)!=3*302*2:
        raise ValueError("incomplete sample set")
    for scene in ("xrgb","hidpi","damage"):
        pixels=1920*(64 if scene=="damage" else 1080)
        rows={}
        summary={}
        for variant in ("previous","reuse"):
            arm=[r for r in samples if r["case"]==scene and r["path"]==variant]
            if [int(r["trial"]) for r in arm]!=list(range(302)):
                raise ValueError("missing or duplicate measurements")
            if any(int(r["pixels"])!=pixels or not 0<int(r["encode"])<int(r["wall"]) for r in arm):
                raise ValueError("invalid scene")
            rows[variant]=[int(r["encode"]) for r in arm]
            summary[variant]={k:percentiles([int(r[k]) for r in arm if int(r[k])>0])
                              for k in ("encode","cpu","wall","gpu")}
        summary["paired_encode_saved_ns"]=percentiles([b-a for b,a in zip(rows["previous"],rows["reuse"])])
        results[scene]=summary
    return results


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--previous",type=Path,help="trusted earlier present.m")
    p.add_argument("--sdk",type=Path)
    p.add_argument("--work-dir",type=Path)
    p.add_argument("--summarize",type=Path,help="read a saved CSV without running the benchmark")
    a=p.parse_args()
    if a.summarize:
        print(json.dumps(summarize(a.summarize),indent=2))
        return
    if not a.sdk or not a.work_dir or not a.previous or sys.platform!="darwin":
        p.error("use --sdk, --work-dir and --previous on macOS")
    sdk=a.sdk.resolve(strict=True)
    verify_sdk(sdk,"metal")
    work=a.work_dir.resolve()
    if sdk in work.parents or sdk==work:
        p.error("use a work directory outside the SDK")
    work.mkdir(parents=True,exist_ok=True)
    if any(work.iterdir()):
        p.error("use a new or empty directory")
    old=a.previous.resolve(strict=True)
    new=GFX/"present.m"
    cc=[os.environ.get("CC","clang"),"-std=c11","-O2","-Wall","-Wextra","-Werror",
        "-fobjc-arc","-fblocks","-DAG_WITH_METAL","-I",sdk/"include"]
    def run(*cmd):
        return subprocess.check_output(cmd,cwd=work,timeout=100,env=dict(os.environ,TMPDIR=str(work)))
    rename=["-DAGPassOwner=AGPreviousOwner","-DAGPassReceipt=AGPreviousReceipt"]
    rename+=["-Dag_present_"+n+"=previous_"+n for n in
             ("new","release","encode","warm","error","abi","caps","pointwise","poll")]
    run(*cc,*rename,"-c",old,"-o","previous.o")
    run(*cc,"-c",new,"-o","adapter.o")
    run(*cc,"-DAG_COMPARE_ENCODERS",HERE/"attachment.m","previous.o","adapter.o",
        sdk/"lib/libaether_graphics.a","-framework","Metal","-framework","Foundation",
        "-framework","IOSurface","-o","test")
    shader=sdk/"kernels/gfx_present.metal"
    dest=work/"encode.csv"
    dest.write_bytes(run(work/"test",shader,sdk/"kernels/gfx_image.metal",shader))
    report=dict(previous_sha256=digest(old),candidate_sha256=digest(new),shader_sha256=digest(shader),
                sdk_sha256=digest(sdk/"sdk.json"),csv_sha256=digest(dest),units="ns",per_arm=302,
                percentile="nearest rank",results=summarize(dest))
    (work/"encode.json").write_text(json.dumps(report,indent=2)+"\n")
    for case,result in report["results"].items():
        print(case,"encode ns",result["previous"]["encode"],result["reuse"]["encode"],
              "paired P50 saving",result["paired_encode_saved_ns"]["p50"])


if __name__=="__main__":
    main()
