"""Compile and execute the same contract cases with the seed and native compiler."""
import argparse
import json
from pathlib import Path
import signal
import subprocess

ROOT = Path(__file__).resolve().parents[2]
GOOD = """
fn inc(n:mut u8)->u8 [ensures result==old(n)+1, ensures n==result] pure {
    n+=1;
    {let n:u8=42; if n==42 {return old_value();}}
    n
}
fn old_value()->u8 pure {0}
fn countdown(x:mut i32)->i32 [requires x>=0, ensures result==old(x)] {
    let mut n:i32=0;
    while [invariant x>=0, invariant n<=10] x>0 {
        x-=1;n+=1;
        if x==2 {continue;}
    }
    n
}
fn renamed(result:mut u32)->u32 [ensures result==old(result)+1]{result+=1;result}
fn main()->i32{
    if inc(255)!=0 || countdown(4)!=4 || countdown(0)!=0 || renamed(3)!=4 {return 1;}
    return 0;
}
"""
TRAPS = [
    "let n:i32=2;while [invariant n==0] false {}",
    "let mut n:i32=0;while [invariant n==0] n<1 {n+=1;continue;}",
    "let mut n:i32=0;while [invariant n<2] n<2 {n+=1;}",
]
BAD = {
    "result-scope": "fn f(n:i32)->i32 [requires result==0]{n}",
    "old-local": "fn f(n:i32)->i32 [ensures old(y)==1] {let y:i32=1;y}",
    "old-ptr": "fn f(x:*i32)->bool [ensures old(x)==x] {true}",
    "old-expr": "fn f(n:i32)->i32 [ensures old(n+1)==n]{n}",
    "volatile": "@volatile fn f(n:i32)->i32 [requires n>0] {n}",
    "bad-loop": "fn f(){while [invariant 4] false {}}",
    "read": "static mut v:i32=0;fn f(){while [invariant v==0] false {}}",
    "transitive": 'fn bad()->bool{puts("bad");true}fn g()->bool{bad()}fn f(){while [invariant g()] false {}}',
    "mutate": "fn f(n:mut i32){while [invariant {n=1;true}] false {}}",
    "bad-guard": "fn f(x:i32){while [invariant old(x)==0] false {}}",
}


def run(seed, native, work):
    work.mkdir(exist_ok=True, parents=True)
    records = []
    for label, source in [("good", GOOD), *[(f"exit{i}", "fn main()->i32{"+x+"return 0;}") for i,x in enumerate(TRAPS)],
                          *[(k, v+"\nfn main()->i32{0}") for k,v in BAD.items()]]:
        f = work / (label + ".aeth")
        f.write_text(source)
        for compiler in (seed, native):
            def invoke(*args):
                r = subprocess.run([compiler, *args, "--sysroot", ROOT, f], text=True, capture_output=True, timeout=35)
                records.append(dict(label=label, tool=compiler.name, command=list(map(str,args)),
                                    exit=r.returncode, error=r.stderr.replace(str(work), ".")))
                return r
            r = invoke("check", "--error-format", "json")
            assert r.returncode == int(label in BAD), (label, compiler, r.returncode, r.stderr)
            if label in BAD:
                assert json.loads(r.stderr)["location"], r.stderr
                continue
            for b in ("c", "llvm"):
                for level in ("-O0", "-O2"):
                    exe = work / "case"
                    r = invoke("build", "--backend", b, level, "-o", exe)
                    assert not r.returncode, (label, compiler, r.stderr)
                    status = subprocess.run([exe], timeout=5).returncode
                    assert status in ([0] if label=="good" else [-signal.SIGTRAP, -signal.SIGILL]), (compiler, label, status)
                    records[-1]["run"] = status
    (work/"contracts.json").write_text(json.dumps(records,indent=2)+"\n")
    print(len(records), "cross-compiler checks passed")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ("--seed", "--compiler", "--work-dir"):
        p.add_argument(arg, type=Path, required=True)
    a = p.parse_args()
    run(a.seed.resolve(), a.compiler.resolve(), a.work_dir.resolve())
