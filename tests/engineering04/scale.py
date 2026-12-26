"""Fixed, nonempty code workloads and real projects. Build inputs never touch a live checkout."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import tempfile
import time

from incremental import parse
from measure import ROOT,checksum

MIB=1024**2
FIXED=(10_000,100_000,500_000,1_000_000)
MASK=(1<<32)-1

def ledger(d,lines):
    """Exactly lines nonempty source lines, every emitted function is called."""
    count=max(1,lines//10000)
    main=["use ops::{value,pick};","extern \"C\"{fn printf(s:*u8,...)->i32;}"]
    main.extend(f"use chunk{i}::replay{i};" for i in range(count))
    main.extend(["fn main(argc:i32,argv:**u8)->i32{","let mut x:u32=argc as u32;"])
    main.extend(f"x=replay{i}(x);" for i in range(count))
    main.extend(["x+=value(4);","x+=pick(5 as u32,17 as u32);",'printf("%u\\n",x);',"0","}"])
    ops=["fn adjust(x:u32)->u32{x+1}","pub fn value(x:u32)->u32{adjust(x as u32)+2}",
         "pub fn pick<T>(a:T,b:T)->T{a}"]
    source=d/"app/src"
    source.mkdir(parents=True)
    (d/"ops/src").mkdir(parents=True)
    (d/"ops/Jxz.toml").write_text("[package]\nname='ops'\nversion='1.0.0'\n")
    (d/"app/Jxz.toml").write_text("[package]\nname='ledger'\n[dependencies]\nops={path='../ops'}\n")
    remaining=lines-len(main)-len(ops)
    def save(p,data):
        p.write_text("\n".join(data)+"\n")
    api=d/"ops/src/lib.aeth"
    save(api,ops);save(source/"main.aeth",main)
    values=[1,4];n=0;calls=0
    strides={10000:7,100000:17,500000:61,1000000:127}
    step=strides[lines]
    for i in range(count):
        size=remaining//count+int(i<remaining%count)
        functions=(size+499)//500
        operations=size-4-5*functions
        data=[]
        for j in range(functions):
            data.extend([f"fn step{j}(x:u32)->u32{{","let mut v:u32=x;"])
            for _ in range(operations//functions+int(j<operations%functions)):
                k=(n*37+17)%12289+1
                op="+" if n%step else ("^" if n%(step*5) else "*")
                for a,v in enumerate(values):
                    values[a]=(v+k if op=="+" else v^k if op=="^" else v*k)&MASK
                data.append(f"v{op}={k};")
                n+=1
            data.extend(["v","}"])
        data.extend([f"pub fn replay{i}(x:u32)->u32{{","let mut v:u32=x;"])
        data.extend(f"v=step{j}(v);" for j in range(functions))
        data.extend(["v","}"])
        assert len(data)==size
        calls+=functions+1
        save(source/f"chunk{i}.aeth",data)
    files=sorted(d.rglob("*.aeth"))
    h=hashlib.sha256()
    for f in files:h.update(f.read_bytes())
    assert sum(f.read_bytes().count(b"\n") for f in files)==lines
    return dict(kind="ledger",lines=lines,source_sha256=h.hexdigest(),modules=len(files),operations=n,
                functions=calls+4,non_add_stride=step,inputs=[1,4],before_adjustment=values),api

def traced(args,cwd,env,cap,seconds=300):
    """Wall includes invocation. Sample external RSS and sum descendants, never use that sum as PSS."""
    import psutil
    available=psutil.virtual_memory().available
    if available<cap+768*MIB:
        raise RuntimeError(f"preflight: available {available}, reserve {cap+768*MIB}")
    start=time.perf_counter()
    peaks={};total=0;ticks=0
    with tempfile.TemporaryFile() as stdout,tempfile.TemporaryFile() as stderr:
        p=subprocess.Popen(list(map(str,args)),cwd=cwd,env=env,start_new_session=True,stdout=stdout,stderr=stderr)
        try:
            root=psutil.Process(p.pid)
            while p.poll() is None:
                current=0;ticks+=1
                try:
                    for proc in [root,*root.children(recursive=True)]:
                        try:
                            with proc.oneshot():
                                amount=proc.memory_info().rss
                                name=proc.name()
                            current+=amount
                            peaks[name]=max(amount,peaks.get(name,0))
                        except psutil.NoSuchProcess:pass
                except psutil.NoSuchProcess:pass
                total=max(total,current)
                if current>cap or time.perf_counter()-start>seconds or psutil.virtual_memory().available<768*MIB:
                    raise RuntimeError(("budget",current,cap,seconds))
                try:p.wait(timeout=.025)
                except subprocess.TimeoutExpired:pass
        finally:
            if p.poll() is None:
                os.killpg(p.pid,signal.SIGKILL);p.wait()
        elapsed=time.perf_counter()-start
        stdout.seek(0);stderr.seek(0)
        output,err=stdout.read(),stderr.read()
        if p.returncode:raise RuntimeError((args,p.returncode,output[-900:],err[:1500]))
    return output,dict(ms=round(elapsed*1000,3),rss_samples=ticks,process_max_bytes=peaks,
                       sampled_tree_peak_bytes=total,cap_bytes=cap,available_before=available,
                       warnings=err.count(b"warning:"))

def host_setting(env,d):
    # A real target/ABI change without requiring a second computer.
    if platform.system()=="Darwin":
        before="13.0"
        after="14.0"
        env["MACOSX_DEPLOYMENT_TARGET"]=before
        return "MACOSX_DEPLOYMENT_TARGET",after
    # Linux builds use a different, explicit CPU target in a private driver.
    cpu="-march=x86-64" if platform.machine()=="x86_64" else "-mcpu=generic"
    driver=d/"target-cc"
    driver.write_text('#!/bin/sh\nexec "$NATIVE_CC" '+cpu+' "$@"\n')
    driver.chmod(0o755)
    env["NATIVE_CC"]=env["CC"]
    return "CC",str(driver)

def deployment(exe):
    if platform.system()!="Darwin":return None
    info=subprocess.check_output(["otool","-l",exe])
    return re.search(rb"\bminos (\S+)",info).group(1).decode()

def modify(file,before,after):
    s=file.read_text()
    assert s.count(before)==1,(file,before)
    file.write_text(s.replace(before,after))

def snapshot(exe,outputs):
    for argc,expected in zip((1,4),outputs):
        actual=subprocess.check_output([exe,*(["x"]*(argc-1))],timeout=30)
        assert actual==f"{expected}\n".encode(),(actual,expected)
    return dict(bytes=exe.stat().st_size,sha256=checksum(exe),deployment=deployment(exe))

def synthetic(a,work,lines,env,save):
    d=work/f"ledger{lines}"
    record,api=ledger(d,lines)
    root=d/"app";exe=root/"target/ledger";env=env.copy()
    change,target=host_setting(env,d)
    cap=min(a.max_rss_mib,1024+int(lines*.0035))*MIB
    arena=1536 if lines>=500000 else 256
    env["JXZ_ARENA_MIB"]=str(arena)
    if lines==1000000:
        import psutil
        if psutil.virtual_memory().available<cap+768*MIB:
            raise RuntimeError("insufficient memory for million-line workload")
        # Reproduce the former ceiling on the same input, including a
        # positive recovery and all subsequent dirty/clean comparisons.
        denied=subprocess.run([a.jxz,"check","--frozen"],cwd=root,env={**env,"JXZ_ARENA_MIB":"512"},
                              timeout=120,capture_output=True)
        assert denied.returncode==1 and b"arena budget" in denied.stderr,denied.stderr[:600]
        record["old_budget_rejected"]=True
    record.update(arena_mib=arena,flags=["-O0","--backend","llvm"],results=[])
    before=record["before_adjustment"]
    add=12
    for case in ["cold",*(["warm"]*a.repeats),"private","public","generic","lock","target"]:
        if case=="private":modify(api,"x+1","x+3");add+=2
        if case=="public":modify(api,"value(x:u32)","value(x:u64)")
        if case=="generic":modify(api,"->T{a}","->T{b}");add+=12
        if case=="lock":(root/"Jxz.lock").write_text("JXZ-REGISTRY-LOCK-1\n")
        if case=="target":env[change]=target
        outputs=[(x+add)&MASK for x in before]
        base=[a.jxz,"build","--frozen"]
        stdout,inc=traced([*base,"--incremental",f"--jobs={a.jobs}","--explain"],root,env,cap)
        state=parse(stdout)
        image=snapshot(exe,outputs)
        if case in ("cold","lock","target"):assert state["hits"]==0,(case,state)
        if case=="warm":
            assert state["compiled"]==0 and image==record["results"][0]["inc_image"]
        if case in ("private","generic","public"):assert 0<state["compiled"]<state["total"],(case,state)
        if platform.system()=="Darwin":assert image["deployment"]==("14.0" if case=="target" else "13.0")
        _,full=traced(base,root,env,cap)
        clean=snapshot(exe,outputs)
        assert clean["deployment"]==image["deployment"]
        item=dict(case=case,expected=outputs,cache=state,inc_image=image,full_image=clean,
                  incremental=inc,full=full,api=checksum(api))
        record["results"].append(item)
        save(record)
        print(lines,case,state["hits"],"/",state["total"],inc["ms"],full["ms"],flush=True)
    return record

def run(a):
    import psutil
    if not (1<=a.jobs<=4 and 1<=a.repeats<=10 and 1024<=a.max_rss_mib<=6144):
        raise ValueError("jobs 1..4, repeats 1..10, tree RSS budget 1024..6144 MiB")
    a.work_dir=a.work_dir.resolve();a.work_dir.mkdir(exist_ok=True,parents=True)
    work=Path(tempfile.mkdtemp(prefix="scale-",dir=a.work_dir))
    a.compiler=a.compiler.resolve();a.jxz=a.jxz.resolve()
    env=dict(os.environ,AETHER_PATH=str(ROOT/"stdlib"),AETHER_BACKEND="llvm",AETHC=str(a.compiler),
             CC=str(Path(shutil.which(os.environ.get("CC","clang"))).absolute()))
    info=dict(compiler=checksum(a.compiler),jxz=checksum(a.jxz),platform=platform.platform(),
              memory_bytes=psutil.virtual_memory().total,cc=subprocess.check_output([env["CC"],"--version"],text=True),
              repeats=a.repeats,jobs=a.jobs,rss="25 ms nominal sampling of process tree, sum double-counts shared pages")
    for n in a.sizes:
        dest=a.work_dir/f"scale-{n}.json"
        def save(data):
            tmp=dest.with_suffix(".part")
            tmp.write_text(json.dumps({**info,**data},indent=2)+"\n")
            tmp.replace(dest)
        synthetic(a,work,n,env,save)

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ["compiler","jxz","work-dir"]:parser.add_argument("--"+key,type=Path,required=True)
    parser.add_argument("--sizes",type=int,nargs="+",choices=FIXED,default=[10000])
    parser.add_argument("--repeats",type=int,default=3)
    parser.add_argument("--jobs",type=int,default=3)
    parser.add_argument("--max-rss-mib",type=int,default=4608)
    run(parser.parse_args())
