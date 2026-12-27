"""Replay the same AWT1 files on two native test binaries, alternating order."""
import argparse
import json
from pathlib import Path
import statistics
import subprocess
import sys
import time

from hetero04 import MIB, case, check, digest, evaluate, headroom, parse, save, task


def deep(n):
    # Like tests/web/workloads.cjs at depth 248, ending on a rotation so
    # that the native derivative fixture still has a differentiable gate.
    job = task(n,1)
    gates = job["program"]["gates"]
    for j in range(247-len(gates)):
        q = (j*5+1)%n
        if j%4 == 3:
            gates.append(dict(op="cx" if j%8==3 else "cz",q=[q,n-1-q]))
        else:
            gates.append(dict(op=["rx","rz","ry"][j%4],q=[q],angle=(j%19-9)*.237))
    gates.append(dict(op="ry",q=[n-1],angle=-.219))
    return dict(id=f"deep-{n}",task=job)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run-dir",required=True,type=Path,help="passing tests/hetero04.py directory")
    p.add_argument("--before",required=True,type=Path,help="same native.aeth built with the earlier library")
    p.add_argument("--work-dir",required=True,type=Path)
    p.add_argument("--pairs",type=int,default=2,help="alternating matched pairs of fresh processes")
    p.add_argument("--metal-dir", type=Path,
                   help="replay the Metal matrix against one pinned runtime/device directory")
    p.add_argument("--samples", type=int, default=3, choices=range(1,32))
    p.add_argument("--only", nargs="+", help="focus repeat measurements on IDs in the matrix")
    args = p.parse_args()
    if not 1 <= args.pairs <= 64:
        p.error("--pairs must be 1..64")
    out = args.work_dir.resolve()
    out.mkdir(parents=True,exist_ok=True)
    if any(out.iterdir()):
        p.error("choose an empty --work-dir")
    root = args.run_dir.resolve()
    run = json.loads((root/"hetero04.json").read_text())
    programs = dict(before=args.before.resolve(),after=root/"native")
    check(run["status"]=="passed" and digest(programs["after"])==run["build"]["native"]["sha256"],
          "unverified candidate binary")
    cases = json.loads((root/"cases.json").read_text())
    device_files = {}
    if args.metal_dir:
        for name in ("metal.dylib", "statevector-metal.adk", "vqpu-metal.adk", "pauli-metal.adk"):
            path = (args.metal_dir/name).resolve(strict=True)
            sha = digest(path)
            check(sha == run["build"][name]["sha256"], name)
            device_files[str(path)] = sha
        # These fixtures have a separate reduced-space numerical oracle. The
        # additional CPU depth-only pair below has no Metal acceptance record.
        for job in cases:
            check(job == case(job["n"], job["batch"]), job["id"])
    if max(job["n"] for job in cases) >= 20:
        if sys.platform in ("darwin","linux"):
            check(headroom()[1]>=1024*MIB,"insufficient physical headroom")
        if not args.metal_dir:
            cases.extend([deep(14),deep(18)])
    if args.only:
        selected = [job for job in cases if job["id"] in args.only]
        if len(selected) != len(args.only) or len(args.only) != len(set(args.only)):
            p.error("each --only ID must occur exactly once in the selected matrix")
        cases = selected
    order = [k for i in range(args.pairs) for k in
             (("after","before") if i%2 else ("before","after"))]
    device_id = None
    report = dict(status="running",backend="metal" if args.metal_dir else "cpu",
                  devices=device_files,samples=args.samples,warmup=1,order=order, pairs=args.pairs,
                  sha256={k:digest(v) for k,v in programs.items()},rows=[],medians={})
    try:
        for job in cases:
            name = job["id"]
            path = out/(name+".json")
            path.write_text(json.dumps(job["task"],separators=(",",":")))
            ref = None
            times = {k:[] for k in programs}
            for key in report["order"]:
                cmd = [str(programs[key]),str(path),str(report["samples"]),*device_files]
                start = time.monotonic()
                proc = subprocess.run(cmd,capture_output=True,text=True,timeout=180)
                report["rows"].append(dict(id=name,binary=key,command=cmd,seconds=time.monotonic()-start,
                                           stdout=proc.stdout,stderr=proc.stderr,status=proc.returncode))
                check(proc.returncode==0,(name,key,proc.returncode,proc.stdout[-400:]))
                if args.metal_dir:
                    record = evaluate(proc.stdout,job,"metal",report["samples"])
                    ids = {v["device_id"] for v in record["raw"]["open"]}
                    check(len(ids)==1 and (device_id is None or device_id in ids), ids)
                    device_id = ids.pop()
                    report["rows"][-1]["warm"] = record["warm_medians"]
                records = [parse(s) for s in proc.stdout.splitlines()]
                rows = [r for tag,r in records if tag=="row"]
                check(len(rows)==job["task"]["batch"] and (ref is None or ref==rows), (name,key,rows,ref))
                ref = rows
                series = [r["ns"] for tag,r in records if tag=="trial" and not r["full"] and r["iteration"]]
                check(len(series)==report["samples"] and min(series)>0,series)
                times[key].extend(series)
            a,b = [statistics.median(times[k]) for k in ("before","after")]
            report["medians"][name] = dict(before_ns=a,after_ns=b,ratio=a/b)
            print(name,a,b,round(a/b,3),flush=True)
        for file, expected in device_files.items():
            check(digest(Path(file)) == expected, file)
        for key, path in programs.items():
            check(digest(path) == report["sha256"][key], key)
        report["status"]="passed"
    except Exception as e:
        report.update(status="failed",error=str(e))
        raise
    finally:
        save(out/"pair.json",report)


if __name__=="__main__":
    main()
