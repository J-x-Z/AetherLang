"""A record can contain a concrete closure. This never allows copying an exclusive reference."""
import argparse
from pathlib import Path
import subprocess
import tempfile
import os
import json

ROOT=Path(__file__).resolve().parents[2]
holder = 'struct Holder<F>{callable:F}\n'
def main(body):
    return holder+'fn main()->i32{'+body+'return 0;}\n'

def typed_pair(fields, pre=''):
    return ('struct R<F,T>{a:T,b:T,cb:F}\n'
            'fn main()->i32{let v:u8=7;'+pre+'let r:_=R{'+fields+',cb:||true};'
            'let first:u8=r.a;if first!=1||r.b!=7||!r.cb(){return 1;}return 0;}\n')

def projected(mutate):
    return main('let mut n:i64=4;{let p:&i64=&n;let h:_=Holder{callable:||*p};'
                'let k:_=Holder{callable:h.callable};'+('n=5;' if mutate else '')+
                'if k.callable()!=4{return 1;}}n=6;if n!=6{return 2;}')

plus={
    'literal_first':typed_pair('a:1,b:v'),
    'typed_first':typed_pair('b:v,a:1'),
    'expression_first':typed_pair('a:2-1,b:v'),
    'released_projection':projected(False),
    'minimal':main('let base:i64=99; let h:_=Holder{callable:|x:i64|base+x}; if h.callable(1)!=100{return 1;}'),
    'existing':main('let cb:_=|x:i64|x+1; let h:_=Holder{callable:cb}; let other:_=h; if other.callable(1)!=2{return 1;}'),
    'factory_copy':'struct Holder<F>{callable:F}\nfn make<F>(f:F)->Holder<F>{Holder{callable:f}}\nfn main()->i32{\n  let base:i64=99;\n  let h:_=make(|x:i64|base+x);\n  let other:_=h;\n  if other.callable(1)!=100{return 1;}\n  return 0;\n}\n',
    'mutable':main('let n:i64=4; let mut h:_=Holder{callable:||{n=n+1;n}}; if h.callable()!=5{return 1;} if h.callable()!=6{return 2;}'),
    'shared':main('let n:i64=4;let p:&i64=&n;let h:_=Holder{callable:||*p};if h.callable()!=4{return 1;}'),
    'tagged':'struct Record<F,T>{tag:T,cb:F}\n'+main('let tag:i64=8;let h:_=Record{cb:|x:i64|x+2,tag:tag};if h.cb(h.tag)!=10{return 1;}'),
    'with_member':main('let x:i64=1;let h:_=Holder{callable:||x};let k:_=Holder{callable:h.callable};if k.callable()!=1{return 1;}'),
}
controls={'explicit':'struct Holder<F>{callable:F}\nfn apply<F>(f:F)->i64{\n  let h:Holder<F>=Holder{callable:f};\n  h.callable(1)\n}\nfn main()->i32{\n  let base:i64=99;\n  if apply(|x:i64|base+x)!=100{return 1;}\n  return 0;\n}\n'}
minus={
    'outside_u8':typed_pair('a:256,b:v'),
    'typed_conflict':typed_pair('a:typed,b:v','let typed:i16=1;'),
    'live_projection':projected(True),
    'ordinary':main('let n:_=7;'),
    'ordinary_record':main('let h:_=Holder{callable:3};'),
    'noncallable_factory':holder+'fn make()->Holder<i64>{Holder{callable:3}} fn main(){let h:_=make();}',
    'duplicate':main('let cb:_=||1;let h:_=Holder{callable:cb,callable:cb};'),
    'extra':main('let h:_=Holder{callable:||1,bad:3};'),
    'missing':'struct Pair<F>{cb:F,n:i64} '+main('let p:_=Pair{cb:||1};'),
    'wrong_field':'struct Pair<F>{cb:F,n:bool} '+main('let p:_=Pair{cb:||1,n:3};'),
    'conflicting':'struct Pair<F>{a:F,b:F} '+main('let p:_=Pair{a:|x:i64|x,b:|x:i64|x};'),
    'wrong_argument':main('let h:_=Holder{callable:|x:i64|x};h.callable(true);'),
    'wrong_result':main('let h:_=Holder{callable:|x:i64|->bool{x}};'),
    'immutable':main('let n:i64=4;let h:_=Holder{callable:||{n=n+1;n}};h.callable();'),
    'live_shared':main('let mut n:i64=4;let p:&i64=&n;let h:_=Holder{callable:||*p};n=5;h.callable();'),
    'escape':holder+'fn bad()->&i64{let n:i64=9;let p:&i64=&n;let h:_=Holder{callable:||->&i64{p}};h.callable()}fn main(){}',
    'capture_owner':'struct Resource{n:i64} '+main('let r:own Resource=unsafe{Resource{n:7} as own Resource};let h:_=Holder{callable:||r.n};'),
    'reassign':main('let mut h:_=Holder{callable:|x:i64|x};h=Holder{callable:|x:i64|x};'),
    'no_annotation':main('let h:_=Holder{callable:|x:i64|{return x;}};'),
}

def check(args,out,role,cc):
    cases={**plus,**controls,**minus}
    original=(ROOT/"tests/regressions/closures.aeth").read_text()
    cases["original"]=original
    cases["exclusive"]=main("let mut x:i64=17;let p:&mut i64=&mut x;let f:_=||*p;")
    results=[]
    env=dict(os.environ)
    env.pop("AETHER_PATH",None)
    for tag,text in cases.items():
        wanted=tag not in minus and (role!="native" or tag not in {"original","exclusive"})
        file=out/(tag+".aeth")
        file.write_text(text)
        for backend in ("c","llvm"):
            base=[file,"--backend",backend,"--sysroot",args.sysroot]
            row=dict(compiler=role,case=tag,backend=backend,accepted=wanted)
            p=subprocess.run([cc,"check",*base,"--error-format","json"],env=env,capture_output=True,timeout=30)
            if p.returncode not in (0,1) or (p.returncode==0)!=wanted:
                raise AssertionError((row,p.returncode,p.stderr[:360]))
            if not wanted:
                err=json.loads(p.stderr)
                row["code"]=err["code"]
                assert err["severity"]=="error"
                if tag in ("original","exclusive"):
                    assert "exclusive reference" in err["message"]
                    if tag=="original":
                        # The capture diagnostic points to the binding's declaration.
                        assert "let exclusive:&mut i64=" in original.splitlines()[err["location"]["line"]-1]
                elif tag=="live_projection":
                    assert err["code"]=="E2302"
                elif tag=="no_annotation":
                    assert err["code"]=="E2403"
            elif args.execute and tag in plus|controls:
                for opt in ("0","3"):
                    exe=out/"record"
                    subprocess.run([cc,"build",*base,"-O"+opt,"-o",exe],env=env,check=True,
                                   stdout=subprocess.PIPE,timeout=60)
                    r=subprocess.run([exe],check=True,capture_output=True,timeout=5)
                    assert not r.stdout and not r.stderr
                row["ran"]=["O0","O3"]
            results.append(row)
    return results


if __name__=="__main__":
    if not __debug__:
        raise SystemExit("run without -O")
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seed",type=Path)
    p.add_argument("--native",type=Path)
    p.add_argument("--work-dir",type=Path,required=True)
    p.add_argument("--sysroot",type=Path,default=ROOT)
    p.add_argument("--execute",action="store_true")
    a=p.parse_args()
    if not (a.seed or a.native):
        p.error("supply --seed and/or --native")
    a.work_dir.mkdir(parents=True,exist_ok=True)
    dest=Path(tempfile.mkdtemp(dir=a.work_dir.resolve(),prefix="records-"))
    data=[]
    for label,compiler in (("seed",a.seed),("native",a.native)):
        if compiler:
            data+=check(a,dest,label,compiler.resolve())
    (dest/"records.json").write_text(json.dumps(data,indent=2)+"\n")
    print(dest,len(data),"checks",2*sum("ran" in row for row in data),"executions")
