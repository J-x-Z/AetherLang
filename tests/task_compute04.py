"""Check task_queue against Core CPU events, deterministic faults and optional physical Metal."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
FIX=ROOT/"tests/task_compute04"
LOADER=ROOT/"runtime/compute/loader.c"
PLATFORM=ROOT/"runtime/tasks/platform.c"
FIELDS=("epoch id slot kind status requested progress units bytes admitted started ended "
        "backend device sequence peak attempts submitted completed polls waits error native "
        "vm pc steps spent draws bits defined measurements resets requests delivered replies yields").split()
TAGS={"gemm":3,"quantum":3,"quantum_cancel":4,"fuel":8,"invalid_image":6,"ring":3,"quantum_loss":7,
      "before_start":4,"expired":5,"drain":4,"alias":6,"partial":8,"lost_before_start":7,
      "lost_running":7,"retained":3}
FAULT={"event_error":6,"event_timeout":5,"pending_cancel":4,"broken_wait":8,
       "lost_before_start":7,"lost_running":7}
QUANTUM={"shared_quantum","quantum","quantum_cancel","quantum_loss","fuel","invalid_image","ring"}


def check(ok,context):
    if not ok:
        raise AssertionError(context)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dump(path,report):
    path.write_text(json.dumps(report,indent=2,ensure_ascii=False,allow_nan=False)+"\n")


def product(a,b):
    return [sum(a[i*2+k]*b[k*2+j] for k in range(2)) for i in range(2) for j in range(2)]


def measurement(seed):
    # The first H |0> draw has probability 1/2. No simulator output is used.
    x=(seed+2654435769)&0xffffffff
    x=((x^(x>>16))*2146121005)&0xffffffff
    x=((x^(x>>15))*2221713035)&0xffffffff
    word=x^(x>>16)
    return int(((word>>9)+.5)/8388608 >= .5)


def verify(stdout,mode):
    rows={}
    data={}
    device={}
    queue={}
    adapter=None
    shared={}
    for line in stdout.splitlines():
        k,*fields=line.split()
        if k=="task":
            name,*numbers=fields
            check(len(numbers)==len(FIELDS) and name not in rows,line)
            rows[name]=dict(zip(FIELDS,map(int,numbers)))
        elif k=="data":
            data[fields[0]]=list(map(float,fields[1:]))
        elif k=="device":
            check(len(fields)==7,line)
            device=dict(zip("backend id submitted observed failed live peak".split(),map(int,fields)))
        elif k=="queue":
            queue=dict(zip("admitted retired peak".split(),map(int,fields)))
        elif k=="shared":
            shared=dict(zip("retired peak submitted observed live".split(),map(int,fields)))
        elif k=="adapter":
            adapter=" ".join(fields)
        else:
            raise AssertionError(line)
    injected=mode=="fixture"
    expected=dict(FAULT if injected else TAGS)
    if mode=="metal":
        expected.update(shared_cpu=3,shared_gpu=7,shared_quantum=3)
        check(shared["retired"]==3 and 0<shared["peak"]<=65536 and
              shared["submitted"]==shared["observed"]==1 and shared["live"]==0,shared)
    check({tag:r["status"] for tag,r in rows.items()}==expected,rows)
    def expect(tag,**wanted):
        actual={k:rows[tag][k] for k in wanted}
        check(actual==wanted,(tag,wanted,actual))

    # A submitted command is counted once, even if the owner requests
    # cancellation after issue, or the first wait is inconclusive.
    issued=completed=0
    ids=set()
    backend=1 if mode=="cpu" else 2
    check(device["backend"]==backend and device["live"]==0 and device["peak"]>0,device)
    check((adapter and device["id"]!=0) if mode=="metal" else (not adapter and not device["id"]),device)
    for tag,r in rows.items():
        key=(r["epoch"],r["id"])
        check(key not in ids and r["id"] and r["epoch"] and r["bytes"]>0,r)
        ids.add(key)
        check(r["admitted"]<=r["ended"] and
              (not r["started"] or r["admitted"]<=r["started"]<=r["ended"]),r)
        check(r["completed"]==r["progress"]<=r["submitted"]<=r["attempts"]<=r["units"],r)
        if r["status"]==3:
            check(r["completed"]==r["units"] and not r["error"] and not r["requested"],r)
        if tag in QUANTUM:
            expect(tag,kind=3,backend=1,device=0,units=1)
            check(r["steps"]<=r["spent"] and r["draws"]==r["measurements"]+r["resets"],r)
            check(r["replies"]<=r["delivered"]<=r["requests"],r)
        elif tag=="shared_cpu":
            expect(tag,kind=1,backend=1,device=0,submitted=1,completed=1,epoch=205)
        else:
            expect(tag,kind=backend,backend=backend,device=device["id"])
            check(r["bytes"]>=r["units"]*48 and r["peak"]<=device["peak"],r)
            issued+=r["submitted"]
            completed+=r["completed"]
    check(issued==device["submitted"]==device["observed"]==completed+device["failed"],device)
    check(device["failed"]==int(injected),device)
    main={i for epoch,i in ids if epoch==201}
    check(queue["admitted"]==queue["retired"]==len(main) and
          main==set(range(1,len(main)+1)) and 0<queue["peak"]<=1048576,queue)
    expect("lost_before_start",submitted=0,attempts=0,started=0)
    expect("lost_running",submitted=1,completed=1,requested=7,units=2)
    if injected:
        expect("event_error",submitted=1,completed=0,error=11,native=77)
        expect("event_timeout",submitted=1,completed=1,requested=5)
        timeout=rows["event_timeout"]
        check(timeout["ended"]-timeout["admitted"]>=50,timeout)
        expect("pending_cancel",submitted=1,completed=1,requested=4,polls=1)
        expect("broken_wait",submitted=1,completed=1,error=11,waits=2)
        check(data=={"fixture":[9]*4},data)
    else:
        a,b=[1,2,3,4],[5,6,7,8]
        ab=product(a,b)
        reference={"product":ab,"chain":product(ab,a),"retained":ab}
        if mode=="metal":
            reference["shared"]=ab
            expect("shared_gpu",requested=7,submitted=1,completed=1,epoch=205,units=2)
            expect("shared_quantum",epoch=205,vm=103,measurements=1,draws=2,steps=10,requests=2,replies=2,
                   bits=measurement(1)|2)
            trio=[rows["shared_"+k] for k in ("cpu","gpu","quantum")]
            check(max(r["started"] for r in trio)<=min(r["ended"] for r in trio),trio)
        check(data==reference,data)
        expect("gemm",attempts=2,submitted=2,completed=2,sequence=2,polls=1)
        check(rows["gemm"]["waits"]>=1,rows["gemm"])
        expect("drain",submitted=1,completed=1,requested=4,units=2)
        expect("partial",submitted=1,attempts=2,completed=1,units=2,error=12)
        expect("alias",submitted=0,attempts=1,completed=0,error=12)
        expect("before_start",started=0,attempts=0)
        expect("expired",started=0,attempts=0)
        expect("retained",submitted=1,epoch=204)
        observed=measurement(1)
        expect("quantum",vm=103,steps=10,spent=10,pc=10,bits=observed|2,defined=7,
               measurements=1,resets=1,yields=1,requests=2,delivered=2,replies=2)
        expect("ring",vm=103,steps=144,measurements=70,resets=70,draws=140,waits=3)
        expect("fuel",vm=104,error=21,steps=4,spent=4,draws=1,bits=observed)
        expect("invalid_image",pc=3,submitted=0,error=11,measurements=0)
        for tag in ("quantum_cancel","quantum_loss"):
            expect(tag,vm=105,requests=1,delivered=1,replies=0,draws=1,bits=observed,steps=6)
        check(rows["quantum"]["slot"]==rows["quantum_cancel"]["slot"],"slot not reused")
    return dict(tasks=rows,data=data,device=device,queue=queue,adapter=adapter,shared=shared)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler",type=Path,required=True)
    parser.add_argument("--work-dir",type=Path,required=True)
    parser.add_argument("--backends",nargs="+",choices=["llvm","c"],default=["llvm"])
    parser.add_argument("--metal",action="store_true",help="require a real macOS Metal provider")
    parser.add_argument("--sanitize",action="store_true",help="run ASan and UBSan on CPU and fault cases")
    args=parser.parse_args()
    if args.metal and sys.platform!="darwin":
        parser.error("--metal requires macOS")
    out=args.work_dir.resolve()
    out.mkdir(parents=True,exist_ok=True)
    if any(out.iterdir()):
        parser.error("use a new or empty --work-dir")
    compiler=args.compiler.resolve()
    cc=os.getenv("CC","clang")
    report={"status":"started","compiler":str(compiler),"sha256":sha(compiler),"platform":platform.platform(),
            "source":{},"commands":[],"runs":{}}
    for name in ("stdlib/task*.aeth","stdlib/compute*.aeth","stdlib/vqpu.aeth","stdlib/qisa.aeth",
                 "stdlib/qregister.aeth","stdlib/quantum.aeth","runtime/tasks/platform.c","runtime/compute/loader.c",
                 "runtime/compute/provider.h","runtime/metal/*.m","tests/regressions/compute/fault_provider.c",
                 "tests/task_compute04.py","tests/task_compute04/*"):
        for f in ROOT.glob(name):
            if f.is_file():
                report["source"][str(f.relative_to(ROOT))]=sha(f)
    report_path=out/"tasks.json"
    def run(label,cmd):
        start=time.monotonic()
        command=list(map(str,cmd))
        proc=subprocess.run(command,cwd=ROOT,text=True,capture_output=True,timeout=120,
                            env={**os.environ,"TMPDIR":str(out),"ASAN_OPTIONS":"halt_on_error=1",
                                 "UBSAN_OPTIONS":"halt_on_error=1:print_stacktrace=1"})
        report["commands"].append(dict(name=label,command=command,exit=proc.returncode,stdout=proc.stdout,
                                       stderr=proc.stderr,seconds=time.monotonic()-start))
        check(proc.returncode==0,(label,proc.returncode,proc.stdout[-500:],proc.stderr[-1200:]))
        return proc.stdout
    try:
        report["version"]=run("version",[compiler,"--version"]).strip()
        if shutil.which("git") and (ROOT/".git").exists():
            report["commit"]=run("commit",["git","rev-parse","HEAD"]).strip()
        loader=out/"loader.o"
        host=out/"platform.o"
        run("compute loader",[cc,"-std=c11","-O2","-c",LOADER,"-o",loader])
        run("portable clock and thread host",[cc,"-std=c11","-O2","-c",PLATFORM,"-o",host])
        suffix=".dylib" if sys.platform=="darwin" else (".dll" if os.name=="nt" else ".so")
        fixture=out/("fault"+suffix)
        shared=["-dynamiclib"] if sys.platform=="darwin" else ["-shared","-fPIC"]
        run("fault fixture",[cc,"-std=c11","-O2",*shared,FIX/"provider.c","-o",fixture])
        links=[] if sys.platform=="darwin" else (["-l","ws2_32"] if os.name=="nt" else ["-l","dl","-l","pthread","-l","m"])
        metal=out/"metal.dylib"
        if args.metal:
            run("Metal provider",[cc,"-O2","-fobjc-arc","-dynamiclib",ROOT/"runtime/metal/provider.m",
                  ROOT/"runtime/metal/bridge.m","-framework","Metal","-framework","Foundation","-o",metal])
        source=FIX/"driver.aeth"
        run("check",[compiler,"check",source,"--sysroot",ROOT])
        report["objects"]={p.name:sha(p) for p in [loader,host,fixture,*([metal] if args.metal else [])]}
        def exercise(exe,label,hardware):
            cases=[("cpu",[]),("fixture",[fixture])]
            if hardware:
                cases.append(("metal",[metal]))
            report["objects"][exe.name]=sha(exe)
            for mode,argv in cases:
                name=label+"-"+mode
                raw=run(name,[exe,mode,*argv])
                row=verify(raw,mode)
                report["runs"][name]=row
                print(name,len(row["tasks"]),"receipts",row["adapter"] or mode,row["device"],flush=True)
        for backend in args.backends:
            exe=out/("driver-"+backend+(".exe" if os.name=="nt" else ""))
            run("build "+backend,[compiler,"build",source,"--sysroot",ROOT,"--backend",backend,"-O2",
                                  "--link-object",loader,"--link-object",host,*links,"-o",exe])
            exercise(exe,backend,args.metal)
        if args.sanitize:
            generated=out/"driver.c"
            exe=out/"driver-sanitized"
            run("emit C",[compiler,"build",source,"--sysroot",ROOT,"--backend","c","--emit-c","-o",generated])
            run("ASan UBSan",[cc,"-O0","-std=gnu11","-fno-builtin","-gline-tables-only","-fno-omit-frame-pointer",
                             "-fsanitize=address,undefined",generated,LOADER,PLATFORM,*links,"-o",exe])
            exercise(exe,"sanitized",False)
        report["status"]="passed"
    except Exception as exc:
        report.update(status="failed",error=str(exc))
        raise
    finally:
        dump(report_path,report)
        print(report["status"],report_path)


if __name__=="__main__":
    main()
