"""Interleaved hardware trials, serial graph costs and conservative selection."""
from array import array
from contextlib import ExitStack
import ctypes as ct
import math
import random
import statistics
import time

from ac_abi import Config,Node,Candidate,Transfer,OBJECTIVES
from ac_reference import inputs,compare
from ac_verify import Device,grouped,check


def summary(values):
    ordered=sorted(values)
    def q(p): return ordered[math.ceil(len(ordered)*p)-1]
    return dict(p50_ns=statistics.median(ordered),p95_ns=q(.95),p99_ns=q(.99),
                min_ns=ordered[0],max_ns=ordered[-1],samples_ns=values)


def cpu_buffers(x,y,off):
    n=len(x)
    mem=[ct.create_string_buffer(4*n+96) for _ in range(3)]
    addr=[((ct.addressof(m)+63)&~63)+off for m,off in zip(mem,(off,off*3,off*7))]
    for p,values in zip(addr,(x,y)):
        ct.memmove(p,values.buffer_info()[0],4*n)
    return mem,addr


def now(call):
    t=time.perf_counter_ns()
    call()
    return time.perf_counter_ns()-t


def measure(build,ref,library,n):
    args,rt=build.args,build.rt
    rnd=random.Random(args.seed+n)
    x,y=inputs(n,args.seed,ref.fp)
    mem,addr=cpu_buffers(x,y,args.offset)
    records={}
    transfers={1:{"upload":[],"read":[]},2:{"upload":[],"read":[]}}
    kernels=ct.CDLL(str(library))
    reps=max(1,min(65536,(1<<16)//n))
    for names,group in grouped(build.candidates).items():
        want=ref.vector(x,y,names)
        with ExitStack() as scopes:
            jobs={}
            device_count=0
            for c in group:
                if not c["verified"] or c["backend"]=="wasm": continue
                key=str(c["id"])
                domain=c["domain"]
                try:
                    if domain:
                        if n>4194240 or (device_count+1)*12*n>args.memory:
                            raise ValueError("calibration memory or device shape limit")
                        d=scopes.enter_context(Device(rt,domain,build.providers[domain],build.work/c["object"],args.memory))
                        d.bind(x,y,ref.kind)
                        d.submit()
                        compare(want,d.read(),ref.fp,args.ulp)
                        device_count+=1
                        jobs[key]=(domain,d)
                    else:
                        fn=getattr(kernels,c["symbol"])
                        ct.memset(addr[2],165,4*n)
                        rt.lib.ac_host_invoke(fn,*addr,n)
                        compare(want,array("I",ct.string_at(addr[2],4*n)),ref.fp,0)
                        jobs[key]=(0,fn)
                except (ValueError,OSError) as exc:
                    build.reject(names,c["backend"],"shape %d: %s"%(n,exc))
            raw={k:[] for k in jobs}
            for round_no in range(-args.warmup,args.rounds):
                order=list(jobs)
                rnd.shuffle(order)
                for key in order:
                    domain,fn=jobs[key]
                    try:
                        if domain:
                            up=now(lambda:fn.upload(0))
                            sample=now(fn.submit)
                            down=now(fn.read)
                            if round_no>=0:
                                transfers[domain]["upload"].append(up)
                                transfers[domain]["read"].append(down)
                        else:
                            ticks=rt.lib.ac_host_time(fn,*addr,n,reps)
                            if ticks==2**64-1: raise ValueError("timer unavailable")
                            sample=ticks/reps
                        if round_no>=0: raw[key].append(sample)
                    except (ValueError,OSError) as exc:
                        build.reject(names,"benchmark","id %s: %s"%(key,exc))
                        del jobs[key]
            for key,(domain,fn) in jobs.items():
                if domain:
                    check_out=compare(want,fn.read(),ref.fp,args.ulp)
                else:
                    ct.memset(addr[2],90,4*n)
                    rt.lib.ac_host_invoke(fn,*addr,n)
                    check_out=compare(want,array("I",ct.string_at(addr[2],4*n)),ref.fp,0)
                if not any(raw[key]): raise ValueError("timer resolution too low")
                records[key]=dict(summary(raw[key]),repeats=1 if domain else reps,
                                  resident=bool(domain),check=check_out)
    if len(mem)!=3: raise RuntimeError("lost benchmark buffers")
    paths={str(d):{k:summary(v) for k,v in measurements.items()}
           for d,measurements in transfers.items() if measurements["read"]}
    return dict(measurements=records,transfers=paths,elements=n,offset=args.offset,
                warmup=args.warmup,rounds=args.rounds,seed=args.seed)


def bound_options(candidates,baseline,by_id,args):
    """AC1 accepts 1024 placements. Keep all fallbacks and respect pins.

    Placements with the same domain, span and admissibility are interchangeable
    for this serial cost model. Keep the cheapest such placement before any
    approximate pruning. When the search space is still large, give every
    node the same opportunity to keep its fastest fused alternatives.
    """
    if len(candidates)<=1024: return candidates
    reserved=[]
    best={}
    for q in candidates:
        if q.id==baseline[q.node]:
            reserved.append(q)
            continue
        if args.pin and by_id[q.id]["backend"]!=args.pin[q.node]: continue
        if args.objective=="deterministic" and not q.flags&8: continue
        key=q.node,q.domain,q.span
        if key not in best or (q.ns,q.id)<(best[key].ns,best[key].id):
            best[key]=q
    rows=[[] for _ in baseline]
    for q in best.values():
        rows[q.node].append(q)
    for row in rows: row.sort(key=lambda q:(q.ns/q.span,q.ns,q.id))
    for rank in range(max(map(len,rows))):
        for row in rows:
            if len(reserved)==1024: return reserved
            if rank<len(row): reserved.append(row[rank])
    return reserved


def choose(build,ref,parts,shape):
    args=build.args
    n=shape["elements"]
    samples=shape["measurements"]
    f="p99_ns" if args.objective=="real-time" else args.metric+"_ns"
    config=Config(OBJECTIVES.index(args.objective),0,args.beam,args.hysteresis,0,0,
                  build.rt.hardware["feature_bits"],1)
    config.memory_limit=args.memory
    config.deadline_ns=args.deadline
    config.x_bytes=config.y_bytes=4*n
    nodes=[Node(v["x"],v["y"],2 if v["no_fuse"] else 0,ref.kind,n*4) for v in ref.graph]
    edges=[]
    for src in range(3):
        for dst in range(3):
            delay=0
            if src!=dst:
                for d,direction in ((src,"read"),(dst,"upload")):
                    if d and str(d) in shape["transfers"]:
                        delay+=math.ceil(shape["transfers"][str(d)][direction][f])
            edges.append(Transfer(delay,0,0))
    candidates=[]
    baseline=[0]*len(nodes)
    for c in build.candidates:
        idx=c["id"]
        if not c["verified"] or str(idx) not in samples: continue
        span=len(c["functions"])
        safe=c["backend"]=="llvm" and span==1
        flags=3|(4 if safe else 0)|(8 if not c["domain"] and c["verification"]["bitwise"] else 0)
        for start in parts[tuple(c["functions"])]:
            if c["domain"] and nodes[start].x==nodes[start].y: continue
            if safe: baseline[start]=idx
            # The public ABI expresses costs in integer nanoseconds.
            # Preserve sub-ns measurements in the report, round up only here.
            latency=max(1,math.ceil(samples[str(idx)][f]))
            candidates.append(Candidate(start,idx,c["domain"],flags,ref.kind,1,c["features"],span,
                                        latency,0,0,0,0))
    if not all(baseline):
        raise ValueError("missing verified portable LLVM fallback for one or more nodes")
    by_id={q["id"]:q for q in build.candidates}
    proposed=len(candidates)
    candidates=bound_options(candidates,baseline,by_id,args)
    previous=baseline
    if not args.pin:
        # A fused standard LLVM chain may be much faster than independent
        # calls. Use its best legal plan as the incumbent as well.
        usual=[q for q in candidates if by_id[q.id]["backend"]=="llvm"]
        try:
            incumbent=build.rt.plan(config,nodes,usual,edges,baseline)
            previous=[step["id"] for step in incumbent["steps"]]
        except ValueError:
            # The full set may still satisfy a budget that these could not.
            pass
    if args.pin:
        selected=[]
        backends={c["id"]:c["backend"] for c in build.candidates}
        for i,backend in enumerate(args.pin):
            local=[q for q in candidates if q.node==i and q.span==1 and backends[q.id]==backend]
            if not local: raise ValueError("pin unavailable at node %d: %s"%(i,backend))
            selected.append(min(local,key=lambda q:q.ns).id)
        previous=selected
        config.flags=1
    plan=build.rt.plan(config,nodes,candidates,edges,previous)
    plan.update(objective=args.objective,metric=f,hysteresis_ppm=args.hysteresis,baseline=baseline,
                placements=proposed,screened=proposed-len(candidates),
                incumbent=previous,policy="pinned" if args.pin else "measured",transfer_ns=[v.fixed_ns for v in edges])
    # Preserve competing costs as well as the winning graph.
    comparison={}
    for name in ["portable","node_local"]:
        if name=="portable": ids=baseline
        else: ids=[min((q for q in candidates if q.node==i and q.span==1),key=lambda q:q.ns).id for i in range(len(nodes))]
        config.flags=1
        try:
            comparison[name]=build.rt.plan(config,nodes,candidates,edges,ids)["totals"]
        except ValueError as exc:
            comparison[name]={"unavailable":str(exc)}
    plan["comparison"]=comparison
    shape["plan"]=plan
    return plan
