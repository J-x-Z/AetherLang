"""Build AGT1 profiles from verified raw samples, then replay choices in new processes."""
import argparse
from collections import Counter, defaultdict
import csv
import gzip
import json
import os
from pathlib import Path
import subprocess
import sys

from benchmark import MAC, BACKEND, compile_bench, host, identity, measure, quantiles
from policy import by, Choice, Recipe, Request, make_key, open_policy, save


def read_samples(out, suite):
    table = defaultdict(dict)
    with gzip.open(out/"samples.csv.gz","rt") as f:
        for row in csv.DictReader(f):
            variant = row["variant"]
            if row["suite"]!=suite or variant.startswith("hand"):
                continue
            k = (int(row["width"]),int(row["height"]),row["case"])
            tag = (int(row["device"]),variant)
            table[k].setdefault(tag,[]).append(row)
    return table


def enroll(lib, data, config, signature, meta, key):
    w,h,case = key
    by_device = {d:v[0]["fingerprint"] for (d,_),v in data.items()}
    layout = sorted({(r["rw"],r["rh"],r["checksum"]) for v in data.values() for r in v})
    assert len(layout)==1 and all(r["fingerprint"]==by_device[d] for (d,_),v in data.items() for r in v)
    parts = [config["kernels"],signature,meta["host"],by_device,config["cc"],
             "exact-u8-center-clamp", (w,h,case,layout,"shared-packed-v1")]
    key_bytes = make_key(lib,[json.dumps(x,sort_keys=True).encode() for x in parts])
    t = lib.tune_new(key_bytes)
    recipes = {}
    for i,(tag,v) in enumerate(sorted(data.items()),1):
        d,name=tag
        group = int(name[4:]) if name.startswith("spec") else (0 if d==1 else 64)
        path = 1 if name.startswith("spec") else {"tile":2,"generated":3}.get(name,0)
        r=v[0]
        recipe=Recipe(i,d,int(name!="separate"),group,path,1,1,int(r["views_required"]),1,1,
                      int(r["payload_required"]),int(r["traffic"]))
        assert not lib.tune_add(t,by(recipe))
        recipes[i]=tag
    return t,recipes


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sdk",type=Path,required=True)
    p.add_argument("--bench",type=Path,required=True)
    p.add_argument("--work-dir",type=Path,required=True)
    p.add_argument("--vk-include",type=Path,default=Path("/opt/homebrew/include") if MAC else None)
    p.add_argument("--restore",action="store_true")
    args=p.parse_args()
    sdk=args.sdk.resolve()
    out=args.work_dir.resolve()
    config=json.loads((sdk/"sdk.json").read_bytes())
    meta=json.loads((args.bench/"bench.json").read_bytes())
    suite=config["backend"]+str(config["opt"])
    signature=identity(sdk)
    if meta["host"]!=host() or signature!=meta["suites"][suite]["key"]:
        raise ValueError("SDK, OS or target has changed")
    lib=open_policy(sdk/"lib"/("libaether_graphics.dylib" if MAC else "libaether_graphics.so"))
    groups=read_samples(args.bench,suite)
    binary=out/"bench"
    if not args.restore:
        out.mkdir(parents=True,exist_ok=True)
        if any(out.iterdir()):
            p.error("use an empty work directory")
    else:
        compile_bench(sdk,binary,meta["suites"][suite]["devices"],args.vk_include)
        # The runtime identity is probed afresh before any cache is accepted.
        devices={d:measure(binary,sdk,d,16,16,"copy",1,0,"fused")[0]["fingerprint"]
                 for d in meta["suites"][suite]["devices"]}
    selections=[]
    for key,rows in groups.items():
        w,h,case=key
        path=out/f"{w}x{h}-{case}.agt"
        t,recipes=enroll(lib,rows,config,signature,meta,key)
        try:
            if not args.restore:
                for i,tag in recipes.items():
                    for r in rows[tag]:
                        ns=int(r["wall"])
                        assert not lib.tune_record(t,i,ns,ns,0)
                partial=path.with_suffix(".tmp")
                partial.write_bytes(save(lib,t))
                os.replace(partial,path)
                continue
            assert all(r["fingerprint"]==devices[d] for (d,_),v in rows.items() for r in v)
            payload=path.read_bytes()
            assert not lib.tune_load(t,payload,len(payload))
            assert save(lib,t)==payload
            q=Request(0,14,1,3,192<<20,16666667)
            pick=Choice()
            rc=lib.tune_choose(t,by(q),by(pick))
            missed=rc==-9
            if missed:
                q.deadline_ns=0
                rc=lib.tune_choose(t,by(q),by(pick))
            assert rc==0
            tag=recipes[pick.recipe.id]
            # Independent nearest-rank quantiles and ordering from raw capture.
            eligible=[]
            for i,k in recipes.items():
                qtls=quantiles(int(r["wall"]) for r in rows[k][-128:])
                if (not q.deadline_ns or qtls[2]<=q.deadline_ns) and int(rows[k][0]["payload_required"])<=q.max_bytes:
                    eligible.append((qtls[1],i,qtls))
            _,best,expected=min(eligible)
            assert pick.recipe.id==best and len(eligible)==pick.eligible
            assert expected==[pick.p50,pick.p95,pick.p99]
            d,name=tag
            repeats=31 if w==1920 and case=="chain" else 7
            replay=measure(binary,sdk,d,w,h,case,repeats,3,name)
            assert all((r["variant"],r["checksum"])==(name,rows[tag][0]["checksum"]) for r in replay)
            actual=[r["wall"] for r in replay]
            selections.append(dict(width=w,height=h,case=case,backend=BACKEND[d],variant=name,
                                   eligible=pick.eligible,none_met_deadline=missed,measured=expected,
                                   replay=actual,replay_quantiles=quantiles(actual),checksum=replay[0]["checksum"]))
        finally:
            lib.tune_drop(t)
    if args.restore:
        summary=dict(workloads=len(selections),selected=dict(Counter(r["backend"] for r in selections)),
                     no_deadline_match=sum(bool(r["none_met_deadline"]) for r in selections))
        print(json.dumps(summary))
        (out/"profiles.json").write_text(json.dumps(dict(summary=summary,sdk=signature,choices=selections),indent=2)+"\n")
    else:
        subprocess.run([sys.executable,"-B",*sys.argv,"--restore"],check=True)


if __name__=="__main__":
    main()
