"""Check hosted target ABIs. QEMU exercises ABI code only, without a host OS."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from measure import ROOT,checksum
sys.path.insert(0,str(ROOT/"scripts"))
from windows_support import inspect_pe

WIN="x86_64-pc-windows-gnu"
X64="x86_64-unknown-linux-gnu"
ARM="aarch64-unknown-linux-gnu"
ABI=ROOT/"tests/regressions/aggregates"
BOOT=ROOT/"examples/kernel"


class Test:
    def __init__(self,args):
        self.work=args.work_dir.resolve()
        self.work.mkdir(exist_ok=True,parents=True)
        self.cc=shutil.which(args.cc)
        self.compiler=args.compiler.resolve(strict=True)
        self.seed=args.seed.resolve(strict=True) if args.seed else None
        self.zig=args.zig
        self.env={k:v for k,v in os.environ.items() if k!="AETHER_PATH"}
        self.env.update(TMPDIR=str(self.work))
        self.records=dict(steps=[],images=[],os_executed=False,abi_guests=[])
        self.guest=args.qemu

    def run(self,*command,expect=0):
        argv=list(map(str,command))
        r=subprocess.run(argv,cwd=self.work,env=self.env,capture_output=True,text=True,
                         timeout=15 if argv[0].startswith("qemu-system-") else 180)
        self.records["steps"].append(dict(argv=argv,exit=r.returncode,expected=expect,
                                         stdout=r.stdout,stderr=r.stderr))
        (self.work/"cross.json").write_text(json.dumps(self.records,indent=2)+"\n")
        ok=r.returncode==expect if expect is not None else r.returncode>0
        assert ok,(argv,r.returncode,r.stdout[:500],r.stderr[:700])
        return r.stdout if expect==0 else r.stderr

    def prepare_guest(self,target):
        # The objects retain the Linux target triple. Only startup, pure ABI
        # code and compiler-rt-style byte copies are linked, no libc/syscalls.
        arm=target==ARM
        arch="arm" if arm else "x64"
        entry=self.work/"entry.c"
        entry.write_text("extern int main(int,char**);\n"
                         "int kernel_main(void *base,unsigned pages){return pages==4?main(0,0):1;}\n")
        flags=[self.cc,"--target="+target,"-ffreestanding","-fno-stack-protector","-fno-pic","-O2"]
        if arm:
            flags+=["-DAETHER_ABI_NORMAL_RAM"]
        else:
            flags+=["-DAETHER_BOOT_SSE2","-mno-red-zone"]
        objects=[]
        for source in (entry,ABI/"win64.c",BOOT/"memory.c",BOOT/("virt64_boot.S" if arm else "pages_boot.S")):
            obj=arch+"-"+source.stem+".o"
            self.run(*flags,"-c",source,"-o",obj)
            objects.append(obj)
        return objects

    def execute(self,target,obj,objects):
        elf=obj.with_suffix(".elf")
        arm=target==ARM
        script=BOOT/"virt64.ld" if arm else BOOT.parent/"kernel.ld"
        self.run("ld.lld","-T",script,*objects,obj,"-o",elf)
        common=["-nodefaults","-display","none","-no-reboot"]
        if arm:
            response=self.run("qemu-system-aarch64","-machine","virt,accel=tcg","-cpu","cortex-a72",
                              "-m","64M",*common,"-serial","stdio","-kernel",elf)
            assert response.strip()=="A64 00000000",response
        else:
            image=elf.with_suffix(".bin")
            tool=Path(self.cc).parent/"llvm-objcopy"
            self.run(tool if tool.exists() else "llvm-objcopy","-O","binary",elf,image)
            self.run("qemu-system-x86_64","-machine","pc,accel=tcg","-m","32M",*common,
                     "-device","isa-debug-exit,iobase=0xf4,iosize=4","-kernel",image,expect=33)
        self.records["abi_guests"].append(obj.name)

    def abi(self,target):
        oracle=self.work/(target+"-c.ll")
        self.run(self.cc,"--target="+target,"-ffreestanding","-S","-emit-llvm",ABI/"win64.c","-o",oracle)
        c=oracle.read_text()
        headers=[line for line in c.splitlines() if line.startswith("target ")]
        assert len(headers)==2 and f'target triple = "{target}"' in headers
        objects=self.prepare_guest(target) if self.guest and target!=WIN else []
        def signature(ir,name):
            return next(s for s in ir.splitlines() if s.startswith(("define","declare")) and "@"+name+"(" in s)
        c_bool=signature(c,"a_bool")
        assert ("signext" in c_bool)==(target==X64)
        assert ("zeroext" in c_bool)==(target!=ARM)
        for label,compiler in (("self",self.compiler),("seed",self.seed)):
            if not compiler:
                continue
            for opt in ("-O0","-O2"):
                stem=target+"-"+label+opt
                flags=[compiler,"build",ABI/"win64.aeth","--target",target,"--backend","llvm",opt]
                if label=="self":
                    flags+=["--cc",self.cc]
                ir=self.work/(stem+".ll")
                self.run(*flags,"--emit-llvm","-o",ir)
                text=ir.read_text()
                assert all(line in text.splitlines() for line in headers),text[:270]
                if opt=="-O0":
                    assert "noredzone" not in text and "+strict-align" not in text
                    assert ("alignstack(8)" in signature(text,"a_small"))==(target==ARM)
                    for name in ("a_bool","a_small","a_three","a_mixed","c_bool","c_mixed"):
                        for attr in ("zeroext","signext","sret(","byval(","alignstack("):
                            assert signature(text,name).count(attr)==signature(c,name).count(attr),(
                                target,label,name,attr,signature(text,name),signature(c,name))
                obj=self.work/(stem+".o")
                self.run(*flags,"--emit-obj","-o",obj)
                header=obj.read_bytes()[:64]
                if target==WIN:
                    assert header[:2]==b"\x64\x86" and header[16:18]==b"\0\0"
                else:
                    assert header[:7]==b"\x7fELF\x02\x01\x01"
                    assert header[16:20]==(b"\x01\0\xb7\0" if target==ARM else b"\x01\0\x3e\0")
                    if objects:
                        self.execute(target,obj,objects)

    def adapters(self,target):
        source=self.work/"descriptors.aeth"
        source.write_text('use fd::{Descriptor,fd_close};\nfn main()->i32{\n'
                          ' let mut f:Descriptor=Descriptor{value:-1};\n'
                          ' fd_close(&mut f as *Descriptor);return __errno_get();\n}\n')
        base=[self.compiler,source,"--sysroot",ROOT,"--target",target]
        ir=self.work/(target+"-fd.ll")
        self.run(*base,"--emit-llvm","-o",ir)
        text=ir.read_text()
        for name in ("_close","_wopen","_errno"):
            assert ("@"+name+"(" in text)==(target==WIN),name
        for name in ("close","__errno_location"):
            assert ("@"+name+"(" in text)==(target!=WIN),name
        assert "@__error(" not in text
        checked=json.loads(self.run(self.compiler,"proof-ir",*base[1:]))
        assert checked["target"]=="--target="+target and checked["bits"]==64
        # On LLP64 long stays 32-bit. A wrong declaration must not be accepted
        # just because the compiler itself runs on an LP64 host (or vice versa).
        for ty in ("i32","i64"):
            source.write_text('extern "C"{ fn strtol(s:*u8,end:**u8,base:i32)->'+ty+'; }\nfn main(){}\n')
            valid=(target==WIN)==(ty=="i32")
            self.run(self.compiler,"check",*base[1:],expect=0 if valid else None)
        source.write_text('fn main(){}\n')
        # A successful but misconfigured driver cannot replace a prior output.
        fake=self.work/"other-driver"
        fake.write_text('#!/bin/sh\nwhile [ "$1" != "-o" ];do shift;done\n'
                        'cp "$WRONG_ARTIFACT" "$2"\n')
        fake.chmod(0o700)
        other=X64 if target!=X64 else ARM
        old=self.work/"keep"
        old.write_text("old output")
        for kind,suffix in [("--emit-obj",".o"),("--emit-llvm",".ll")]:
            self.env["WRONG_ARTIFACT"]=str(self.work/(other+"-self-O0"+suffix))
            message=self.run(*base,kind,"-O2","--cc",fake,"-o",old,expect=None)
            assert ("invalid native output" if suffix==".o" else "hosted target triple") in message
            assert old.read_text()=="old output" and not list(self.work.glob(".aethc.tmp.*"))
        assert "Link with a target SDK" in self.run(*base,"-o",old,expect=None)
        assert old.read_text()=="old output"

    def ucrt(self):
        # The overlay uses FILE*, 64-bit offsets, UTF-16 and unsigned long
        # together. Re-declaring these SDK functions with opaque pointers
        # instead of using the CRT declarations causes hard C errors.
        src=self.work/"ucrt.aeth"
        src.write_text('use windows_api::{fopen,fdopen,fseek,ftell,close,win_error_code};\n'
                       'extern "C"{fn fclose(f:*void)->i32;}\n'
                       'fn main()->i32{\n'
                       ' let file:*void=fopen("missing","rb");\n'
                       ' if file!=0 as *void{fseek(file,0,0);ftell(file);fclose(file);}\n'
                       ' let f:*void=fdopen(0,"rb");if f!=0 as *void{fclose(f);}\n'
                       ' win_error_code(2);return __errno_get();}\n')
        for name,compiler in [("self",self.compiler),("seed",self.seed)]:
            if not compiler:
                continue
            source=self.work/("ucrt-"+name+".c")
            self.run(compiler,"build",src,"--sysroot",ROOT,"--target",WIN,
                     "--backend","c","--emit-c","-o",source)
            self.run(self.zig,"cc","-target","x86_64-windows-gnu","-std=c11","-Werror",
                     "-ffp-contract=off","-c",source,"-o",source.with_suffix(".obj"))

    def service(self,target,entry):
        zig=[self.zig,"cc","-target",target.replace("-pc","").replace("-unknown","")]
        shim=target+"-"+entry+"-io.o"
        flags=["-DAETHER_TASK_NET_ONLY"] if entry=="client" else []
        self.run(*zig,*flags,"-std=c11","-O2","-Wall","-Wextra","-Werror",
                 "-c",ROOT/"runtime/tasks/platform.c","-o",shim)
        for backend in ("llvm","c"):
            stem=target+"-"+entry+"-"+backend
            flags=[self.compiler,ROOT/f"examples/inference/{entry}.aeth","--sysroot",ROOT,
                   "--target",target,"--backend",backend,"-O2"]
            obj=stem+".o"
            if backend=="c":
                self.run(*flags,"--emit-c","-o",stem+".c")
                self.run(*zig,"-std=c11","-O2","-ffp-contract=off","-c",stem+".c","-o",obj)
            else:
                self.run(*flags,"--cc",self.cc,"--emit-obj","-o",obj)
            img=self.work/(stem+(".exe" if target==WIN else ""))
            libs=["-lws2_32","-lshell32","-lbcrypt"] if target==WIN else ["-lpthread"]
            self.run(*zig,"-s",obj,shim,*libs,"-lm","-o",img)
            if target==WIN:
                net={"connect","getsockopt"} if entry=="client" else {"bind","listen","accept"}
                inspect_pe(img,{"WSAPoll","GetTickCount64"}|net)
            else:
                head=img.read_bytes()[:64]
                assert head[:4]==b"\x7fELF" and head[18]==(183 if target==ARM else 62)
            self.records["images"].append(dict(name=img.name,sha256=checksum(img),bytes=img.stat().st_size))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("compiler","work-dir","seed"):
        parser.add_argument("--"+name,type=Path,required=name!="seed")
    parser.add_argument("--cc",default=os.getenv("CC","clang"))
    parser.add_argument("--qemu",action="store_true")
    parser.add_argument("--zig",help="Also link the service on all three targets")
    t=Test(parser.parse_args())
    if t.zig:
        t.ucrt()
    for target in (WIN,X64,ARM):
        t.abi(target)
    for target in (WIN,X64,ARM):
        t.adapters(target)
        if t.zig:
            t.service(target,"server")
            t.service(target,"client")
    (t.work/"cross.json").write_text(json.dumps(t.records,indent=2)+"\n")
    print(len(t.records["steps"]),"commands",len(t.records["abi_guests"]),"QEMU ABI runs",
          len(t.records["images"]),"service/client links, no hosted OS execution")
