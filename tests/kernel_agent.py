#!/usr/bin/env python3
"""Run one ABUS service test on the host and in x86_64/AArch64 guests."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

root=Path(__file__).resolve().parents[1]
kernel=root/"examples/kernel"
p=argparse.ArgumentParser(description=__doc__)
p.add_argument("--seed",type=Path,required=True)
p.add_argument("--selfhost",type=Path)
p.add_argument("--work-dir",type=Path,required=True)
p.add_argument("--qemu",action="store_true",help="require both machines and LLVM tools")
args=p.parse_args()
args.work_dir.mkdir(parents=True,exist_ok=True)
work=Path(tempfile.mkdtemp(prefix="agent-",dir=args.work_dir.resolve()))
report={"passed":False,"commands":[],"checks":[]}
expected="ABUS v=1 bytes=64 read=4 denied=3 completed=385 stale=4 epoch=10"
print(work,flush=True)


def tool(name):
    directory=os.getenv("AETHER_LLVM_PREFIX") or os.getenv("LLVM_SYS_211_PREFIX")
    if directory:
        full=Path(directory)/"bin"/name
        if full.is_file():
            return full
    return shutil.which(name) or name


def run(cmd,status=0):
    cmd=list(map(str,cmd))
    r=subprocess.run(cmd,cwd=work,env={**os.environ,"TMPDIR":str(work)},capture_output=True,text=True,timeout=20)
    report["commands"].append(dict(command=cmd,exit=r.returncode,stderr=r.stderr,stdout=r.stdout))
    if r.returncode!=status:
        raise AssertionError((cmd,r.returncode,r.stderr[-700:],r.stdout[-500:]))
    return r.stdout


def test(role,compiler,target,backend,opt):
    name=f"{role}-{target}-{backend}-O{opt}"
    obj=work/(name+".o")
    cc=tool("clang")
    cmd=[compiler,kernel/"agent.aeth","--backend",backend,"--sysroot",root,f"-O{opt}"]
    if target!="host":
        cmd+=["--target",target,"--cc",cc]
    run([*cmd,"--emit-obj","-o",obj])
    if target=="host":
        exe=work/name
        run([os.getenv("CC","clang"),root/"tests/regressions/devbus/entry.c",obj,"-o",exe])
        output=run([exe]).strip()
        assert output==expected,output
    else:
        arm=target.startswith("aarch64")
        ir=obj.with_suffix(".ll")
        run([*cmd,"--emit-llvm","-o",ir])
        text=ir.read_text()
        assert "noredzone" in text and f'target triple = "{target}"' in text
        if arm:
            assert "+strict-align" in text
        missing={x.split()[-1] for x in run([tool("llvm-nm"),"-u",obj]).splitlines()}
        assert "guest_putc" in missing and missing<={"guest_putc","memset","memmove","memcpy"},missing
        elf=obj.with_suffix(".elf")
        script=kernel/"virt64.ld" if arm else root/"examples/kernel.ld"
        run([tool("ld.lld"),"-T",script,target+"-boot.o",obj,target+"-memory.o","-o",elf])
        assert not run([tool("llvm-nm"),"-u",elf]).strip()
        symbols=run([tool("llvm-nm"),"-n",elf])
        for sym in ("kernel_main","_start","aether_agent_boot_v1","guest_putc"):
            assert re.search(r" T "+sym+"$",symbols,re.M),sym
        for sym,alignment in [("pages",4096),("stack_top",16)]:
            address=re.search(r"^([\da-fA-F]+) \S "+sym+"$",symbols,re.M)
            assert address and int(address[1],16)%alignment==0
        headers=run([tool("llvm-readobj"),"--sections","--file-headers",elf])
        assert ("EM_AARCH64" if arm else "EM_X86_64") in headers
        assert all("Name: "+s+" " in headers for s in [".text",".rodata",".bss"])
        assert ".interp" not in headers and ".dynamic" not in headers
        common=["-nodefaults","-display","none","-serial","stdio","-no-reboot","-smp","1"]
        if arm:
            output=run(["qemu-system-aarch64","-machine","virt,accel=tcg","-cpu","cortex-a72","-m","64M",
                        *common,"-kernel",elf]).strip()
            assert output==expected+"\nA64 00000000",output
        else:
            image=obj.with_suffix(".bin")
            run([tool("llvm-objcopy"),"-O","binary",elf,image])
            output=run(["qemu-system-x86_64","-machine","pc,accel=tcg","-m","32M",*common,
                        "-device","isa-debug-exit,iobase=0xf4,iosize=4","-kernel",image],33).strip()
            assert output==expected,output
    report["checks"].append(dict(name=name,sha256=hashlib.sha256(obj.read_bytes()).hexdigest(),serial=output))
    print(name,output.splitlines()[0],flush=True)


try:
    targets=[]
    if args.qemu:
        targets=["x86_64-unknown-none","aarch64-unknown-none"]
        for target in targets:
            arm=target.startswith("aarch64")
            cpu=["-mstrict-align"] if arm else ["-DAETHER_BOOT_SSE2","-mno-red-zone"]
            for name,src in [("boot","virt64_boot.S" if arm else "agent_boot.S"),("memory","memory.c")]:
                run([tool("clang"),"--target="+target,*cpu,"-ffreestanding","-fno-stack-protector","-O2",
                     "-c",kernel/src,"-o",target+"-"+name+".o"])
    for role,path in [("seed",args.seed),("self",args.selfhost)]:
        if path:
            for backend in ("c","llvm"):
                test(role,path.resolve(),"host",backend,2)
            for target in targets:
                for level in (0,2):
                    test(role,path.resolve(),target,"llvm",level)
    report["passed"]=True
finally:
    (work/"results.json").write_text(json.dumps(report,indent=2)+"\n")
