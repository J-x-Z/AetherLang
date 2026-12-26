"""Cross-link two real libwayland peers, exercise them under isolated Linux."""
import argparse
import json
from pathlib import Path
import os
import shutil
import subprocess

from scanner import HERE, ARCH, ROOT, INIT, SOURCES, libs, boot, checksum
from cross_hosted import language_flags


def exercise(a):
    arch=a.arch
    target=ARCH[arch][0]
    # trixie libwayland uses glibc 2.38+ entry points. Match the ramdisk's
    # 2.41 for linking the test peers, independent of the SDK's ABI floor.
    ztarget=target.replace("-unknown","")+".2.41"
    base=a.reference/arch/"usr"
    work=a.work_dir.resolve()
    work.mkdir(parents=True,exist_ok=False)
    zig=shutil.which(a.zig)
    assert zig
    records=[]
    def run(*cmd):
        cmd=list(map(str,cmd))
        records.append(cmd)
        (work/"commands.json").write_text(json.dumps(records,indent=2)+"\n")
        subprocess.run(cmd,check=True,cwd=work)
    if a.sdk:
        native=a.sdk/"include"
    else:
        native=ROOT/"runtime/surface"
    gen=work/"generated"
    run(a.tool,"wayland","generate",*SOURCES,"--out",gen)
    files=libs(arch,a.reference,["libwayland-client.so.0","libwayland-server.so.0","libffi.so.8"])
    shared=list(files.values())
    cc=[zig,"cc","-target",ztarget,"-std=c11","-O2","-UNDEBUG","-I",native,"-I",gen]
    objects=[]
    units=[HERE/name for name in ("wayland_linux.c","reference_client.c","reference_server.c")]
    units.append(gen/"protocol.c")
    if not a.sdk:
        units.extend(native/name for name in ("transport.c","transport_posix.c","wayland_io.c"))
    for src in units:
        obj=work/(src.stem+".o")
        run(*cc,"-Wall","-Wextra","-Werror","-I",base/"include","-c",src,"-o",obj)
        objects.append(obj)
    script=INIT
    backends=["sdk"] if a.sdk else a.backends.split(",")
    for backend in backends:
        inputs=[]
        if a.sdk:
            inputs=[a.sdk/"lib"/("libaether_"+name+".a") for name in ("wayland","surface","transport")]
        else:
            assert backend in ("llvm","c")
            for unit in ("sys_wayland","surface","sys_transport"):
                src=ROOT/"stdlib"/(unit+".aeth")
                dest=work/(unit+"-"+backend+".o")
                args=[a.compiler,"build",src,"--sysroot",ROOT,"--backend",backend,"--target",target,"-O2"]
                if backend=="c":
                    run(*args,"--emit-c","-o",dest.with_suffix(".c"))
                    run(*cc,*language_flags("c"),"-c",dest.with_suffix(".c"),"-o",dest)
                else:
                    run(*args,"--cc",os.environ.get("CC","clang"),"--emit-obj","-o",dest)
                inputs.append(dest)
        binary="wl-"+backend
        run(*cc,"-s",*objects,*inputs,*shared,"-o",work/binary)
        files["bin/"+binary]=work/binary
        script+=f"echo BEGIN-{backend}\n/bin/{binary}\n"
    script+="echo AETHER-LINUX-PASS\n"
    digests={k:checksum(v) for k,v in files.items()}
    report=boot(arch,a.assets,work,files,script.encode(),150)
    lines=report.pop("console")
    report["binaries"]=digests
    report["exchanges"]={}
    for backend in backends:
        first=lines.index("BEGIN-"+backend)+1
        server,client=[json.loads(x) for x in lines[first:first+2]]
        assert server["aether"]=="server" and server["pixels"]==131072 and server["releases"]==64
        assert client["aether"]=="client" and client["shm_formats"]>=2
        report["exchanges"][backend]=[server,client]
    (work/"wayland.json").write_text(json.dumps(report,indent=2)+"\n")
    print(json.dumps(report["exchanges"]))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ("assets","reference","tool","work-dir"):
        parser.add_argument("--"+key, type=lambda p:Path(p).resolve(), required=True)
    parser.add_argument("--arch",choices=tuple(ARCH),default="arm64")
    parser.add_argument("--compiler",default=os.environ.get("AETHC","aethc-native"))
    parser.add_argument("--backends",default="llvm,c")
    parser.add_argument("--sdk",type=lambda p:Path(p).resolve())
    parser.add_argument("--zig",default="zig")
    exercise(parser.parse_args())
