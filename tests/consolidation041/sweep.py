"""Compare new private-plan sweeps with the prior rebuild path on one SDK.

The first six iterations per mode warm the queue and code. Each measured
pair starts a new process. A fresh request includes allocation and release
of its device bindings. All modes reuse SVHost and the device session.
"""
import argparse
import json
import os
from pathlib import Path
import platform
import sys
import tempfile

from cpu import HERE, PROTOCOL, checksum, dump, identity, sample, stats

FIELDS = "q resident iter total plan transfer submit wait read run draw close lead uploaded downloaded a b c".split()


def parse(text, device):
    configs, rows, draws = [], [], {}
    for line in text.decode().splitlines():
        if line.startswith("setup "):
            configs.append(dict(zip(["q","resident","setup_ns","host","device"],map(int,line.split()[1:]),strict=True)))
        elif line.startswith("trial "):
            row = dict(zip(FIELDS, map(int, line.split()[1:]), strict=True))
            key = row["q"], row["iter"]
            bins = [row[k] for k in "abc"]
            assert bins == draws.setdefault(key,bins) and all(0 <= v <= 257 for v in bins)
            if device != "cpu":
                assert row["downloaded"] == 8*3*max(1, (1 << (row["q"] - 1))//64)
                assert row["uploaded"] >= 32*(row["q"]+4)
                assert (row["uploaded"] == 32*(row["q"]+4)) == bool(row["resident"])
            rows.append(row)
    assert len(configs) == 6
    assert len(rows) == 636 and len({(r["q"],r["resident"],r["iter"]) for r in rows}) == 636
    assert all(sum(r["q"]==q and r["resident"]==hot for r in rows)==106
               for q in (3,8,12) for hot in (0,1))
    return dict(setup=configs, rows=rows)


def evaluate(samples):
    out = {}
    for q in (3,8,12):
        result = {}
        for hot, name in enumerate(("fresh","resident")):
            rows = [[r for r in rep["rows"] if r["q"]==q and r["resident"]==hot and r["iter"]>=6]
                    for rep in samples]
            fields = {k: stats([r[k] for b in rows for r in b]) for k in FIELDS[3:-3]}
            fields["per_pair"] = [stats([r["total"] for r in b]) for b in rows]
            result[name] = fields
        pairs = zip(result["fresh"]["per_pair"],result["resident"]["per_pair"])
        result["paired_latency_drop_percent"] = stats([100*(1-b["median"]/a["median"]) for a,b in pairs])
        out[q] = result
    return out


def suite(args, out):
    kit = args.kit.resolve(strict=True)
    root = args.sysroot.resolve(strict=True) if args.sysroot else kit
    compiler = kit / "aethc-native"
    cc = os.environ.get("CC", "clang")
    meta = dict(host=platform.platform(), compiler=identity(compiler), inputs={}, builds={}, cases={})
    objs = []
    for src in [root/"runtime/compute/loader.c", HERE/"timer.c"]:
        obj = out / (src.stem+".o")
        sample([cc,"-std=c11","-O2","-c",src,"-o",obj])
        meta["inputs"][src.name] = checksum(src)
        objs.extend(["--link-object", obj])
    if sys.platform.startswith("linux"):
        objs += ["-l","dl"]
    for src in (root/"stdlib/statevector.aeth",root/"stdlib/statevector_device.aeth",HERE/"sweep.aeth"):
        meta["inputs"][src.name]=checksum(src)
    for backend in args.backends:
        exe = out / ("sweep-"+backend)
        _, build = sample([compiler,"build",HERE/"sweep.aeth","--backend",backend,"-O2",
                           "--sysroot",root,*objs,"-o",exe])
        meta["builds"][backend] = dict(build,sha256=checksum(exe))
        for device in args.devices:
            cmd = [exe]
            if device != "cpu":
                base = (args.devices_dir or kit/"runtime/device").resolve()
                lib = base / ("metal.dylib" if device=="metal" else "vulkan.so")
                adk = base / ("statevector-"+device+".adk")
                cmd.extend([device,lib,adk])
                for src in (lib,adk):
                    meta["inputs"][src.name]=checksum(src)
            log, info = sample(cmd)
            assert b"batches=108 rows=324 shapes=3" in log
            if device!="cpu":
                assert b"faults=0" in log and b"submits=117 " in log
            name = f"{backend}-{device}"
            case = meta["cases"][name] = dict(functional=log.decode().splitlines(),run=info)
            print(name,*case["functional"],flush=True)
            if args.bench:
                repeats=[]
                for i in range(args.pairs):
                    ordering = "resident" if i%2 else "fresh"
                    text,run = sample([*cmd,ordering])
                    block = dict(parse(text,device),order=ordering,run=run)
                    dump(out/f"{name}-{i}.json",block)
                    repeats.append(block)
                case["ns_and_bytes"] = evaluate(repeats)
            dump(out/"summary.json",meta)
    print(out)


if __name__=="__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kit",type=Path,required=True)
    p.add_argument("--sysroot",type=Path)
    p.add_argument("--work-dir",type=Path,required=True)
    p.add_argument("--devices-dir",type=Path)
    p.add_argument("--backends",nargs="+",choices=["c","llvm"],default=["llvm","c"])
    p.add_argument("--devices",nargs="+",choices=["cpu","metal","vulkan"],default=["cpu"])
    p.add_argument("--bench",action="store_true")
    p.add_argument("--pairs",type=int,default=6)
    a = p.parse_args()
    if not __debug__ or a.pairs<PROTOCOL["min_pairs"]:
        p.error("enable assertions and supply the minimum paired count")
    a.work_dir.mkdir(exist_ok=True,parents=True)
    suite(a,Path(tempfile.mkdtemp(dir=a.work_dir.resolve(),prefix="sweep-")))
