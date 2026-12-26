"""Generate x86-64 pointwise kernels, assemble three formats and build differential clients."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import re
import shutil
import struct
import subprocess
import sys

TESTS=Path(__file__).resolve().parent
ROOT=TESTS.parents[1]
X,Y,K,ADD,SUB,MUL,AND,OR,XOR,SHL,SHR=range(1,12)
U32,F32=7,10


class DAG:
    def __init__(self,name,dtype=U32):
        self.name,self.ty,self.nodes=name,dtype,[]
        self.x,self.y=self.emit(X),self.emit(Y)
    def emit(self,op,a=0,b=0,value=0):
        self.nodes.append((op,a,b,value))
        self.root=len(self.nodes)-1
        return self.root
    def k(self,value):
        return self.emit(K,value=value)


def programs():
    for op,name in ((ADD,"uadd"),(SUB,"usub"),(MUL,"umul")):
        d=DAG(name)
        d.emit(op,d.x,d.y)
        yield d
    d=DAG("square")
    d.emit(MUL,d.x,d.x)
    yield d
    d=DAG("bgra")
    keep=d.emit(AND,d.x,d.k(0xff00ff00))
    red=d.emit(SHL,d.emit(AND,d.x,d.k(255)),d.k(16))
    blue=d.emit(AND,d.emit(SHR,d.x,d.k(16)),d.k(255))
    d.emit(OR,keep,d.emit(OR,red,blue))
    yield d
    d=DAG("fill")
    d.k(0xffffffff)
    yield d
    d=DAG("dead_tail")
    d.emit(MUL,d.x,d.y)
    d.root=d.x
    yield d
    d=DAG("bit_edges")
    top=d.emit(SHR,d.x,d.k(31))
    low=d.emit(SHL,d.y,d.k(31))
    d.emit(SHR,d.emit(XOR,top,low),d.k(0))
    yield d
    d=DAG("signed_zero",F32)
    d.k(0x80000000)
    yield d
    d=DAG("strict_madd",F32)
    d.emit(ADD,d.emit(MUL,d.x,d.y),d.k(0xbf800000))
    yield d
    d=DAG("strict_sub",F32)
    d.emit(SUB,d.emit(MUL,d.x,d.k(0x3fa00000)),d.y)
    yield d
    for ty in (U32,F32):
        d=DAG("high_pressure_"+str(ty),ty)
        # Keep 42 distinct values live at once. Exercise both-spilled
        # arithmetic, reused stack slots and the 128-node program limit.
        pool=[]
        for i in range(42):
            key=d.k((0x3e000000+i*253) if ty==F32 else (0x9e3779b9*(i+1))&0xffffffff)
            pool.append(d.emit(ADD,d.x if i%2 else d.y,key))
        while len(pool)>1:
            pool.insert(0,d.emit(MUL if len(pool)>25 else SUB,pool.pop(),pool.pop()))
        d.emit(ADD,pool[0],d.x)
        assert len(d.nodes)==128
        yield d
    rng=random.Random(0x04c0de)
    for k in range(12):
        d=DAG("dag"+str(k),F32 if k%3==0 else U32)
        ids=[d.x,d.y,d.k(0)]
        current=d.x
        for i in range(36):
            op=rng.randint(ADD,MUL if d.ty==F32 else SHR)
            other=d.k(rng.randrange(32)) if op in (SHL,SHR) else rng.choice(ids)
            if op not in (SHL,SHR) and rng.randrange(2):
                current=d.emit(op,other,current)
            else:
                current=d.emit(op,current,other)
            ids.append(current)
        yield d


def fixtures(out,items,arm=False):
    names=(("",""),("ir_","")) if arm else (("",""),("win_","__attribute__((ms_abi)) "))
    with (out/"jobs.bin").open("wb") as f,(out/("arm_data.h" if arm else "x86_data.h")).open("w") as h:
        f.write(struct.pack("=I",len(items)))
        rows=[]
        for i,d in enumerate(items):
            assert len(d.nodes)<=128
            f.write(b"".join(struct.pack("=4I",*node) for node in d.nodes).ljust(2048,b"\0"))
            f.write(struct.pack("=3I",len(d.nodes),d.root,d.ty))
            symbols=[]
            for prefix,abi in names:
                for lanes in (4,8):
                    name=f"{prefix}ac_test_{i}_{lanes}"
                    h.write(f"extern void {abi}{name}(const void *,const void *,void *,uint64_t);\n")
                    symbols.append(name)
            nodes=",".join("{%u,%u,%u,%uu}"%node for node in d.nodes)
            rows.append('{"%s",%u,%u,%u,{%s},%s}'%(d.name,d.ty,len(d.nodes),d.root,nodes,",".join(symbols)))
        h.write("static const Job jobs[]={\n"+",\n".join(rows)+"\n};\n")


def win_bridge(src,darwin):
    # Preserve the generated Windows instruction stream. Adapt only symbol
    # names, object directives and unwind records for SysV-hosted ABI tests.
    prefix="_win_" if darwin else "win_"
    lines=[]
    for line in src.splitlines():
        if line.startswith((".def ",".scl ",".type ",".endef",".seh")):
            continue
        lines.append(line.replace("ac_test_",prefix+"ac_test_"))
    if not darwin:
        lines.append('.section .note.GNU-stack,"",@progbits')
    return "\n".join(lines)+"\n"


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--compiler",default=os.environ.get("AETHC","aethc-native"))
    ap.add_argument("--work-dir",type=Path,required=True)
    ap.add_argument("--clang",default="clang")
    ap.add_argument("--zig",default="zig")
    ap.add_argument("--readobj",default="llvm-readobj")
    ap.add_argument("--assets",type=Path,help="existing amd64 Linux guest assets for TCG")
    a=ap.parse_args()
    if not __debug__:
        ap.error("run without Python -O")
    out=a.work_dir.resolve()
    out.mkdir(parents=True,exist_ok=True)
    if any(out.iterdir()):
        ap.error("use an empty work directory")
    tmp=out/"tmp"
    tmp.mkdir()
    env=dict(os.environ,TMPDIR=str(tmp),CLANG_MODULE_CACHE_PATH=str(tmp/"cc"),
             ZIG_LOCAL_CACHE_DIR=str(tmp/"zig"),PYTHONDONTWRITEBYTECODE="1")
    commands=[]
    def run(*cmd,allow_skip=False):
        args=list(map(str,cmd))
        result=subprocess.run(args,env=env,cwd=out,capture_output=True,text=True,timeout=300)
        commands.append(dict(command=args,status=result.returncode,stderr=result.stderr))
        (out/"commands.json").write_text(json.dumps(commands,indent=2)+"\n")
        if result.returncode==77 and allow_skip:
            return None
        if result.returncode:
            raise RuntimeError(str(args)+"\n"+result.stdout[-900:]+"\n"+result.stderr[-1400:])
        return result.stdout
    items=list(programs())
    fixtures(out,items)
    compiler=Path(shutil.which(a.compiler) or a.compiler).resolve(strict=True)
    triples=["x86_64-apple-macosx12","x86_64-unknown-linux-gnu","x86_64-pc-windows-gnu"]
    objects={}
    for backend in ("llvm","c"):
        tool=out/("generate-"+backend)
        run(compiler,"build",TESTS/"x86_driver.aeth","-I",ROOT/"tools/composite",
            "--sysroot",ROOT,"--backend",backend,"-O2","-o",tool)
        for i,machine in enumerate(("darwin","linux","windows"),1):
            asm=out/(machine+"-"+backend+".s")
            run(tool,"jobs.bin",asm,i)
            if backend=="c":
                assert asm.read_bytes()==(out/(machine+"-llvm.s")).read_bytes()
                continue
            text=asm.read_text()
            assert "pmuludq" in text and "vpmulld" in text and "vzeroupper" in text
            assert "subq $" in text and not re.search(r"\b(?:v?fmadd|pmulld)\w*",text)
            if machine=="windows":
                assert all(int(n)<6 for n in re.findall(r"%[xy]mm(\d+)",text))
            obj=machine+".o"
            run(a.clang,"-target",triples[i-1],"-c",asm,"-o",obj)
            objects[machine]=hashlib.sha256((out/obj).read_bytes()).hexdigest()
    inspection=run(a.readobj,"--file-headers","--unwind","windows.o")
    assert "IMAGE_FILE_MACHINE_AMD64" in inspection and "ALLOC_" in inspection
    (out/"windows-unwind.txt").write_text(inspection)
    windows=(out/"windows-llvm.s").read_text()
    flags=["-std=c11","-O2","-UNDEBUG","-Wall","-Wextra","-Werror","-ffp-contract=off",
           "-fno-fast-math","-fno-vectorize","-fno-slp-vectorize","-mno-avx","-I",out]
    results={"objects":objects,"programs":len(items),"runs":{}}
    def client(machine,command,exe):
        bridge=out/(machine+"-adapter.s")
        bridge.write_text(win_bridge(windows,machine=="darwin"))
        adapter=machine+"-adapter.o"
        run(a.clang,"-target",triples[0 if machine=="darwin" else 1],"-c",bridge,"-o",adapter)
        run(*command,*flags,TESTS/"x86_client.c",machine+".o",adapter,"-o",exe)
        results[machine+"_sha256"]=hashlib.sha256((out/exe).read_bytes()).hexdigest()
        return out/exe
    def check(machine,path):
        sse=json.loads(run(path))
        avx=run(path,"--avx2",allow_skip=True)
        assert sse["programs"]==len(items) and sse["lanes"]==4
        info=json.loads(avx) if avx else None
        if info:
            assert info["lanes"]==8 and info["calls"]==sse["calls"]*2
        results["runs"][machine]={"sse2":sse,"with_avx2":info}
    if sys.platform=="darwin":
        darwin=client("darwin",[a.clang,"-arch","x86_64"],"x86-darwin")
        if platform.machine()=="x86_64" or Path("/Library/Apple/usr/share/rosetta/rosetta").exists():
            check("native" if platform.machine()=="x86_64" else "rosetta",darwin)
    linux=client("linux",[a.zig,"cc","-target","x86_64-linux-musl","-static"],"x86-test")
    if sys.platform.startswith("linux") and platform.machine()=="x86_64":
        check("linux",linux)
    if a.assets:
        sys.path.insert(0,str(ROOT/"tests/engineering04"))
        from linux_guest import boot
        script=(ROOT/"tests/engineering04/linux_init.sh").read_text().split("mount -t sysfs")[0]
        script+="mount -t sysfs sysfs /sys\n/bin/isa-test --avx2\necho AETHER-LINUX-PASS\n"
        guest=boot("amd64",a.assets.resolve(),out,{"bin/isa-test":linux},script.encode(),180)
        record=json.loads(next(x for x in guest["console"] if x.startswith('{"programs"')))
        assert record["lanes"]==8 and record["elements"]==41012*len(items)
        results["runs"]["linux-tcg"]=record
        results["guest"]=guest
    (out/"x86.json").write_text(json.dumps(results,indent=2)+"\n")
    print(json.dumps(results))


if __name__=="__main__":
    main()
