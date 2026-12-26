"""Turn a validated graph into immutable model tables and a native archive."""
import ctypes as ct
import os
import random
import time

from ac_abi import X, Y, I, Options, Stats, plain
from ac_bench import cpu_buffers,summary
from ac_registry import ROOT, SHARED, SUFFIX, digest
from ac_reference import inputs,compare
from ac_verify import check


def emit(build,ref,shapes):
    ids={c["id"]:c for c in build.candidates if c["verified"] and c["backend"]!="wasm"}
    symbol=build.args.symbol
    work=build.work
    header=work/(symbol+".h")
    header.write_text('#pragma once\n#include "ac_bundle.h"\n#ifdef __cplusplus\nextern "C" {\n#endif\n'
                      'extern const ACBModel '+symbol+';\n#ifdef __cplusplus\n}\n#endif\n')
    lines=['#include "'+header.name+'"']
    used=set()
    def include(c):
        name=c["symbol"]
        if not c["domain"]:
            lines.append("extern void %s(const void *,const void *,void *,uint64_t);"%name)
        else:
            raw=(work/c["object"]).read_bytes()
            lines.append("static const unsigned char %s[]={"%name)
            for i in range(0,len(raw),24):
                lines.append(",".join(map(str,raw[i:i+24]))+",")
            lines.append("};")
        used.add(c["id"])

    def table(label,n,selection):
        i=0
        step={}
        ops=[]
        images={1:[],2:[]}
        while i<len(selection):
            c=ids[selection[i]]
            if c["id"] not in used: include(c)
            span=len(c["functions"])
            if [v["function"] for v in ref.graph[i:i+span]]!=c["functions"] or any(selection[i+1:i+span]):
                raise ValueError("model selection does not cover the checked graph")
            args=ref.graph[i]
            d=c["domain"]
            kernel=0
            if d:
                if c["symbol"] not in images[d]: images[d].append(c["symbol"])
                kernel=images[d].index(c["symbol"])
            def data(x):
                if x==X: return "ACP_X"
                if x==Y: return "ACP_Y"
                return str(step[x])
            ops.append("{%s,%s,%d,%d,%d,3,%s}"%(data(args["x"]),data(args["y"]),d,c["features"],kernel,
                                                  "0" if d else c["symbol"]))
            step[i+span-1]=len(ops)-1
            i+=span
        if i!=len(ref.graph): raise ValueError("truncated selection")
        lines.append("static const ACXStep %s_steps[]={\n%s\n};"%(label,",\n".join(ops)))
        links=[]
        for d,group in images.items():
            if len(group)>5: raise ValueError("device plan exceeds the five-resident-pipeline bound")
            if not group:
                links.append("0")
                continue
            table_name=label+"_adk"+str(d)
            lines.append("static const ACBImage %s[]={%s};"%(table_name,",".join("{%s,sizeof %s}"%(x,x) for x in group)))
            links.append(table_name)
        return "{%d,%s_steps,%d,%d,%d,0,%s,%s}"%(n,label,len(ops),len(images[1]),len(images[2]),*links)

    base=next(iter(shapes.values()))["plan"]["baseline"]
    default=table("fallback",0,base)
    rows=[]
    for i,(n,sh) in enumerate(shapes.items()):
        rows.append(table("size_%d"%i,int(n),[v["id"] for v in sh["plan"]["steps"]]))
    lines.append("static const ACBVariant baseline=%s;"%default)
    lines.append("static const ACBVariant tuned[]={\n%s\n};"%",\n".join(rows))
    lines.append("const ACBModel %s={1,%d,%d,0,UINT64_C(%d),tuned,&baseline};"%
                 (symbol,ref.kind,len(rows),build.rt.hardware["host_tag"]))
    source=work/(symbol+".c")
    source.write_text("\n".join(lines)+"\n")
    inc=ROOT/"include" if (ROOT/"include/ac_bundle.h").is_file() else ROOT/"runtime/composite"
    obj=work/(symbol+".o")
    # Model descriptors are pure data; no translation of the graph to C.
    build.run(build.cc,"-std=c11","-O2","-fPIC","-Wall","-Wextra","-Werror","-I",inc,"-c",source,"-o",obj)
    archive=work/("lib"+symbol+".a")
    objects=[work/ids[k]["object"] for k in sorted(used) if not ids[k]["domain"]]
    build.run(build.llvm/"llvm-ar","rcsD",archive,obj,*objects)
    library=work/(symbol+"-model."+SUFFIX)
    build.run(build.cc,SHARED,obj,*objects,"-o",library)
    return library,dict(symbol=symbol,archive=archive.name,bytes=archive.stat().st_size,
                        sha256=digest(archive),header=header.name,linked=sorted(used))


def exercise(build,ref,library,shapes):
    rt,args=build.rt,build.args
    model_lib=ct.CDLL(str(library))
    model=ct.byref(ct.c_char.in_dll(model_lib,args.symbol))
    lib=rt.lib
    providers=[os.fsencode(build.providers[d]) if build.providers[d].is_file() else None for d in (1,2)]
    for index,shape in enumerate(shapes.values(),1):
        n=shape["elements"]
        x,y=inputs(n,args.seed+81,ref.fp)
        want=ref.vector(x,y)
        live,addresses=cpu_buffers(x,y,args.offset)
        handles={}
        results={}
        try:
            for label in ("selected","portable"):
                options=Options(args.memory,2 if label=="selected" else 1,0,*providers)
                error=I()
                s=lib.acb_open(model,n,ct.byref(options),ct.byref(error))
                if not s:
                    raise ValueError("open %s shape %d failed (%d)"%(label,n,error.value))
                handles[label]=s
                chosen=lib.acb_selection(s,ct.byref(error))
                if chosen!=(index if label=="selected" else 0):
                    raise ValueError("profile selection not reproducible")
                check(lib.acb_run(s,*addresses,n),"run")
                results[label]=dict(selection=chosen,verification=compare(
                    want,array_words(addresses[2],n),ref.fp,args.ulp if chosen else 0))
            gpu=any(v["domain"] for v in shape["plan"]["steps"])
            raw={key:[] for key in handles}
            order=list(handles)
            rng=random.Random(n+args.seed+7)
            for j in range(-args.warmup,args.rounds):
                rng.shuffle(order)
                for label in order:
                    reps=1 if gpu and label=="selected" else max(1,min(32768,(1<<16)//n))
                    start=time.perf_counter_ns()
                    rc=lib.acb_repeat(handles[label],*addresses,n,reps)
                    elapsed=time.perf_counter_ns()-start
                    check(rc,"repeat")
                    if j>=0: raw[label].append(elapsed/reps)
            for label,s in handles.items():
                stats=Stats()
                check(lib.acb_stats(s,ct.byref(stats)),"bundle stats")
                # Independent input/output and exact in-place are both contractual.
                check(lib.acb_run(s,addresses[0],addresses[1],addresses[0],n),"in-place")
                compare(want,array_words(addresses[0],n),ref.fp,args.ulp if label=="selected" else 0)
                ct.memmove(addresses[0],x.buffer_info()[0],4*n)
                results[label].update(timing=summary(raw[label]),runtime=plain(stats))
            shape["execution"]=results
            if len(live)!=3: raise RuntimeError("lost buffers")
        finally:
            for s in handles.values(): lib.acb_close(s)
    # An uncalibrated shape must use the portable graph or explicitly fail.
    n=next(i for i in range(1,len(shapes)+2) if str(i) not in shapes)
    options=Options(args.memory,0,0,None,None)
    error=I()
    s=lib.acb_open(model,n,ct.byref(options),ct.byref(error))
    if not s: raise ValueError("failed to create portable fallback")
    try:
        reason=I()
        if lib.acb_selection(s,ct.byref(reason))!=0 or reason.value!=-201:
            raise ValueError("unexpected fallback for an uncalibrated shape")
        x,y=inputs(n,83,ref.fp)
        mem,addr=cpu_buffers(x,y,1)
        check(lib.acb_run(s,*addr,n),"fallback")
        compare(ref.vector(x,y),array_words(addr[2],n),ref.fp,0)
    finally: lib.acb_close(s)
    options.flags=2
    s=lib.acb_open(model,n,ct.byref(options),ct.byref(error))
    if s or error.value!=-201:
        if s: lib.acb_close(s)
        raise ValueError("require-match accepted uncalibrated size")
    return dict(fallback_n=n,refused_without_fallback=True,reason=error.value)


def array_words(address,n):
    from array import array
    return array("I",ct.string_at(address,4*n))
