"""Literal conditions in value, loop, tail and ownership contexts."""
import argparse
import json
import os
import shlex
from pathlib import Path
from measure import ROOT,sample,checksum


def run(a):
    out=a.work_dir.resolve()
    out.mkdir(exist_ok=True,parents=True)
    cases=[]
    # Simulate a C toolchain that contracts across statements by default.
    # Verify the explicit option even on hosts with no FMA instructions.
    cc=out/"contracting-cc"
    if os.name=="posix":
        cc.write_text("#!/bin/sh\n"
                      "case \" $* \" in *' -ffp-contract=off '*) ;; *) exit 52;; esac\n"
                      "exec "+shlex.quote(os.environ.get("CC","clang"))+" -ffp-contract=fast \"$@\"\n")
        cc.chmod(0o755)
    # The oracle invokes the host's four separate functions via volatile
    # function pointers. Compare exact hex floats on this host only.
    oracle=out/"independent.c"
    oracle.write_text(r"""#include <stdio.h>
#include <math.h>
int main(void) {
    double (*volatile s)(double)=sin, (*volatile c)(double)=cos;
    float (*volatile sf)(float)=sinf, (*volatile cf)(float)=cosf;
    for(int i=0;i<4096;i++){
        double x=(i+0.75)/1013.0;
        printf("%a %a %a %a %a\n",x,s(x),c(x),(double)sf(x),(double)cf(x));
    }
}
""")
    reference=out/"independent"
    sample([os.environ.get("CC","clang"),"-std=c11","-O0","-fno-builtin",oracle,"-lm","-o",reference])
    expected,_=sample([reference])
    assert len(expected.splitlines())==4096
    (out/"trig-reference.txt").write_bytes(expected)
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
    # Keep the compact spellings. These lex as >=, >> and >>= until the
    # parser recognizes the closing type arguments. A shift remains a shift.
    raw = ROOT/"tests/regressions/language04/evaluation.aeth"
    formatted = out/"evaluation-fmt.aeth"
    pretty, _ = sample([a.compiler,"fmt",raw])
    for spelling in (b"Option<Option<i32>>=wrap", b"Option<i32>=wrap", b"Option<Option<i32>> =",
                     b"shift >>= 1", b"v >> 1", b"/* keep */"):
        assert spelling in pretty, (spelling,pretty)
    formatted.write_bytes(pretty)
    assert sample([a.compiler,"fmt",formatted])[0] == pretty
    for driver in (a.seed,a.compiler):
        def run(args,rc=0):
            stdout,m=sample([driver,*args,"--sysroot",ROOT],accepted=(rc,))
            cases.append(dict(command=list(map(str,args)),compiler=checksum(driver),**m))
        for name in ("bootstrap/literal_control_flow","verify04/literal_exits","verify04/numeric_context",
                     "verify04/rounding","verify04/paired_calls","language04/evaluation","formatted"):
            src=formatted if name=="formatted" else ROOT/("tests/regressions/"+name+".aeth")
            run(["check",src])
            for backend in ("llvm","c"):
                for opt in (("-O0","-O2","-O3") if src in (raw,formatted) else ("-O0","-O2")):
                    exe=out/(src.stem+"-"+driver.name+"-"+backend+opt)
                    opts=["--cc",cc] if os.name=="posix" and src.stem=="rounding" and backend=="c" else []
                    run(["build",src,"--backend",backend,opt,*opts,"-o",exe])
                    stdout,m=sample([exe])
                    if src.stem=="paired_calls":
                        path=exe.with_suffix(".txt")
                        path.write_bytes(stdout)
                        assert stdout==expected, (path, "foreign sin/cos calls changed")
                        m["output"]=checksum(path)
                    else:
                        assert stdout==b""
                    cases.append(dict(executable=checksum(exe),**m))
        for label,body in invalid.items():
            path=out/(label+".aeth")
            path.write_text("fn main()->i32{"+body+"}")
            run(["check",path],1)
    (out/"literal.json").write_text(json.dumps(cases,indent=2)+"\n")
    print(len(cases),"branch and FP checks")


if __name__=="__main__":
    p=argparse.ArgumentParser()
    for key in ("compiler","seed","work-dir"):
        p.add_argument("--"+key,type=Path,required=True)
    run(p.parse_args())
