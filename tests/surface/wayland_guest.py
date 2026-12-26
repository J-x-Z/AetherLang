"""Cross-link two real libwayland peers, exercise them under isolated Linux."""
import argparse
import json
from pathlib import Path
import os
import shutil
import subprocess

from scanner import HERE, ARCH, ROOT, INIT, SOURCES, libs, boot, checksum
from cross_hosted import language_flags


def sdk_clients(a,work,run,cc,files):
    # Use the exact installed headers, generated routes and archives. Each
    # program exercises its own success conditions inside the Linux guest.
    sdk=a.sdk
    include=["-I",sdk/"protocols"]
    libraries=("surface_plan","surface","input","commit","delta","wayland_protocol","wayland",
               "transport","protocol_io","protocol","region","ir","pool","transfer")
    link=[sdk/"lib"/("libaether_"+name+".a") for name in libraries]
    tests={name:sdk/"examples"/(name+".c")
           for name in ("surface","plan","input","delta","transport","routes")}
    tests["adapters"]=HERE/"transport_adapters.c"
    # The ordinary peer test uses the five-document bundle. Exercise the
    # shipped four-document registry separately with a core-only consumer.
    tests["sync"]=work/"sync.c"
    tests["sync"].write_text("""#include "wayland/protocol.h"
#include "asys_ir.h"
#include "acommit.h"
#include <assert.h>
int main(void) {
    const AWSchema *p=awp_wayland_schema();
    assert(asys_abi()==ASYS_ABI && asc_abi()==ASC_ABI && aw_abi()==AW_ABI);
    AWConnection *c=aw_open(p,AW_CLIENT,8), *s=aw_open(p,AW_SERVER,8);
    AWRef ref,b;
    assert(!aw_import(c,2,"wl_surface",4,&ref) && !aw_import(s,2,"wl_surface",4,&b));
    const uint32_t r[]={0,16,640,16};
    const AWWordSpan batch[]={{AWP_wayland_wl_surface_request_damage_buffer,4,r},
                             {AWP_wayland_wl_surface_request_commit,0,0}};
    uint8_t bytes[32];
    AWOutput out={.data=bytes,.capacity=sizeof bytes};
    assert(!aw_encode_words(c,p,&ref,batch,2,&out) && out.size==32);
    AWEvent e;
    assert(!aw_decode(s,bytes,32,0,0,&e) && e.size==24 && e.args[2].value==640);
    assert(!aw_decode(s,bytes+24,8,0,0,&e) && e.index==batch[1].index);
    aw_close(c);
    aw_close(s);
    return 0;
}
""")
    for name,src in tests.items():
        binary=work/("sdk-"+name)
        extra=["-I",sdk/"protocols/routes"] if name=="routes" else []
        run(*cc,*include,*extra,"-Wall","-Wextra","-Werror","-s",src,*link,"-lm","-lrt","-o",binary)
        files["bin/"+binary.name]=binary
    return list(tests)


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
    base_cc=[zig,"cc","-target",ztarget,"-std=c11","-O2","-UNDEBUG","-I",native]
    cc=[*base_cc,"-I",gen]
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
    samples=[]
    if a.sdk:
        samples=sdk_clients(a,work,run,base_cc,files)
        for name in samples:
            args=" 8" if name=="transport" else ""
            script+=f"/bin/sdk-{name}{args}\necho PASS-{name}\n"
    script+="echo AETHER-LINUX-PASS\n"
    digests={k:checksum(v) for k,v in files.items()}
    report=boot(arch,a.assets,work,files,script.encode(),150)
    lines=report.pop("console")
    report["binaries"]=digests
    if a.sdk:
        assert all("PASS-"+name in lines for name in samples)
        report.update(sdk=checksum(a.sdk/"sdk.json"),samples=samples)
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
