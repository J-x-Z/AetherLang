"""Cross-object calls use the same ABI and typed storage as a full LLVM build."""
import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

from measure import ROOT,sample,checksum

CASES=[
    ("bootstrap/native_abi/values.aeth","oracle.c"),
    ("bootstrap/layout/packed.aeth","packed.c"),
    ("extern_definitions/def_first.aeth","callback.c"),
    ("extern_definitions/decl_first.aeth","callback.c"),
    ("extern_definitions/cross/decl_first.aeth","../callback.c"),
    ("extern_definitions/cross/def_first.aeth","../callback.c"),
    ("bootstrap/generic_values.aeth",None),
    ("bootstrap/typed_values.aeth",None),
]

def run(a):
    out=a.work_dir.resolve()
    out.mkdir(parents=True,exist_ok=True)
    d=Path(tempfile.mkdtemp(dir=out,prefix="separate "))
    cc=os.environ.get("CC","clang")
    compiler=a.compiler.resolve()
    items=[]
    for number,(file,fixture) in enumerate(CASES):
        src=ROOT/"tests/regressions"/file
        links=[]
        if fixture:
            sample([cc,"-c",src.parent/fixture,"-o",d/"fixture.o"])
            links=[d/"fixture.o"]
        plan=d/"graph.ir"
        args=[compiler,"build","--sysroot",ROOT,src,"--backend","llvm"]
        sample([*args,"--emit-units","-o",plan])
        raw=plan.read_bytes()
        assert raw.split(b"\n",1)[0] in (b";!AETHER-LLVM-1 0",b";!AETHER-LLVM-1 1"),file
        assert raw.endswith(b";!Z\n"),file
        common,*bodies=raw.split(b";!U ")
        assert 2<=len(bodies)<=65
        opt="-O2" if number%2 else "-O0"
        objects=[]
        for n,body in enumerate(bodies,1):
            assert body.startswith(f"{n}\n".encode()) and body.count(b";!D\n")==1
            obj=d/f"{n}.o"
            sample([cc,"-x","ir","-c",opt,"-","-o",obj],stdin=common+body.split(b"\n",1)[1])
            objects.append(obj)
        extra=["-Wl,-no_fixup_chains"] if os.uname().sysname=="Darwin" and raw[16]==49 else []
        sample([cc,*objects,*links,*extra,"-lm","-o",d/"split"])
        sample([*args,opt,*([ "--link-object",*links] if links else []),"-o",d/"full"])
        expected,_=sample([d/"full"])
        observed,_=sample([d/"split"])
        if expected!=observed:
            raise AssertionError((file,expected,observed))
        items.append({"source":file,"opt":opt,"units":len(objects),"stdout":observed.decode().strip(),
                      "source_sha256":checksum(src),"plan_sha256":checksum(plan)})
    dest=d/"keep"
    dest.write_bytes(b"prior")
    for flags in (["--backend","c"],["--emit-obj"],["--target","aarch64-unknown-none"],["--strip"]):
        p=subprocess.run([compiler,"build",src,"--emit-units","-o",dest,*flags],capture_output=True,timeout=30)
        assert p.returncode and p.returncode>0 and dest.read_bytes()==b"prior",(flags,p)
    (out/"units.json").write_text(json.dumps({"compiler":checksum(compiler),"cases":items,"invalid":4},indent=2)+"\n")
    print(f"{len(items)} split ABI executions, {sum(x['units'] for x in items)} objects, 4 rejected combinations")

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler",required=True,type=Path)
    parser.add_argument("--work-dir",required=True,type=Path)
    run(parser.parse_args())
