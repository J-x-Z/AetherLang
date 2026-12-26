#!/usr/bin/env python3
"""Check the Aether planner against independent CPU-only event timelines."""
import argparse
import ctypes as ct
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import time

from plan_ref import X, Y, NONE, best, score

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
U, V = ct.c_uint32, ct.c_uint64


def fields(s, t):
    return [(k, t) for k in s.split()]


class Config(ct.Structure):
    _fields_ = (fields("objective flags beam hysteresis_ppm input_domain output_domain features alignment", U)
                +fields("memory_limit deadline_ns compile_divisor", V)+[("queue_ns", V*3)]
                +fields("latency_weight energy_weight memory_weight x_bytes y_bytes", V))


class Node(ct.Structure):
    _fields_ = fields("x y flags contract", U)+fields("bytes", V)


class Candidate(ct.Structure):
    _fields_ = fields("node id domain flags contract alignment features span", U)+fields(
        "ns scratch energy_pj dispatch_ns compile_ns", V)


class Transfer(ct.Structure):
    _fields_ = fields("fixed_ns ns_per_kib pj_per_kib", V)


class Choice(ct.Structure):
    _fields_ = fields("id domain span flags", U)+fields("start_ns finish_ns transfer_ns", V)


class Result(ct.Structure):
    _fields_ = fields("flags n visited pruned rejected groups transfers switches", U)+fields(
        "cost latency_ns period_ns peak energy_pj transfer_ns", V)


def array(kind, values):
    return (kind*len(values))(*values)


def verify(condition, detail):
    if not condition:
        raise ValueError(detail)


def run(lib, cfg, nodes, options, edges, ids=None, status=0):
    out = (Choice*len(nodes))()
    result = Result()
    rc = lib.acp_plan(ct.byref(cfg), array(Node,nodes), len(nodes), array(Candidate,options),
                      len(options), array(Transfer,edges), array(U,ids) if ids else None,
                      out, ct.byref(result))
    verify(rc == status, (rc, status, len(nodes), len(options)))
    return out, result


def compare(out, result, expected):
    tie, metrics, timeline = expected
    ids = [v.id for v in out]
    actual = {k: getattr(result,k) for k in metrics}
    verify(actual == metrics and ids == tie[-1], (actual, metrics, ids, tie[-1]))
    times = [(v.start_ns,v.finish_ns,v.transfer_ns) for v in out if v.id]
    verify(times == timeline, (times, timeline))


def small(lib, cases):
    rng = random.Random(0xace471)
    totals = {"graphs": cases, "feasible": 0, "infeasible": 0, "fused_groups": 0, "parallel": 0}
    for case in range(cases):
        n = rng.randint(1,6)
        objective = case % 7
        cfg = Config(objective, 4+2*(case%2), 0, 0, rng.randrange(3), rng.randrange(3), 0, 16)
        if case%6==0:
            cfg.memory_limit = rng.randint(700,17000)
        if objective==5 or case%11==1:
            cfg.deadline_ns = rng.randint(300,1600)
        cfg.compile_divisor = rng.randint(1,100)
        cfg.queue_ns[:] = [rng.randrange(90) for _ in range(3)]
        cfg.latency_weight, cfg.energy_weight, cfg.memory_weight = 2, 1, 3
        cfg.x_bytes, cfg.y_bytes = (6400, 580) if case%3==0 else (0, 0)
        nodes, options = [], []
        def add(i, ident, domain, span):
            options.append(Candidate(i,ident,domain,15,7,8,0,span,rng.randint(1,125),
                                     rng.randrange(300),rng.randint(1,90),rng.randrange(30),rng.randrange(200)))
        for i in range(n):
            choices = [X, Y, NONE, *range(i)]
            x = i-1 if i and rng.randrange(4) else X
            y = x if rng.randrange(4)==0 else rng.choice(choices)
            flags = rng.choice([0,0,0,0,1,2])
            nodes.append(Node(x,y,flags,7,rng.randint(1,4700)))
            for domain in range(3):
                add(i,domain+1,domain,1)
            if i+1<n:
                add(i,10,rng.randrange(3),2)
            if i+2<n:
                add(i,11,rng.randrange(3),3)
        rng.shuffle(options)
        edges = [Transfer(rng.randrange(31), rng.randrange(20), rng.randrange(5)) for _ in range(9)]
        expected = best(cfg, nodes, options, edges)
        try:
            out, metrics = run(lib,cfg,nodes,options,edges,status=-2 if expected is None else 0)
            if expected is None:
                totals["infeasible"] += 1
            else:
                compare(out,metrics,expected)
                verify(metrics.flags == 1, metrics.flags)
                totals["feasible"] += 1
                totals["parallel"] += case%2
                totals["fused_groups"] += sum(v.span>1 for v in out)
        except ValueError as exc:
            raise ValueError(f"oracle discrepancy, case {case}: {exc}") from exc
    return totals


def limits(lib):
    cfg = Config()
    nodes = [Node(X, X, 0, 0, 16)]
    edges = [Transfer(30,0,0)]*9
    a, b = Candidate(0,1,0,7,0,1,0,1,101), Candidate(0,2,0,3,0,1,0,1,100)
    for field, value, reason in [("flags",0,1),("flags",1,2),("contract",1,3),
                                 ("features",1,4),("alignment",8,5),("ns",0,8)]:
        k = Candidate.from_buffer_copy(a)
        setattr(k,field,value)
        verify(lib.acp_filter(ct.byref(cfg),array(Node,nodes),1,ct.byref(k))==reason, field)
    for ppm, expected in [(10000,1), (9000,2)]:
        cfg.hysteresis_ppm = ppm
        out,r = run(lib,cfg,nodes,[a,b],edges,[1])
        verify(out[0].id==expected and bool(r.flags&4)==(expected==1), "hysteresis")
    cfg.flags = 1
    out,r = run(lib,cfg,nodes,[a,b],edges,[1])
    verify(out[0].id==1 and r.visited==0 and r.flags&16, "fixed plan")
    a.flags=1
    run(lib,cfg,nodes,[a,b],edges,[1],-5)
    cfg.flags=0
    out,r=run(lib,cfg,nodes,[a,b],edges,[1])
    verify(out[0].id==2 and r.flags&8 and r.rejected==1, "ineligible previous")
    a.flags=7
    cfg.flags=8
    verify(run(lib,cfg,nodes,[a,b],edges)[0][0].id==1, "safe filter")
    cfg.flags=0
    run(lib,cfg,nodes,[a,a],edges,status=-1)
    run(lib,cfg,[Node(0,NONE,0,0,16)],[a],edges,status=-1)
    a.compile_ns=2**64-50
    run(lib,cfg,nodes,[a],edges,status=-7)
    a.compile_ns=0
    cfg.memory_limit=15
    run(lib,cfg,nodes,[a,b],edges,status=-2)
    cfg=Config()
    nodes += [Node(0,NONE,0,0,16),Node(0,1,0,0,16)]
    k=Candidate(0,3,0,3,0,1,0,2,3)
    verify(lib.acp_filter(ct.byref(cfg),array(Node,nodes),3,ct.byref(k))==6, "additional reader")
    cfg.flags=1
    run(lib,cfg,nodes[:2],[k],edges,[3,1],-5)
    out,r=run(lib,cfg,nodes[:2],[k],edges,[3,0])
    verify(out[1].id==0 and out[0].span==2 and r.peak==16, "fused temporary")
    # Two domains in flight. The later, shorter reader must not retire a
    # shared value until the earlier reader on the other domain is done.
    cfg=Config(0,2)
    nodes=[Node(X,Y,0,0,2048),Node(0,0,0,0,17),Node(0,0,0,0,20),Node(2,Y,0,0,200)]
    options=[Candidate(i,1,d,3,0,1,0,1,t) for i,(d,t) in enumerate([(0,1),(1,500),(2,3),(2,4)])]
    compare(*run(lib,cfg,nodes,options,edges), best(cfg,nodes,options,edges))


def large(lib):
    cfg=Config(0,2,12)
    edges=[Transfer(15,1,1)]*9
    nodes=[Node(i-1 if i else X, Y,0,0,4096) for i in range(128)]
    options=[Candidate(i,d+1,d,15,0,1,0,1,10+(i+d)%13,256,9) for i in range(128) for d in range(3)]
    out,r=run(lib,cfg,nodes,options,edges)
    sequence=[options[3*i+v.id-1] for i,v in enumerate(out)]
    compare(out,r,score(cfg,nodes,sequence,edges))
    verify(r.flags&2 and r.pruned and r.visited<=12*len(options),"unbounded search")
    ids=[v.id for v in out]
    times={}
    for mode, flag in [("beam",2),("fixed",3)]:
        cfg.flags=flag
        start=time.perf_counter_ns()
        for _ in range(3):
            check,stats=run(lib,cfg,nodes,options,edges,ids if flag==3 else None)
            verify([v.id for v in check]==ids and stats.cost==r.cost,mode)
        times[mode]=(time.perf_counter_ns()-start)//3
    cfg.flags=4
    run(lib,cfg,nodes,options,edges,status=-3)
    # With width 1 the cheapest first node forces a transfer into the
    # second node, exceeding 32 bytes. Only the CPU fallback survives.
    nodes=[Node(i-1 if i else NONE,NONE,0,0,16) for i in range(17)]
    options=[Candidate(i,d+1,1 if not i and d else 0,3 if d else 7,0,1,0,1,1 if d else 10)
             for i in range(17) for d in range(2)]
    cfg=Config(0,0,1,memory_limit=32)
    out,stats=run(lib,cfg,nodes,options,edges)
    verify(stats.flags&8 and all(v.id==1 for v in out),"lost safe fallback")
    return dict(nodes=128,candidates=384,visited=r.visited,pruned=r.pruned,cost=r.cost,
                peak=r.peak,mean_host_ns=times)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler",default=os.environ.get("AETHC","aethc-native"))
    p.add_argument("--cc",default=os.environ.get("CC","clang"))
    p.add_argument("--backend",choices=["llvm","c","both"],default="both")
    p.add_argument("--library",type=Path)
    p.add_argument("--include",type=Path,default=ROOT/"runtime/composite")
    p.add_argument("--work-dir",type=Path,required=True)
    p.add_argument("--cases",type=int,default=96)
    a=p.parse_args()
    if not 1<=a.cases<=1000:
        p.error("--cases must be 1..1000")
    out=a.work_dir.resolve()
    out.mkdir(parents=True,exist_ok=True)
    verify(not any(out.iterdir()),"choose a new or empty --work-dir")
    apple=sys.platform=="darwin"
    report={"status":"ok","scope":"synthetic DAG costs, no hardware execution","backends":{}}
    def build(*cmd):
        return subprocess.run(list(map(str,cmd)),cwd=ROOT,check=True,text=True,stdout=subprocess.PIPE,
                              env=dict(os.environ,TMPDIR=str(out)),timeout=120).stdout
    modes=["library"] if a.library else (["llvm","c"] if a.backend=="both" else [a.backend])
    for backend in modes:
        dst=out/backend
        dst.mkdir()
        obj=a.library.resolve() if a.library else dst/"plan.o"
        if not a.library:
            build(shutil.which(a.compiler) or a.compiler,"build",ROOT/"stdlib/comp_plan.aeth",
                  "--sysroot",ROOT,"--backend",backend,"-O2","--emit-obj","-o",obj)
        cli=dst/"explain"
        build(a.cc,"-std=c11","-O2","-Wall","-Wextra","-Werror","-I",a.include.resolve(),
              HERE/"plan.c",obj,"-o",cli)
        explanation=build(cli)
        print(explanation,end="")
        shared=dst/("plan.dylib" if apple else "plan.so")
        symbols=[("-Wl,-u,_" if apple else "-Wl,-u,")+s for s in ("acp_abi","acp_plan","acp_filter","acp_explain")]
        build(a.cc,"-dynamiclib" if apple else "-shared",*symbols,obj,"-o",shared)
        lib=ct.CDLL(str(shared))
        verify(lib.acp_abi()==1,backend)
        lib.acp_plan.argtypes=[ct.POINTER(Config),ct.POINTER(Node),U,ct.POINTER(Candidate),U,
                               ct.POINTER(Transfer),ct.POINTER(U),ct.POINTER(Choice),ct.POINTER(Result)]
        lib.acp_filter.argtypes=[ct.POINTER(Config),ct.POINTER(Node),U,ct.POINTER(Candidate)]
        limits(lib)
        evidence=dict(explain=explanation,small=small(lib,a.cases),large=large(lib))
        print(backend,evidence["small"],evidence["large"],flush=True)
        report["backends"][backend]=evidence
    (out/"results.json").write_text(json.dumps(report,indent=2,sort_keys=True)+"\n")


if __name__=="__main__":
    main()
