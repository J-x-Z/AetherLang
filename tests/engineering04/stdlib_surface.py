"""Compile each host library root in isolation. Linking is tested by consumers."""
import argparse
import json
import os
from pathlib import Path
import platform
import subprocess
import tempfile
import time

from measure import ROOT,checksum


def run(a):
    root=a.sysroot.resolve()
    modules=sorted((root/"stdlib").glob("*.aeth"))
    if not modules:raise SystemExit("no host standard library")
    work=a.work_dir.resolve()
    work.mkdir(parents=True,exist_ok=True)
    d=Path(tempfile.mkdtemp(prefix="modules-",dir=work))
    env=os.environ.copy()
    env.pop("AETHER_PATH",None)
    report=dict(compiler=checksum(a.compiler),host=platform.platform(),modules=len(modules),
                scope="import and emit objects for each applicable target. No foreign linkage or generic instance promise.",
                source="Rust seed" if a.seed else "self-host",unsupported=[],
                cases=[])
    failed=0
    for file in modules:
        src=d/"consumer.aeth"
        src.write_text(f"use {file.stem};\nfn main()->i32{{0}}\n")
        target=[]
        if file.stem=="x86io":
            # The library contains privileged I/O. Always compile for its
            # declared target. Never link into or execute a host application.
            target=["--target","x86_64-unknown-none"]
            src.write_text("#![no_std]\n#![no_main]\nuse x86io::*;\n"
                "#[no_mangle] fn exercise(p:u16){"
                + "".join(f"port_out_u{n}(p,port_in_u{n}(p));" for n in (8,16,32))+"}\n")
        for backend in a.backends:
            if target and not a.seed and backend=="c":
                report["unsupported"].append([file.name,backend,"self-host freestanding requires LLVM"])
                continue
            dest=d/f"{file.stem}-{backend}.o"
            start=time.perf_counter()
            result=subprocess.run([a.compiler.resolve(),"build",src,"--sysroot",root,*target,"--backend",backend,
                                   "-O0","--emit-obj","-o",dest],env=env,cwd=d,capture_output=True,timeout=60)
            row=dict(name=file.name,target=target[-1] if target else "native",sha256=checksum(file),backend=backend,
                     ms=round(1000*(time.perf_counter()-start),3),exit=result.returncode,
                     warnings=result.stderr.count(b"warning:"))
            if result.returncode or not dest.is_file() or not dest.stat().st_size:
                row["error"]=result.stderr.decode(errors="replace").replace(str(root),"$ROOT").replace(str(d),"$WORK")[:1024]
                print("FAIL",backend,file.name,row["error"][:200],flush=True)
                failed+=1
            else:
                row.update(object_sha256=checksum(dest),bytes=dest.stat().st_size)
            report["cases"].append(row)
    report["failed"]=failed
    (work/"stdlib-surface.json").write_text(json.dumps(report,indent=2)+"\n")
    print(len(modules),"library roots",len(report["cases"]),"compiles",len(report["unsupported"]),"unsupported",failed,"failed")
    if failed:raise SystemExit(1)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler",type=Path,required=True)
    p.add_argument("--seed",action="store_true")
    p.add_argument("--sysroot",type=Path,default=ROOT)
    p.add_argument("--work-dir",type=Path,required=True)
    p.add_argument("--backends",nargs="+",choices=["c","llvm"],default=["llvm","c"])
    run(p.parse_args())
