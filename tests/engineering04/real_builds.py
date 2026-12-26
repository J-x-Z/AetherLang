"""Repeat whole and partitioned builds of the actual compiler, JXZ and multi-package consumer."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile

from incremental import parse
from measure import ROOT,checksum
from scale import MIB,deployment,host_setting,modify,traced


def copy_sources(folder,dest):
    for entry in sorted(folder.rglob("*")):
        if entry.suffix not in (".ath",".aeth") and entry.name not in ("Jxz.lock","Jxz.toml"):continue
        if "target" in entry.relative_to(folder).parts:continue
        out=dest/entry.relative_to(folder)
        out.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(entry,out)


def mutate(name,d,case):
    app=d/"verified/app/src/main.aeth"
    if case=="private":
        if name=="aethc-native":
            modify(d/"src/driver.aeth","Usage: aethc [build","Usage: local-aethc [build")
        elif name=="jxz":
            modify(d/"src/main.aeth","JXZ - AetherLang project driver","JXZ - local project driver")
        else:modify(app,"32 slots, cursor 3","32 slots, head 3")
    if case=="public":
        if name=="aethc-native":
            modify(d/"src/driver.aeth","boot_regular_driver(argc:i32","boot_regular_driver(argc:i64")
            modify(d/"src/driver.aeth","boot_platform_entry(argc,argv,true)","boot_platform_entry(argc as i32,argv,true)")
            modify(d/"src/aethc.aeth","boot_regular_driver(argc,argv)","boot_regular_driver(argc as i64,argv)")
        elif name=="jxz":
            modify(d/"src/incremental.aeth","fn full_build()->Incremental {Incremental{jobs:0,",
                   "fn full_build(parallel:u64)->Incremental {Incremental{jobs:parallel,")
            for file in ["main","build"]:modify(d/f"src/{file}.aeth","full_build()","full_build(0)")
        else:
            modify(d/"verified/shape/src/lib.aeth","fn elements(rows:u32,","fn elements(rows:u64,")
            modify(d/"verified/shape/src/lib.aeth","ensures result==rows*columns","ensures result==(rows as u32)*columns")
            modify(d/"verified/shape/src/lib.aeth","16777216] pure {rows*columns}","16777216] pure {(rows as u32)*columns}")
    if case=="generic":
        if name=="jxz":
            modify(d/"stdlib/vec.aeth","if max_len < 4 { required } else { 4 }",
                   "if max_len < 8 { required } else { 8 }")
        elif name=="app":
            # Change the physical layout of a concrete instantiation.
            modify(d/"stdlib/result.aeth","    Ok(T),\n    Err(E),","    Err(E),\n    Ok(T),")
    if case=="lock":(d/("verified/app" if name=="app" else ".")/"Jxz.lock").write_text("JXZ-REGISTRY-LOCK-1\n")


def observe(name,d,exe,env,dirty):
    def call(args,cwd=d):
        r=subprocess.run(list(map(str,args)),cwd=cwd,env=env,capture_output=True,timeout=60)
        if r.returncode:raise RuntimeError((args,r.stderr[:500]))
        return r.stdout
    if name=="app":
        result=call([exe])
        assert result==b"32 slots, "+(b"head" if dirty else b"cursor")+b" 3\n"
    else:
        result=call([exe,"--help"])
        assert (b"local" in result.split(b"\n")[0])==dirty
        if name=="aethc-native":
            # Both newly built compilers must parse their own tree and
            # produce the same module on the same post-edit source.
            call([exe,"build",d/"src/aethc.aeth","--emit-llvm","-o",d/"self.ll"])
            result+=checksum(d/"self.ll").encode()
        else:
            app=d/"verified/app"
            call([exe,"build","--frozen"],app)
            stdout=call([app/"target/app"])
            assert stdout==b"32 slots, cursor 3\n"
            result+=stdout
    return hashlib.sha256(result).hexdigest()


def run(a):
    a.work_dir.mkdir(exist_ok=True,parents=True)
    work=Path(tempfile.mkdtemp(prefix="real-",dir=a.work_dir.resolve()))
    driver=a.jxz.resolve()
    for name in ["aethc-native","jxz","app"]:
        d=work/name
        copy_sources(ROOT/"stdlib",d/"stdlib")
        copy_sources(ROOT/"examples/verified",d/"verified")
        project=d/"verified/app" if name=="app" else d
        if name!="app":
            folder=ROOT/("src_aether/core" if name=="aethc-native" else "jxz/src")
            copy_sources(folder,d/"src")
            main="aethc" if name=="aethc-native" else "main"
            (d/"Jxz.toml").write_text(f"[package]\nname='{name}'\n[build]\nmain='src/{main}.aeth'\n")
        env=dict(os.environ,AETHC=str(a.compiler.resolve()),AETHER_PATH=str(d/"stdlib"),AETHER_BACKEND="llvm",
                 CC=str(Path(shutil.which(os.environ.get("CC","clang"))).absolute()))
        variable,target=host_setting(env,d)
        exe=project/"target"/name
        result=dict(name=name,compiler=checksum(a.compiler),driver=checksum(driver),
                    flags=["-O2","--backend","llvm"],jobs=a.jobs,platform=platform.platform(),results=[])
        outputs=result["results"]
        modes=["cold",*(["warm"]*a.repeats),"private","public"]
        if name!="aethc-native":modes.append("generic")
        modes.extend(["lock","target"])
        dirty=False
        for case in modes:
            mutate(name,d,case)
            if case=="target":env[variable]=target
            if case=="private":dirty=True
            args=[driver,"build","--release","--frozen"]
            stdout,inc=traced([*args,"--incremental","--explain",f"--jobs={a.jobs}"],project,env,1536*MIB)
            cache=parse(stdout)
            if case in ("cold","lock","target"):assert cache["hits"]==0,(case,cache)
            if case=="warm":assert cache["compiled"]==0 and checksum(exe)==outputs[0]["inc_sha256"]
            if case in ("private","public","generic"):assert cache["compiled"]>0,(case,cache)
            if case=="private":assert cache["hits"]>0
            observed=observe(name,d,exe,env,dirty)
            row=dict(case=case,cache=cache,incremental=inc,inc_sha256=checksum(exe),
                     inc_bytes=exe.stat().st_size,deployment=deployment(exe),observed=observed)
            if platform.system()=="Darwin":assert row["deployment"]==("14.0" if case=="target" else "13.0")
            _,full=traced(args,project,env,1536*MIB)
            assert observed==observe(name,d,exe,env,dirty)
            assert row["deployment"]==deployment(exe)
            row.update(full=full,full_sha256=checksum(exe),full_bytes=exe.stat().st_size)
            outputs.append(row)
            print(name,case,cache["hits"],"/",cache["total"],inc["ms"],full["ms"],flush=True)
            dest=a.work_dir/("real-"+name+".json")
            stage=dest.with_suffix(".part")
            stage.write_text(json.dumps(result,indent=2)+"\n")
            stage.replace(dest)

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ["compiler","jxz","work-dir"]:parser.add_argument("--"+key,type=Path,required=True)
    parser.add_argument("--repeats",type=int,default=3,choices=range(1,11))
    parser.add_argument("--jobs",type=int,default=3,choices=range(1,5))
    run(parser.parse_args())
