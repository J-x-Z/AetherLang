"""Exercise real Linux syscalls on a diskless QEMU guest. No host networking or downloads."""
import argparse
import base64
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess
import time
from types import SimpleNamespace

from measure import ROOT,checksum
from cross_hosted import ARM,X64,Test,language_flags
from training import CONFIG,reference_forward,unpack

ARCH={"amd64":(X64,"pc","max","ttyS0"),"arm64":(ARM,"virt","cortex-a72","ttyAMA0")}


def initramfs(files,output):
    # A newc character-device entry supplies the initial console without
    # mknod, root, a shared host mount or a writable block device.
    entries={name:(stat.S_IFDIR|0o755,b"",0,0) for name in ("dev","proc","tmp","sys")}
    entries["dev/console"]=(stat.S_IFCHR|0o600,b"",5,1)
    for name,value in files.items():
        assert not name.startswith("/") and ".." not in Path(name).parts
        for parent in Path(name).parents:
            if str(parent)!=".":
                entries[str(parent)]=(stat.S_IFDIR|0o755,b"",0,0)
        data=value.read_bytes() if isinstance(value,Path) else value
        entries[name]=(stat.S_IFREG|0o755,data,0,0)
    buf=bytearray()
    for i,(name,(mode,data,major,minor)) in enumerate([*sorted(entries.items()),("TRAILER!!!",(0,b"",0,0))],1):
        path=name.encode()+b"\0"
        meta=(i,mode,0,0,1,1,len(data),0,0,major,minor,len(path),0)
        buf.extend(b"070701"+"".join(f"{x:08x}" for x in meta).encode()+path)
        buf.extend(bytes(-len(buf)%4))
        buf.extend(data)
        buf.extend(bytes(-len(buf)%4))
    output.write_bytes(gzip.compress(buf,compresslevel=1,mtime=0))


def boot(arch,assets,work,files,script,timeout):
    target,machine,cpu,console=ARCH[arch]
    isa=target.split("-")[0]
    binaries=assets/arch
    kernel,=(binaries/"boot").glob("vmlinuz*")
    busy=binaries/"usr/bin/busybox"
    libs=binaries/"usr/lib"/f"{isa}-linux-gnu"
    ld="lib64/ld-linux-x86-64.so.2" if arch=="amd64" else "lib/ld-linux-aarch64.so.1"
    files.update({"bin/busybox":busy,ld:libs/Path(ld).name,"init":script,"aether-test-ramdisk":b""})
    for name in ("libc.so.6","libdl.so.2","librt.so.1","libm.so.6","libpthread.so.0"):
        files["lib/"+name]=libs/name
    ram=work/"guest.cpio.gz"
    initramfs(files,ram)
    qemu=shutil.which("qemu-system-"+isa)
    assert qemu
    cmd=[qemu,"-machine",machine+",accel=tcg","-cpu",cpu,"-m","768M","-smp","2",
         "-nodefaults","-display","none","-monitor","none","-no-reboot","-nic","none","-serial","stdio",
         "-kernel",kernel,"-initrd",ram,"-append",f"console={console} quiet panic=1 rdinit=/init"]
    start=time.monotonic()
    log=work/"console.log"
    with log.open("wb") as out:
        run=subprocess.run(cmd,stdin=subprocess.DEVNULL,stdout=out,stderr=subprocess.STDOUT,timeout=timeout)
    raw=log.read_text(errors="replace")
    assert run.returncode==0 and "AETHER-LINUX-PASS" in raw.splitlines(),raw[-1400:]
    return dict(console=raw.splitlines(),arch=arch,elapsed=time.monotonic()-start,
                kernel=kernel.name,kernel_sha256=checksum(kernel),busybox=checksum(busy),libc=checksum(libs/"libc.so.6"),
                image=checksum(ram),emulator=subprocess.check_output([qemu,"--version"],text=True).splitlines()[0],
                target=target,physical=False,network="internal loopback only")


def program(t,target,name,src,backend):
    tool=[t.zig,"cc","-target",target.replace("-unknown","")]
    cmd=[t.compiler,"build",ROOT/src,"--sysroot",ROOT,"--target",target,"--backend",backend,"-O2"]
    if backend=="c":
        t.run(*cmd,"--emit-c","-o",name+".c")
        t.run(*tool,*language_flags("c"),"-O2","-c",name+".c","-o",name+".o")
    else:
        t.run(*cmd,"--cc",t.cc,"--emit-obj","-o",name+".o")
    t.run(*tool,"-s",name+".o","-lm","-lpthread","-o",name)
    return t.work/name


def build(arch,work,args):
    target=ARCH[arch][0]
    t=Test(SimpleNamespace(work_dir=work,compiler=args.compiler,seed=None,qemu=False,cc=args.cc,zig=args.zig))
    files={}
    for name in ("server","client"):
        t.service(target,name)
        for backend in ("c","llvm"):
            files[f"bin/{name}-{backend}"]=work/f"{target}-{name}-{backend}"
    files["bin/aethc-native"]=program(t,target,"aethc-native","src_aether/core/aethc.aeth","c")
    files["bin/jxz"]=program(t,target,"jxz","jxz/src/main.aeth","llvm")
    for backend in ("c","llvm"):
        files[f"bin/train-{backend}"]=program(t,target,"train-"+backend,"examples/learning/train.aeth",backend)
    t.run(t.compiler,"build",ROOT/"jxz/src/main.aeth","--sysroot",ROOT,"--target",target,
          "--backend","llvm","-O0","--emit-llvm","-o","expected.ll")
    return files


def check_service(lines,work,backend):
    records=[json.loads(line) for line in lines if line.startswith("{")]
    models={}
    for line in lines:
        if line.startswith("AETHER-MODEL "):
            _,kind,body=line.split()
            path=work/f"trained-{backend}-{kind}.anm"
            path.write_bytes(base64.b64decode(body,validate=True))
            info=unpack(path)
            assert info["kind"]==int(kind) and info["dataset"]==1 and not info["checkpoint"]
            models[int(kind)]=path
    assert set(models)=={1,3}
    measurements=[r for r in records if "measurement" in r]
    assert [(r["kind"],r["measurement"],r["shots"]) for r in measurements]==[
        (1,"exact",0),(3,"exact",0),(3,"joint",32768)]
    assert all(r["n"]==128 and math.isfinite(r["loss"]) for r in measurements)
    replies=[r for r in records if "status" in r]
    assert [r["status"] for r in replies]==[
        "queued","ok","queued","ok","switched","queued","ok","invalid","queued","timeout",
        "cancelling","queued","cancelled","stale","draining","closed"], replies
    ready,=[r for r in records if "host" in r]
    assert ready["host"]=="127.0.0.1" and ready["workers"]==2 and ready["queue"]==16
    queued=[r for r in replies if r["status"]=="queued"]
    assert len({r["id"] for r in queued})==5 and all(r["epoch"]==ready["epoch"] for r in queued)
    terminal=[r for r in replies if r["status"] in ("ok","timeout","cancelled")]
    assert [r["id"] for r in queued]==[r["id"] for r in terminal]
    assert [r["completed"] for r in terminal]==[2,2,2,0,0]
    assert replies[-1]==dict(status="closed",submitted=5,released=5,terminal=5,bytes=0)
    errors=[]
    for i,kind in enumerate((1,3,3)):
        r=terminal[i]
        assert r["version"]==queued[i]["version"]==(1 if kind==1 else 2)
        expected=[reference_forward(models[kind],0.,y) for y in (.5,-.5)]
        assert len(r["p"])==2 and len(r["z"])==2*r["width"]==2*len(expected[0][1])
        expected_values=[p for p,z in expected]+[x for p,z in expected for x in z]
        for a,b in zip(r["p"]+r["z"],expected_values):
            assert abs(a-b)<=CONFIG["limits"]["browser_probability"]
            errors.append(abs(a-b))
    return dict(models={k:checksum(v) for k,v in models.items()},max_abs=max(errors),
                scores=measurements,host=ready,replies=replies)


def run(arch,assets,work,files):
    binaries={f:checksum(v) for f,v in files.items()}
    for sub in ("stdlib","src_aether/core","jxz/src","examples/verified"):
        for p in sorted((ROOT/sub).rglob("*")):
            if p.suffix in (".aeth",".ath",".toml") and "target" not in p.relative_to(ROOT).parts:
                files["tree/"+p.relative_to(ROOT).as_posix()]=p
    raw=boot(arch,assets,work,files,Path(__file__).with_name("linux_init.sh").read_bytes(),180)
    lines=raw.pop("console")
    isa=ARCH[arch][0].split("-")[0]
    assert any(s.startswith("Linux ") and s.endswith(" "+isa) for s in lines)
    assert "AETHER-LINUX-EXIT 0" in lines and "AETHER-WORKSPACE" in lines
    version,=[s.split()[1] for s in lines if s.startswith("aethc ")]
    assert "jxz "+version in lines
    # Native deliberately leaves the libc family unspecified. An explicit
    # target must reproduce the entire cross artifact byte for byte.
    explicit=(work/"expected.ll").read_bytes()
    native=explicit.replace((isa+"-unknown-linux-gnu").encode(),(isa+"-unknown-linux").encode(),1)
    expected={"self.c":checksum(work/"aethc-native.c"),"explicit.ll":hashlib.sha256(explicit).hexdigest(),
              "package.ll":hashlib.sha256(native).hexdigest()}
    for name,digest in expected.items():
        assert digest+"  /tmp/"+name in lines,(name,digest)
    c=lines.index("AETHER-RUN c")
    llvm=lines.index("AETHER-RUN llvm")
    reports={"c":check_service(lines[c:llvm],work,"c"),"llvm":check_service(lines[llvm:],work,"llvm")}
    assert reports["c"]["models"]==reports["llvm"]["models"]
    for left,right in zip(reports["c"]["scores"],reports["llvm"]["scores"]):
        for key in ("loss","correct","circuits","shots"):
            assert left[key]==right[key]
    raw.update(version=version,artifacts=binaries,inside_guest=expected,workspace="frozen check",
               clang_in_guest=False,services=reports)
    (work/"linux.json").write_text(json.dumps(raw,indent=2)+"\n")
    print(arch,version,"compiler and JXZ, two models and two services, max abs",max(
          row["max_abs"] for row in reports.values()),flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for opt in ("compiler","work-dir","linux-dir"):
        p.add_argument("--"+opt,type=Path,required=True)
    p.add_argument("--arches",nargs="+",choices=ARCH,default=list(ARCH))
    p.add_argument("--zig",default="zig")
    p.add_argument("--cc",default=os.getenv("AETHER_DEBUG_CC","clang"))
    args=p.parse_args()
    assert __debug__
    for arch in args.arches:
        work=args.work_dir.resolve()/arch
        print("Building",arch,flush=True)
        files=build(arch,work,args)
        run(arch,args.linux_dir.resolve(),work,files)


if __name__=="__main__":
    main()
