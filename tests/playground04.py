"""Exercise the in-memory Core checker and its bounded Web execution target."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import shutil
import struct
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
EDITOR = "src_aether/core/web_playground.aeth"
WEB = [sys.executable, "-B", "scripts/aether-web.py"]
MIB = 1048576
APR1, APE1, AQI1 = 0x31525041, 0x31455041, 0x31495141
ERRORS = {401:"INVALID",402:"BUDGET",403:"VERSION",404:"UNSUPPORTED",406:"NUMERIC",
          20:"JSON_SYNTAX",22:"JSON_DUPLICATE",23:"JSON_TYPE",24:"JSON_RANGE"}
MATH = """pub fn square(x:f64)->f64 pure {x*x}
pub fn delta(x:i32,y:i32)->i32 {x-y}
"""
EDGE = """use ops::square as sq;
pub fn scaled(x:f64)->f64 {sq(x)*0.5}
"""
CORE = """use edge::scaled;
use ops;
fn score(x:f64, y:f64, bias:i32, enabled:bool)->f64 {
    let d:i32=ops::delta(bias,2);
    if enabled {scaled(x)+ops::square(y)+(d as f64)} else {0.0}
}
fn triangle(n:i32)->i32 {
    let mut s:i32=0;
    for i in 0..n {
        if i%3==1 {continue;}
        if i>40 {break;}
        s+=i;
    }
    s
}
fn rotate(n:i32,x:i32,y:i32)->i32 {
    if n==0 {x-y} else {rotate(n-1,y,x)}
}
fn safe(x:i32)->bool {x==0 || (24/x)>3}
"""
KERNEL = """fn kernel(theta:f64,phi:f64) {
    let q:QReg=qreg(2);
    init(q);
    ry(q[0],theta);
    rz(q[0],-phi);
    cx(q[0],q[1]);
    suspend();
    reset(q);
    qfree(q);
}
"""


def check(ok, msg):
    if not ok:
        raise AssertionError(msg)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dump(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)+"\n")


def compact(data):
    return json.dumps(data, ensure_ascii=False, separators=(",",":"), allow_nan=False)


def workspace(source, name="main", args=(), extra=(), limit=100000):
    files = [{"path":"main.aeth","source":source}]
    files.extend({"path":p,"source":s} for p,s in extra)
    return {"version":1,"entry":"main.aeth","function":name,"args":list(args),"files":files,"limit":limit}


def examples():
    for i in range(8):
        x,y,enabled = (i-4)*.25,(7-i)*.125,i!=3
        yield "score", [x,y,i,enabled], (.5*x*x+y*y+i-2 if enabled else 0.)
        yield "triangle", [i*9], sum(k for k in range(min(i*9,41)) if k%3!=1)
        yield "rotate", [i,3,10], (7 if i%2 else -7)
        yield "safe", [i], (not i or 24//i>3)


def cases():
    rows = []
    def add(name, source, expected=None, *, op=1, error=None, path=None, detail=None, capacity=65536):
        data = compact(source) if isinstance(source,dict) else source
        rows.append(dict(name=name,text=data,expected=expected,op=op,error=error,path=path,
                         detail=detail,capacity=capacity))
    def reject(name, source, error="COMPILE", **kw):
        add(name,source,error=error,**kw)

    for i,(name,args,result) in enumerate(examples()):
        data = workspace(CORE,name,args,[("ops.aeth",MATH),("edge.aeth",EDGE)])
        if i%2:
            data["files"].reverse()
        add(f"reference-{i}",data,result)
    main = workspace("fn main()->i32{42}")
    add("simple",main,42)
    data = workspace("fn main()->i32 {let mut k:i32=0;while k<5 {k+=1;}k}")
    add("loop",data,5)
    add("typed-division",workspace("fn main()->i32{let mut x:i32=-17;x/=5;x}"),-3)
    add("decimal-separators",workspace("fn f()->f64{3.14_15}","f"),3.1415)
    add("specific-entry",{**main,"entry":"app.aeth","files":[{"path":"app.aeth","source":"fn main()->i32{8}"}]},8)
    add("max-functions",workspace("fn main()->i32{8}"+"".join(f"fn f{i}()->i32{{1}}" for i in range(63))),8)
    add("check-does-not-run",workspace("fn main()->i32{loop{} 0}",limit=10),op=2)
    add("check-no-division",workspace("fn main()->i32 {1/0}"),op=2)
    add("minimum",workspace("fn main()->i32{-2147483648}"),-2147483648)
    add("remainder",workspace("fn f(x:i32)->i32{x%5}","f",[-12]),-2)
    add("fraction",workspace("fn f(x:f64)->i32{x as i32}","f",[-12.875]),-12)
    add("yield",workspace("fn f(x:i32)->i32 {let v:i32=if x<0 {-x}else{x};v*2}","f",[-11]),22)
    add("return-from-value",workspace("fn f(x:i32)->i32 {let v:i32=if x<0 {return 9;}else{x};v*2}","f",[-11]),9)
    add("scope",workspace("fn main()->i32 {let x:i32=4;{let x:i32=7; x+1;} x}"),4)
    add("short-circuit",workspace("fn f(x:i32)->bool{x!=0 && 24/x>0}","f",[0]),False)
    add("module-alias",workspace("use ops as num;fn main()->i32{num::delta(10,6)}",extra=[("ops.aeth",MATH)]),4)
    add("max-files",workspace("use m1::f;fn main()->i32{f()}",
        extra=[(f"m{i}.aeth",f"use m{i+1}::f as g;pub fn f()->i32{{g()+1}}") for i in range(1,7)]
            +[("m7.aeth","pub fn f()->i32{1}")]),7)
    add("limit-exact",workspace("fn main()->i32{42}",limit=3),42)
    exact=compact(main)
    add("exact-bytes",exact.ljust(8192),42)
    for i,x in enumerate([-math.pi,-.82,0,.01,math.pi/2,math.pi,2*math.pi]):
        add(f"kernel-{i}",workspace(KERNEL,"kernel",[x,.25]),{"theta":x,"phi":.25})
    add("kernel-check",workspace(KERNEL,"kernel",[1.5,-.08]),{"theta":1.5,"phi":-.08},op=2)

    for key,source in {
        "type":"fn main()->i32{false}",
        "late-type":"fn main()->i32{42}fn bad()->i32{true}",
        "dead-arm":"fn main()->i32{if true {42}else{false}}",
        "missing-return":"fn f(x:i32)->i32{if x>0{return x;}}fn main()->i32{f(2)}",
        "immutable":"fn main()->i32{let a:i32=2;a+=1;a}",
        "nonfinite-literal":"fn main()->i32{1.0e999 as i32}",
        "missing-input":"fn main()->i32{not_a_function(1)}",
        "extern":'extern "C"{fn aw_now()->f64;}fn main()->i32{0}',
        "host":"fn main()->i32{println_i64(3);0}",
        "pointer":"fn f(p:*u8)->i32{0}fn main()->i32{0}",
        "memory":"fn main()->i32 {unsafe {1}}",
        "raw-code":'fn main()->i32{let x:*u8="<b>draft</b>";42}',
        "closure":"fn main()->i32 {let f:_=|x:i32|x+1; f(4)}",
        "generic":"fn id<T>(t:T)->T{t}fn main()->i32{id(1)}",
        "array":"fn main()->i32{let a:[i32;2]=[1,2];a[1]}",
        "untyped-import":"use missing;fn main()->i32{1}",
        "standard-library":"use fs::open;fn main()->i32{42}",
        "implicit":"fn main()->i32{ops::delta(3,2)}",
        "attribute":"#![no_main] fn main()->i32{42}",
        "lex":"fn main()->i32{42 /*",
        "parse":"fn main()->i32{let =2;2}",
        "unsupported-operator":"fn main()->i32{3<<2}",
        "string-symbol":"fn main()->i32{42}static bad:i32=0;",
    }.items():
        reject(key,workspace(source))
    for key,source,dep in [
        ("private","use ops::g;fn main()->i32{g()}","fn g()->i32{1}"),
        ("private-path","use ops;fn main()->i32{ops::g()}","fn g()->i32{1}"),
        ("wildcard","use ops::*;fn main()->i32{g()}","pub fn g()->i32{1}"),
        ("local-overlap","use ops::g;fn g()->i32{2}fn main()->i32{g()}","pub fn g()->i32{1}"),
        ("ambiguous","use ops::g;use ops::g;fn main()->i32{g()}","pub fn g()->i32{1}"),
        ("cycle","use ops::g;pub fn main()->i32{g()}","use main::main;pub fn g()->i32{main()}"),
        ("unreachable","fn main()->i32{42}","pub fn g()->i32{1}"),
        ("late-use","fn main()->i32{1} use ops;","pub fn f()->i32{0}"),
        ("reserved-alias","use ops::g as fn;fn main()->i32{1}","pub fn g()->i32{1}"),
    ]:
        reject(key,workspace(source,extra=[("ops.aeth",dep)]))
    reject("diagnostic",workspace("use ops::f;fn main()->i32{f()}",extra=[("ops.aeth","pub fn f()->i32 {\n missing\n}")]),
           path="ops.aeth",detail="E2001")
    for key,fn,args in [("missing","fn f(x:i32)->i32{x}",[]),("extra","fn f()->i32{1}",[2]),
                        ("float-int","fn f(x:i32)->i32{x}",[1.2]),("bool-int","fn f(x:bool)->bool{x}",[1]),
                        ("wide-int","fn f(x:i32)->i32{x}",[2147483648])]:
        reject(key,workspace(fn,"f",args))
    for key,src in [
        ("zero-div","fn main()->i32{1/0}"),("int-overflow","fn main()->i32{2147483647+1}"),
        ("int-min","fn main()->i32{(-2147483648)/(-1)}"),
        ("int-rem","fn main()->i32{1%0}"),
        ("int-compound","fn main()->i32{let mut x:i32=2147483647;x*=3;x}"),
        ("cast","fn main()->i32{1.0e120 as i32}"),
        ("float-overflow","fn f()->f64 {1.0e200*1.0e200}fn main()->i32{f() as i32}"),
    ]:
        reject(key,workspace(src),"NUMERIC")
    reject("step",workspace("fn main()->i32{42}",limit=2),"BUDGET")
    reject("unbounded",workspace("fn main()->i32{loop{}0}"),"BUDGET")
    reject("recursion",workspace("fn main()->i32{main()}"),"BUDGET")
    reject("functions",workspace("fn main()->i32{8}"+"".join(f"fn f{i}()->i32{{1}}" for i in range(64))),"BUDGET")
    reject("params",workspace("fn main()->i32{1}fn g("+",".join(f"a{i}:i32" for i in range(17))+")->i32{1}"),"BUDGET")
    reject("locals",workspace("fn main()->i32{"+"".join(f"let x{i}:i32=1;" for i in range(24))+"main()}"),"BUDGET")
    reject("expressions",workspace("fn main()->i32{"+"1+"*68+"2}"),"BUDGET")
    reject("tokens",workspace("fn main()->i32{"+"1;"*1100+"0}"),"BUDGET")
    reject("nesting",workspace("fn main()->i32{"+"("*65+"2"+")"*65+"}"),"BUDGET")
    reject("long-number",workspace("fn main()->i32{"+"1"*129+"}"),"BUDGET")
    reject("files",workspace("fn main()->i32{2}",extra=[(f"a{i}.aeth","") for i in range(8)]),"BUDGET")
    reject("args",{**main,"args":[0]*17},"BUDGET")
    reject("wire",{**main,"limit":100001},"BUDGET")
    reject("size",exact.ljust(8193),"BUDGET")
    reject("output",main,"BUDGET",capacity=31)
    reject("duplicate-field",'{"version":1,'+exact[1:],"JSON_DUPLICATE")
    reject("schema",{**main,"version":2},"VERSION")
    reject("unknown",{**main,"debug":True},"INVALID")
    reject("nul",workspace("fn main()->i32{2}\0"),"INVALID")
    reject("duplicate-file",{**main,"files":main["files"]*2},"INVALID")
    reject("entry",{**main,"entry":"other.aeth"},"INVALID")
    reject("op",main,"INVALID",op=3)
    for i,name in enumerate(["../x.aeth","/tmp/x.aeth","x/child.aeth","x\\child.aeth","http:source","a\0.aeth",".aeth","a.ath","x"*49+".aeth"]):
        reject(f"file-{i}",workspace("fn main()->i32{42}",extra=[(name,"")]),"INVALID")
    for key,src,args in [
        ("less",KERNEL,[1.0]),("more",KERNEL,[1.,0.,1.]),("reverse",KERNEL.replace("theta:f64","theta:i32"),[1,0]),
        ("wires",KERNEL.replace("qreg(2)","qreg(23)"),[1.,0.]),
        ("resource",KERNEL.replace("qfree(q);",""),[0.,0.]),("before",KERNEL.replace("init(q);",""),[0.,0.]),
        ("after",KERNEL.replace("reset(q);","x(q[0]); reset(q);"),[0.,0.]),
        ("contract",KERNEL.replace(") {",") [requires theta>0.0] {"),[1.,0.]),
        ("control",KERNEL.replace("cx(q[0],q[1]);","cx(q[0],q[0]);"),[0.,0.]),
    ]:
        reject("kernel-"+key,workspace(src,"kernel",args))
    reject("kernel-bool",workspace(KERNEL,"kernel",[1,True]),"NUMERIC")
    reject("kernel-multi",workspace(KERNEL,"kernel",[0.,0.],[("ops.aeth",MATH)]),"UNSUPPORTED")
    return rows


def native_value(data, case):
    tag, = struct.unpack_from("<I",data)
    if tag==APE1:
        _,line,col,n,m,k=struct.unpack_from("<6I",data)
        path=data[24:24+n].decode()
        code=data[24+n:24+n+k].decode()
        message=data[24+n+k:].decode()
        check(len(data)==24+n+m+k and line>0 and col>0 and message, case["name"])
        check(case["error"]==(code if code in ("BUDGET","NUMERIC") else "COMPILE"),(case["name"],code,message))
        check(not case["path"] or case["path"]==path,(case["name"],path))
        check(not case["detail"] or case["detail"]==code,(case["name"],code))
        if case["name"]=="type":
            check((path,code,message)==("main.aeth","E2100","type mismatch: expected i32, got bool"),
                  (path,code,message))
        return dict(path=path,line=line,column=col,diagnostic=code,message=message)
    check(not case["error"],case["name"])
    if tag==AQI1:
        check(len(data)==88 and struct.unpack_from("<3I",data,4)==(1,2,3),case["name"])
        gates=[struct.unpack_from("<4Id",data,16+24*i) for i in range(3)]
        expected=case["expected"]
        check(gates==[(6,0,0,4,expected["theta"]),(7,0,0,5,-expected["phi"]),(8,1,0,6,0.)],(case,gates))
        return dict(gates=gates)
    check(tag==APR1 and len(data)==32,case["name"])
    _,kind,op,steps,files,functions,value=struct.unpack("<6Id",data)
    check(op==case["op"] and 0<files<=functions and math.isfinite(value),case["name"])
    expected=case["expected"]
    if op==2:
        check(steps==0 and value==0,case["name"])
    else:
        check(steps>0 and (kind,value)==({int:1,float:2,bool:3}[type(expected)],expected),(case["name"],value,expected))
    return dict(value=value,steps=steps,type=kind,files=files,functions=functions)


def differential(run,out,compiler,backends):
    program = out/"core"
    program.mkdir()
    (program/"ops.aeth").write_text(MATH)
    (program/"edge.aeth").write_text(EDGE)
    lines = [CORE,'extern "C" {fn printf(format:*u8,...)->i32;}','fn main()->i32 {']
    for name,args,_ in examples():
        values=",".join(compact(x) for x in args)
        lines.append('    printf("%.17g\\n",('+name+'('+values+')) as f64);')
    source=program/"main.aeth"
    source.write_text("\n".join(lines+["    0","}"])+"\n")
    results={}
    for backend in backends:
        exe=program/("run-"+backend)
        run([compiler,"build",source,"--sysroot",ROOT,"--backend",backend,"-O2","-o",exe])
        values=list(map(float,run([exe]).stdout.splitlines()))
        check(values==[float(x) for _,_,x in examples()],(backend,values))
        results[backend]=values
    return results


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler",required=True,type=Path)
    p.add_argument("--work-dir",required=True,type=Path)
    p.add_argument("--backends",choices=["llvm","c"],nargs="+",default=["llvm"])
    p.add_argument("--web",action="store_true",help="build and check WebAssembly and an offline page")
    p.add_argument("--browsers",choices=["chromium","firefox","webkit"],nargs="+",default=[])
    p.add_argument("--require-gpu",choices=["chromium","firefox","webkit"],nargs="+",default=[])
    args=p.parse_args()
    if set(args.require_gpu)-set(args.browsers):
        p.error("--require-gpu must be a subset of --browsers")
    out=args.work_dir.resolve()
    out.mkdir(parents=True,exist_ok=True)
    if any(out.iterdir()):
        p.error("choose an empty --work-dir")
    compiler=args.compiler.resolve()
    report=dict(status="running",compiler=str(compiler),sha256=sha(compiler),platform=platform.platform(),
                source={},commands=[],cases=[])
    for glob in ("src_aether/core/*.aeth","stdlib/web*.aeth","stdlib/qisa.aeth","stdlib/quantum.aeth",
                 "stdlib/json.aeth","stdlib/statevector.aeth","runtime/web/*","scripts/aether-web.py",
                 "examples/web/playground04/*","tests/playground04.py","tests/playground04/*"):
        for path in ROOT.glob(glob):
            if path.is_file():
                report["source"][str(path.relative_to(ROOT))]=sha(path)
    output=out/"playground04.json"
    def run(command,status=0,extra=None):
        command=list(map(str,command))
        start=time.monotonic()
        proc=subprocess.run(command,timeout=420,cwd=ROOT,capture_output=True,text=True,
                    env={**os.environ,"TMPDIR":str(out),**(extra or {})})
        report["commands"].append(dict(command=command,status=proc.returncode,stdout=proc.stdout,stderr=proc.stderr,
                                      seconds=time.monotonic()-start))
        check(proc.returncode in ([status] if isinstance(status,int) else status),
              (command,proc.returncode,proc.stdout[-650:],proc.stderr[-1000:]))
        return proc
    try:
        report["version"]=run([compiler,"--version"]).stdout.strip()
        if shutil.which("git"):
            report["commit"]=run(["git","rev-parse","HEAD"],[0,128]).stdout.strip()
        report["direct"]=differential(run,out,compiler,args.backends)
        native=out/"editor"
        run([*WEB,EDITOR,"--compiler",compiler,"--target","native","-o",native])
        report["native"]=dict(bytes=native.stat().st_size,sha256=sha(native))
        path=out/"request.json"
        reply=out/"reply.bin"
        for item in cases():
            path.write_bytes(item["text"].encode())
            proc=run([native,path,"-",reply,"-",item["op"],42,0,0,0,item["capacity"],32*MIB,3],[0,1])
            stats=json.loads(proc.stderr)
            item["native"]=stats
            report["cases"].append(item)
            if proc.returncode:
                check(item["error"] and ERRORS.get(stats["code"])==item["error"], (item["name"],stats))
                continue
            raw=reply.read_bytes()
            check(len(raw)==stats["written"] and not stats["saved"],item)
            item["sha256"]=sha(reply)
            item["decoded"]=native_value(raw,item)
        print("native",len(report["cases"]),"fixtures",flush=True)
        dump(out/"cases.json",report["cases"])
        if args.web or args.browsers:
            site=out/"site"
            page=out/"playground04.html"
            run([*WEB,"examples/web/lab.aeth","--compiler",compiler,"--profile","quantum",
                 "--ui","examples/web/playground04","--playground",EDITOR,"--out-dir",site,
                 "--single-file","-o",page])
            run([*WEB,"examples/web/fit.aeth","--compiler",compiler,"--scalar-only","--ui","examples/web/fit",
                 "--out-dir",out/"plain"])
            report["page"]=dict(bytes=page.stat().st_size,sha256=sha(page))
            report["manifest"]=json.loads((site/"manifest.json").read_text())
            plain=json.loads((out/"plain/manifest.json").read_text())
            check(not plain["playground"] and "playground.wasm" not in plain["files"],"visitor compiler payload")
            report["visitor"]=plain
            report["legacy"]=json.loads(run(["node","tests/web/editor.mjs",site/"playground.wasm",site/"scalar.wasm",
                                               native,out]).stdout)
            report["web"]=json.loads(run(["node","tests/playground04/protocol.mjs",out]).stdout)
            lab=out/"lab-native"
            run([*WEB,"examples/web/lab.aeth","--compiler",compiler,"--target","native","-o",lab])
            report["quantum"]=json.loads(run(["node","tests/web/quantum.mjs",site,lab,out/"quantum.json"]).stdout)
            tsc=shutil.which("tsc",path=os.pathsep.join([str(Path(os.environ.get("PWROOT",ROOT))/"node_modules/.bin"),
                                                          os.environ.get("PATH","")]))
            if tsc:
                dest=out/"types"
                dest.mkdir()
                shutil.copyfile(site/"aether.d.ts",dest/"aether.d.ts")
                for name in ("web","playground04"):
                    shutil.copyfile(ROOT/"tests"/name/"consumer.ts",dest/(name+".ts"))
                run([tsc,"--strict","--noEmit","--target","ES2022","--lib","ES2022,DOM","--module","ESNext",
                     "--moduleResolution","bundler",dest/"web.ts",dest/"playground04.ts"])
                report["types"]=run([tsc,"--version"]).stdout.strip()
            if args.browsers:
                home=out/"home"
                home.mkdir()
                r=run(["node","tests/playground04/browser.cjs",out],extra={
                    "HOME":str(home),"CFFIXED_USER_HOME":str(home),"FIREFOX_TEST_HOME":str(home),
                    "ENGINES":",".join(args.browsers),"REQUIRE_GPU":",".join(args.require_gpu)})
                print(r.stdout.strip(),flush=True)
                report["browsers"]=json.loads((out/"browser.json").read_text())
        report["status"]="passed"
    except Exception as exc:
        report.update(status="failed",error=str(exc))
        raise
    finally:
        dump(output,report)
        print(report["status"],output)


if __name__=="__main__":
    main()
