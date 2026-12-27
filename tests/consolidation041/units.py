"""Validate a JXZ unit index against an independent byte parser and profile real compiler IR."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
from statistics import median
import subprocess
import tempfile
from cpu import HERE, PROTOCOL, checksum, dump, identity, stats

ROOT=HERE.parents[1]
SOURCES={"self":ROOT/"src_aether/core/aethc.aeth","jxz":ROOT/"jxz/src/main.aeth",
         "small":ROOT/"examples/error_handling.aeth"}


def fixtures():
    h=b";!AETHER-LLVM-1 0\n"
    u,d,z=b";!U 1\n",b";!D\n",b";!Z\n"
    body=b";!G 1 2 0 0 v\n@v = constant i32 7\n;!F 1 3 0 0 f\ndefine i32 @f(){\n ret i32 0\n}\n"
    return [(h+u+d+z,0),(h+u+body+d+z,0),
            (h+b";note;!D\nabc;!Z\n"+u+body+b"abc\x00;!D\n;\n"+d+z,0),
            (h+u+body+d+b";!U 2\n"+body+d+z,0),
            (h+u+body+d,1),(h+u+d+z[:-1],1),(h+u+d+b";!",1),
            (h+u+body+d+z+b"tail\n",1),(h+u+b";!X\n"+d+z,1),
            (h+u+d+d+z,1),(h+u+d+u+d+z,1),(h+u+b";\x00;!\n;!R 12 0 2\n"+d+z,0)]


def expected(src):
    def digest(buf):
        return hashlib.sha256(buf).hexdigest().encode("ascii")
    marks=list(re.finditer(rb"^;!(.*)\n",src,flags=re.M))
    assert marks[-1][1]==b"Z"
    bounds=[]
    content=bytearray()
    for m,after in zip(marks,marks[1:]):
        tag=m[1][:1]
        if tag==b"U":
            bounds.append([m.start(),None,None])
        if tag==b"D":
            bounds[-1][1:]=[m.start(),after.start()]
        if tag in (b"M",b"U",b"R"):
            content+=m[1]+b"\n"
        elif tag in (b"F",b"G"):
            body=src[m.end():after.start()]
            signature=body[:body.index(b"\n")+1]
            content+=b" ".join((m[1],digest(signature),digest(body)))+b"\n"
    return bounds,content


def verify(binary,input_file,out,ref,samples,rc=0):
    output=out/(binary.name+"-index")
    if output.exists():
        output.unlink()
    p=subprocess.run([binary,input_file,output,str(samples)],capture_output=True,timeout=60)
    if p.returncode!=rc or p.stderr:
        raise RuntimeError((p.returncode,rc,p.stderr[:250]))
    if rc:
        assert not output.exists()
        return
    actual=[list(map(int,l.split()[1:])) for l in p.stdout.splitlines() if l.startswith(b"part ")]
    assert actual==ref[0] and output.read_bytes()==ref[1]
    times=[list(map(int,l.split()[1:])) for l in p.stdout.splitlines() if l.startswith(b"time ")]
    assert len(times)==samples+1
    return times[1:]


def main():
    if not __debug__:
        raise SystemExit("run without -O")
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--compiler",type=Path,required=True)
    ap.add_argument("--work-dir",type=Path,required=True)
    ap.add_argument("--module",action="append",nargs=2,metavar=("NAME","UNIT_GRAPH"))
    ap.add_argument("--backend",default="llvm",choices=("llvm","c"))
    ap.add_argument("--bench",action="store_true")
    ap.add_argument("--pairs",type=int,default=6)
    a=ap.parse_args()
    if a.bench and a.pairs<PROTOCOL["min_pairs"]:
        ap.error("at least five rounds required")
    a.work_dir.mkdir(parents=True,exist_ok=True)
    out=Path(tempfile.mkdtemp(dir=a.work_dir.resolve(),prefix="units-"))
    cc=a.compiler.resolve(strict=True)
    env=dict(os.environ)
    env.pop("AETHER_PATH",None)
    obj=out/"timer.o"
    subprocess.run([env.get("CC","clang"),"-O2","-c",HERE/"timer.c","-o",obj],check=True)
    report=dict(compiler=identity(cc),backend=a.backend,sources={},cases={},fixtures=len(fixtures()))
    versions={}
    for label,path in a.module or [("active",ROOT/"jxz/src/unit_graph.aeth")]:
        if not label.isidentifier() or label in versions:
            raise ValueError("use a unique identifier")
        src=out/label
        src.mkdir()
        report["sources"][label]=checksum(Path(path))
        shutil.copyfile(path,src/"unit_graph.aeth")
        shutil.copyfile(HERE/"units.aeth",src/"units.aeth")
        exe=src/"reader"
        subprocess.run([cc,"build",src/"units.aeth","--backend",a.backend,"--sysroot",ROOT,
                        "-O2","--link-object",obj,"-o",exe],check=True,env=env)
        versions[label]=exe
        for blob,rc in fixtures():
            file=out/"short"
            file.write_bytes(blob)
            verify(exe,file,out,expected(blob) if not rc else None,0,rc)
    print(out,flush=True)
    for name,source in SOURCES.items():
        if not a.bench and name!="small":
            continue
        file=out/f"{name}.units"
        subprocess.run([cc,"build",source,"--backend","llvm","-O2","--sysroot",ROOT,
                        "--emit-units","-o",file],env=env,check=True)
        ref=expected(file.read_bytes())
        case=report["cases"][name]=dict(bytes=file.stat().st_size,digest=checksum(file),
                               parts=len(ref[0]),index=hashlib.sha256(ref[1]).hexdigest())
        arms={v:[] for v in versions}
        for rnd in range(a.pairs if a.bench else 1):
            for label in list(versions)[::1 if rnd%2==0 else -1]:
                count=0 if not a.bench else 32 if name=="small" else 4
                arms[label].append(verify(versions[label],file,out,ref,count))
        if a.bench:
            case["raw_ns"]=arms
            case["stats"]={}
            for label,data in arms.items():
                pairs=[pair for block in data for pair in block]
                case["stats"][label]=dict(parse=stats([x for x,_ in pairs]),
                                           index=stats([x for _,x in pairs]),
                                           both=stats([sum(p) for p in pairs]),
                                           blocks=[median(map(sum,b)) for b in data])
        dump(out/"results.json",report)
        print(name,case["bytes"],"bytes",case["parts"],"units",flush=True)


if __name__=="__main__":
    main()
