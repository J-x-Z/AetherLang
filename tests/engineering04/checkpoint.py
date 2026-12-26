"""Measure FP64 AD recomputation separately from fault-injected allocator runs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import statistics
import subprocess

from measure import ROOT, build, checksum, sample

SRC=ROOT/"tests/regressions/learning04"
SHIM=SRC/"checkpoint_alloc.c"
SOURCE=SRC/"checkpoint.aeth"


def instrument(compiler,d,backend,clang,sanitize,fault):
    mode="checkpoint_fault" if fault else "checkpoint"
    exe=d/("meter-"+mode)
    src=d/(mode+(".c" if backend=="c" else ".ll"))
    _,emit=sample([compiler,"build",SRC/(mode+".aeth"),"--sysroot",ROOT,
                   "--backend",backend,"-O0","--emit-"+backend,"-o",src])
    flags=["-O2","-ffp-contract=off"]
    if sanitize:
        flags.extend(["-fsanitize=address,undefined","-fno-sanitize-recover=all"])
    macros=[]
    if backend=="c":
        macros=["-D"+s+"=replay_"+s for s in ("malloc","calloc","realloc","free")]
    else:
        # Rewrite exact allocator symbols, including declarations. Compile the
        # meter separately so the C library and sanitizer are never redirected.
        ir,n=re.subn(r"@(malloc|calloc|realloc|free)\(",r"@replay_\1(",src.read_text())
        if not n:
            raise RuntimeError("no allocator symbols")
        src.write_text(ir)
    obj=exe.with_suffix(".o")
    _,cc=sample([clang,*flags,*macros,"-c",src,"-o",obj])
    _,link=sample([clang,*flags,obj,SHIM,"-lm","-o",exe])
    return exe,dict(emit=emit,cc=cc,link=link,sha256=checksum(exe))


def meter(exe,args):
    p=subprocess.run([exe,*args],capture_output=True,timeout=90)
    match=re.fullmatch(rb"replay_heap (\d+) (\d+) 0\s*",p.stderr)
    if p.returncode or not match:
        raise RuntimeError((exe,p.returncode,p.stdout[-120:],p.stderr[:1400]))
    return p.stdout,dict(peak_requested_bytes=int(match[1]),calls=int(match[2]),live_after=0)


def check(compiler,d,backend,a,reference):
    d.mkdir(parents=True,exist_ok=True)
    exe=d/"run"
    meta=build(compiler,SOURCE,exe,backend)
    measured,m_info=instrument(compiler,d,backend,a.clang,a.sanitize,False)
    fault,f_info=instrument(compiler,d,backend,a.clang,a.sanitize,True)
    lines,counters=meter(fault,[])
    rollback=[int(k) for k in re.findall(rb"rollback \d (\d+)\n",lines)]
    if len(rollback)!=3 or rollback[0]!=rollback[2] or min(rollback)<3:
        raise RuntimeError(("allocation fault coverage",lines))
    results={"saved":{},"checkpoint":{}}
    cases=[("saved",[],128,198),("checkpoint",["checkpoint"],8,18)]
    for name,args,stride,nodes in cases:
        raw,_=sample([exe,*args,"hex","partials"])
        head,values=raw.split(b"\n",1)
        words=head.decode().split()
        if (words[:5]!=["replay","96","4096",str(stride),str(nodes)]
            or len(words)!=9 or len(values.splitlines())!=4096 or len(values.split())!=8192):
            raise RuntimeError(("invalid gradient dump",words))
        signature=dict(loss_dotw_dotx_gw0=words[5:],partials=8192,
                       hex_sha256=hashlib.sha256(values).hexdigest())
        if reference and reference!=signature:
            raise RuntimeError(("derivatives differ",reference,signature))
        reference.update(signature)
        observed,heap=meter(measured,args)
        if observed.strip()!=head:
            raise RuntimeError(("meter changed result",head,observed))
        results[name]=dict(stride=stride,nodes=nodes,heap=heap,output=head.decode(),samples=[])
    if results["checkpoint"]["heap"]["peak_requested_bytes"]>=results["saved"]["heap"]["peak_requested_bytes"]:
        raise RuntimeError("96-layer checkpoint example did not reduce requested heap")
    for i in range(a.repeats+1):
        for name,args,_,_ in (cases if i%2==0 else cases[::-1]):
            output,run=sample([exe,*args])
            if output.decode().strip()!=results[name]["output"]:
                raise RuntimeError("numerical drift")
            if i:
                results[name]["samples"].append(run)
            else:
                results[name]["warmup"]=run
    for row in results.values():
        row["median_ms"]=statistics.median(v["ms"] for v in row["samples"])
    return dict(build=meta,instrumented=m_info,fault_build=f_info,fault_heap=counters,
                rejected_per_sweep=rollback,**results)


def main(a):
    work=a.work_dir.resolve()
    runs={}
    signature={}
    for driver,compiler in [("self",a.compiler),("seed",a.seed)]:
        if not compiler:
            continue
        for backend in a.backends:
            tag=driver+"-"+backend
            r=check(compiler.resolve(),work/tag,backend,a,signature)
            runs[tag]=r
            for name in ("saved","checkpoint"):
                row=r[name]
                print(tag,name,row["heap"]["peak_requested_bytes"],"B",row["median_ms"],"ms")
    report=dict(runs=runs,shared_result=signature,host=platform.platform(),cpu=platform.machine(),
                layers=96,width=4096,threads=1,precision="f64",sanitizer_flags=a.sanitize,
                compiler_flags="-O2",workload="forward, VJP x3, JVP x2, analytic oracle and small edge cases",
                measurement="wall ms, new process, one warm-up per mode then alternating order; RSS includes startup",
                meter="separate O0 emission + clang -O2. Requested bytes from generated allocator calls only",
                allocator=checksum(SHIM),fault_source=checksum(SRC/"checkpoint_fault.aeth"),
                library=checksum(ROOT/"stdlib/autodiff.aeth"),
                clang=subprocess.check_output([a.clang,"--version"],text=True).splitlines()[0])
    (work/"checkpoint.json").write_text(json.dumps(report,indent=2)+"\n")


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--compiler",required=True,type=Path)
    p.add_argument("--seed",type=Path)
    p.add_argument("--work-dir",required=True,type=Path)
    p.add_argument("--clang",default=os.environ.get("CLANG","clang"))
    p.add_argument("--repeats",type=int,choices=range(1,101),default=5)
    p.add_argument("--backends",nargs="+",choices=["c","llvm"],default=["c","llvm"])
    p.add_argument("--sanitize",action="store_true")
    main(p.parse_args())
