#!/usr/bin/env python3
"""Choose checked AC1 kernels, publish an offline report and link a native model."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
from ac_abi import Runtime, OBJECTIVES
from ac_bench import choose
from ac_link import emit,exercise
from ac_profile import database,read,trial
from ac_reference import Reference, SYMBOL, validate_graph, chains
from ac_registry import ROOT, Build, REGISTRY, SUFFIX, digest, save
from ac_verify import verify


def bounded(low,high):
    def parse(s):
        val=int(s)
        if not low<=val<=high:
            raise argparse.ArgumentTypeError("expected %d..%d"%(low,high))
        return val
    return parse


def csv(s):
    parts=[item.strip() for item in s.split(",")]
    if not all(parts): raise argparse.ArgumentTypeError("empty item")
    return parts


def cli():
    p=argparse.ArgumentParser(prog="aether-opt",description=__doc__)
    p.add_argument("--version",action="version",version="aether-opt 1 (AC1)")
    modes=p.add_subparsers(dest="mode",required=True)
    for name in ("hardware-info","backends","explain","profiles","inspect-ir","verify","tune","build"):
        q=modes.add_parser(name)
        q.add_argument("--json",action="store_true")
        if name=="profiles":
            q.add_argument("--database",type=Path,required=True)
            io=q.add_mutually_exclusive_group()
            io.add_argument("--export",type=Path)
            io.add_argument("--import",dest="load",type=Path)
            continue
        if name=="explain":
            q.add_argument("report",type=Path)
            q.add_argument("--shape",type=int)
            continue
        if name=="backends": continue
        q.add_argument("--library",type=Path,default=ROOT/"lib"/("libaether_composite."+SUFFIX))
        if name=="hardware-info": continue
        q.add_argument("source",type=Path)
        q.add_argument("--compiler",type=Path)
        q.add_argument("--codegen",type=Path)
        q.add_argument("--sysroot",type=Path)
        q.add_argument("--bin-dir",type=Path,help="kit with aether-device, devicec and runtime/device")
        q.add_argument("--metal",type=Path)
        q.add_argument("--vulkan",type=Path)
        q.add_argument("--output","-o",type=Path,required=True,help="new work and result directory")
        q.add_argument("--symbol",default="ac_model")
        graph=q.add_mutually_exclusive_group(required=True)
        graph.add_argument("--functions",type=csv,help="ordered pointwise chain")
        graph.add_argument("--graph",type=Path,help="one-output DAG in topological order")
        q.add_argument("--backends",type=csv,default=csv("llvm,c,direct-llvm,isa"))
        q.add_argument("--pin",type=csv,help="one exact backend per graph node, disables fusion")
        q.add_argument("--require-all",action="store_true",help="fail if any requested backend lacks a verified single-node implementation")
        q.add_argument("--level",choices=("O0","O1","O2","O3"),default="O3")
        q.add_argument("--sizes",type=csv,default=csv("64,4097"))
        q.add_argument("--offset",type=int,choices=(0,1),default=0)
        q.add_argument("--rounds",type=bounded(3,501),default=31)
        q.add_argument("--warmup",type=bounded(1,100),default=5)
        q.add_argument("--seed",type=bounded(0,2**32-1),default=7129)
        q.add_argument("--memory",type=bounded(4096,2**32),default=64<<20)
        q.add_argument("--budget",type=bounded(1,256),default=64,help="maximum number of attempted implementations")
        q.add_argument("--max-span",type=bounded(1,32),default=4)
        q.add_argument("--search",action="store_true",help="include extra vector widths and unroll factors")
        q.add_argument("--objective",choices=tuple(q for q in OBJECTIVES if q!="energy"),default="latency")
        q.add_argument("--metric",choices=("p50","p95","p99"),default="p50")
        q.add_argument("--deadline",type=bounded(0,2**62),default=0,help="nanoseconds")
        q.add_argument("--beam",type=bounded(1,64),default=16)
        q.add_argument("--hysteresis",type=bounded(0,1000000),default=30000,help="minimum relative improvement in ppm")
        q.add_argument("--ulp",type=bounded(0,64),default=0,help="explicit float device tolerance, default strict")
        q.add_argument("--timeout",type=bounded(1,1800),default=300)
        q.add_argument("--cache",type=Path,help="trusted local compiled objects")
        q.add_argument("--database",type=Path,help="project-local trial store")
        reuse=q.add_mutually_exclusive_group()
        reuse.add_argument("--refresh",action="store_true")
        reuse.add_argument("--offline-match",action="store_true",help="fail on trial cache miss")
    return p


def simplify(doc):
    print("backend trials:",len(doc["candidates"]),"rejections:",len(doc["rejections"]))
    names={c["id"]:c for c in doc["candidates"]}
    for n,item in doc["shapes"].items():
        print("shape",n,item["profile_source"])
        for i,step in enumerate(item["plan"]["steps"]):
            if not step["id"]: continue
            c=names[step["id"]]
            print(" ",i,"+".join(c["functions"]),c["backend"],"width",c["lanes"],
                  "ns",item["measurements"][str(c["id"])]["p50_ns"])
        print(item["plan"]["explanation"].rstrip())
        e=item["execution"]
        print("  linked P50 ns",e["selected"]["timing"]["p50_ns"],"portable",e["portable"]["timing"]["p50_ns"])


def configure(a):
    if (not SYMBOL.fullmatch(a.symbol) or len(a.symbol)>44 or
        a.symbol in ("fallback","baseline","tuned","ac_bundle","ac_plan","ac_host","ac_device","ac_run",
                     "stdint","stddef","stdbool","string","stdlib","stdio","math","assert","time","limits",
                     "errno","inttypes","stdarg")):
        raise ValueError("invalid or reserved model name")
    if a.source.suffix!=".aeth": raise ValueError("expected a standalone Core module (.aeth)")
    if a.objective=="real-time" and not a.deadline: raise ValueError("--deadline is required")
    if a.offline_match and not a.database: raise ValueError("--offline-match needs --database")
    if a.mode in ("verify","inspect-ir") and (a.pin or a.offline_match or a.refresh):
        raise ValueError("--pin and trial selection require tune or build")
    if a.mode=="inspect-ir" and a.require_all:
        raise ValueError("--require-all needs candidate verification")
    if any(name not in REGISTRY for name in a.backends+(a.pin or [])):
        raise ValueError("unknown backend (see aether-opt backends)")
    if a.pin and any(b not in a.backends or b in ("reference","wasm") for b in a.pin):
        raise ValueError("pinned backend must be an enabled native or device implementation")
    a.requested=list(dict.fromkeys(a.backends))
    # One portable baseline always competes and is retained for unknown shapes.
    a.backends=list(dict.fromkeys(["llvm",*a.requested]))
    a.sizes=list(dict.fromkeys(map(int,a.sizes)))
    if not 1<=len(a.sizes)<=32 or not 1<=min(a.sizes)<=max(a.sizes)<=4194240:
        raise ValueError("expected at most 32 distinct positive sizes up to 4194240")
    if 40*max(a.sizes)>a.memory:
        raise ValueError("host calibration arrays exceed --memory, lower --sizes or set a larger budget")
    for key in ("sysroot","source","compiler","codegen","cache","database"):
        if getattr(a,key): setattr(a,key,getattr(a,key).resolve())
    graph=validate_graph(read(a.graph) if a.graph else a.functions)
    if a.pin and len(a.pin)!=len(graph):
        raise ValueError("--pin requires one verified backend per node")
    parts=chains(graph,1 if a.pin else a.max_span)
    # Drop excess fused groups before lowering. Every graph node retains its baseline.
    parts=dict(list(parts.items())[:max(len({n["function"] for n in graph}),a.budget)])
    return graph,parts


def require(c,graph,shape=None):
    """A verifier pass and a successful trial at this shape are distinct."""
    for name in sorted({n["function"] for n in graph}):
        for backend in (c.args.backends if c.args.require_all else ["llvm"]):
            if backend=="reference": continue
            if any(v["verified"] and v["backend"]==backend and v["functions"]==[name]
                   and (shape is None or backend=="wasm" or str(v["id"]) in shape["measurements"])
                   for v in c.candidates):
                continue
            suffix="" if shape is None else " for shape %d"%shape["elements"]
            raise ValueError("no verified %s for %s%s (see rejected.json)"%(backend,name,suffix))


def optimize(a,rt):
    graph,parts=configure(a)
    work=a.output.absolute()
    work.mkdir(parents=True,exist_ok=False)
    c=Build(a,work,rt)
    ref=Reference(c.tree,graph)
    c.analyze(ref,parts)
    shapes={}
    doc=dict(format="aether.competition.1",graph=graph,hardware=rt.hardware,source_sha256=digest(c.source),
             toolchain=c.versions,backends=a.backends,precision=dict(dtype=ref.dtype,max_device_ulp=a.ulp),
             candidates=c.candidates,rejections=c.rejections,shapes=shapes,mode=a.mode,
             graphs=[dict(functions=names,forms={str(int(k)):v for k,v in forms.items()})
                     for names,forms in c.graphs.items()])
    if a.mode!="inspect-ir":
        c.build_all(ref)
        library=c.link()
        verify(c,ref,library)
        try:
            require(c,graph)
            if a.mode in ("tune","build"):
                for n in a.sizes:
                    sh=trial(c,ref,library,n)
                    shapes[str(n)]=sh
                    require(c,graph,sh)
                    choose(c,ref,parts,sh)
                binary,doc["model"]=emit(c,ref,shapes)
                doc["validation"]=exercise(c,ref,binary,shapes)
        except (OSError,ValueError,subprocess.TimeoutExpired) as exc:
            save(work/"rejected.json",dict(doc,reason=str(exc)))
            raise
    save(work/"report.json",doc)
    return doc


def main():
    a=cli().parse_args()
    if a.mode=="explain":
        doc=read(a.report/"report.json" if a.report.is_dir() else a.report)
        if doc.get("format")!="aether.competition.1": raise ValueError("expected an AC1 competition report")
        if a.shape is not None:
            doc["shapes"]={str(a.shape):doc["shapes"][str(a.shape)]}
    elif a.mode=="profiles": doc=database(a)
    elif a.mode=="backends": doc={"abi":1,"backends":[b.describe() for b in REGISTRY.values()]}
    else:
        rt=Runtime(a.library)
        doc=rt.hardware if a.mode=="hardware-info" else optimize(a,rt)
    if a.json or "candidates" not in doc or a.mode=="inspect-ir":
        print(json.dumps(doc,sort_keys=True,indent=None if a.json else 2,allow_nan=False))
    else:
        simplify(doc)


if __name__=="__main__":
    try: main()
    except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError,IndexError,subprocess.TimeoutExpired) as e:
        print("aether-opt:",e,file=sys.stderr)
        sys.exit(2)
