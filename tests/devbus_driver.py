#!/usr/bin/env python3
"""Check the capability-scoped POSIX driver and an optional unprivileged Linux guest."""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile

root=Path(__file__).resolve().parents[1]
p=argparse.ArgumentParser(description=__doc__)
p.add_argument("--compiler",type=Path,required=True)
p.add_argument("--selfhost",type=Path)
p.add_argument("--work-dir",type=Path,required=True)
p.add_argument("--linux",type=Path,help="trusted x86-64 bzImage with initramfs and serial support")
args=p.parse_args()
args.work_dir.mkdir(exist_ok=True,parents=True)
out=Path(tempfile.mkdtemp(prefix="block-",dir=args.work_dir.resolve()))
print(out,flush=True)
src=root/"tests/regressions/devbus/block.aeth"
rows=[]
env={**os.environ, "TMPDIR":str(out)}
def run(cmd):
    result=subprocess.run(list(map(str,cmd)),cwd=out,env=env,timeout=80,capture_output=True,text=True,errors="replace")
    rows.append(dict(command=result.args,status=result.returncode,stderr=result.stderr,stdout=result.stdout))
    (out/"results.json").write_text(json.dumps(rows,indent=2)+"\n")
    if result.returncode:
        raise RuntimeError((result.args,result.stdout[-480:],result.stderr[-720:]))
    return result.stdout

for role,path in [("seed",args.compiler),("self",args.selfhost)]:
    if not path:
        continue
    for backend in ["c","llvm"]:
        exe=out/(role+"-"+backend)
        run([path.resolve(),"build",src,"--sysroot",root,"--backend",backend,"-O2","-o",exe])
        output=run([exe])
        assert "writes=1 reads=4 epoch=92 short=5 cancel=ok append=denied" in output,output
        print(exe.name,output.strip())

if args.linux:
    # Build a private, in-memory root. No host shares, disks or network.
    archive=bytearray()
    def member(name,mode,data=b"",rdev=(0,0)):
        fields=(len(archive)+1,mode,0,0,1,0,len(data),0,0,*rdev,len(name)+1,0)
        archive.extend(("070701"+"".join(f"{k:08x}" for k in fields)+name+"\0").encode("ascii"))
        archive.extend(bytes((-len(archive))%4))
        archive.extend(data)
        archive.extend(bytes((-len(archive))%4))
    arch="x86_64-linux-musl"
    cc=["zig","cc","-target",arch,"-static","-O2","-s"]
    run([*cc,src.with_name("init.c"),"-o","init"])
    run([args.compiler.resolve(),src,"--sysroot",root,"--target","x86_64-unknown-linux-musl",
         "--backend","llvm","-O2","--emit-obj","-o","block.o"])
    run([*cc,"block.o","-o","probe"])
    member("dev",stat.S_IFDIR|0o755)
    member("dev/console",stat.S_IFCHR|0o600,rdev=(5,1))
    member("tmp",stat.S_IFDIR|0o1777)
    for name in ("init","probe"):
        member(name,stat.S_IFREG|0o755,(out/name).read_bytes())
    member("TRAILER!!!",0)
    (out/"root.gz").write_bytes(gzip.compress(archive,mtime=0))
    image=args.linux.resolve(strict=True)
    (out/"kernel.sha256").write_text(hashlib.sha256(image.read_bytes()).hexdigest()+"\n")
    serial=run(["qemu-system-x86_64","-machine","pc,accel=tcg","-cpu","max","-smp","1","-m","384M",
                "-no-reboot","-nodefaults","-display","none","-nic","none","-serial","stdio",
                "-kernel",image,"-initrd","root.gz","-append","console=ttyS0 quiet rdinit=/init panic=1"])
    (out/"guest.log").write_text(serial)
    assert "ABUS block uid=65534 writes=1 reads=4 epoch=92 short=5 cancel=ok append=denied" in serial,serial[-640:]
    assert "ABUS Linux exit=0\n" in serial
    print(serial[-350:])
