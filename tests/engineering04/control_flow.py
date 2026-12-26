"""Literal conditions in value, loop, tail and ownership contexts."""
import argparse
import json
from pathlib import Path
from measure import ROOT,sample,checksum


def run(a):
    out=a.work_dir.resolve()
    out.mkdir(exist_ok=True,parents=True)
    cases=[]
    invalid={
        "no-return":"if false {return 2;}",
        "unselected-return":"if false {return true;} if true {return 2;}",
        "unselected-tail":"if true {2} else {false}",
        "unknown":"let b:bool=true; if b {return 1;}",
        "reachable-break":"loop {if true {break;} return 1;}",
        "dead-unknown-binding":"if false {return missing;} return 3;",
        "dead-condition-type":"if 1 {return 1;}return 2;",
        "too-wide-rhs":"let n:u8=1;if n==(if true{1}else{256}){return 0;}1",
        "too-wide-lhs":"let n:u8=1;if (if false{-1}else{1})==n{return 0;}1",
        "typed-peer":"let n:u8=1;let w:u32=1;if n==(if true{1}else{w}){return 0;}1",
        "match-peer":"let n:u8=1;if (match true{true=>256,false=>2})==n{return 0;}1",
        "arithmetic-peer":"let n:u8=1;if (256-255)==n{return 0;}1",
    }
    for driver in (a.seed,a.compiler):
        def run(args,rc=0):
            stdout,m=sample([driver,*args,"--sysroot",ROOT],accepted=(rc,))
            cases.append(dict(command=list(map(str,args)),compiler=checksum(driver),**m))
        for name in ("bootstrap/literal_control_flow","verify04/literal_exits","verify04/numeric_context"):
            src=ROOT/("tests/regressions/"+name+".aeth")
            run(["check",src])
            for backend in ("llvm","c"):
                for opt in ("-O0","-O2"):
                    exe=out/(src.stem+"-"+driver.name+"-"+backend+opt)
                    run(["build",src,"--backend",backend,opt,"-o",exe])
                    stdout,m=sample([exe])
                    assert stdout==b""
                    cases.append(dict(executable=checksum(exe),**m))
        for label,body in invalid.items():
            path=out/(label+".aeth")
            path.write_text("fn main()->i32{"+body+"}")
            run(["check",path],1)
    (out/"literal.json").write_text(json.dumps(cases,indent=2)+"\n")
    print(len(cases),"literal branch checks")


if __name__=="__main__":
    p=argparse.ArgumentParser()
    for key in ("compiler","seed","work-dir"):
        p.add_argument("--"+key,type=Path,required=True)
    run(p.parse_args())
