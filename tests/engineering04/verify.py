"""Real multi-package checks, corruption, counterexamples and IR semantics."""
import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

ROOT=Path(__file__).resolve().parents[2]
FIXTURES=ROOT/"tests/regressions/verify04"
sys.path.insert(0,str(ROOT/"tools/verify"))
from machine import Machine, Trap, Unknown, Excluded
from check_rewrite import validate, check
from window_bounds import compare


def run(compiler,jxz,out):
    out.mkdir(exist_ok=True,parents=True)
    env=dict(os.environ,AETHC=str(compiler),AETHER_BACKEND="llvm",AETHER_VERIFY=str(ROOT/"tools/verify/aether-verify"))
    records=[]
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        root=Path(tmp)/"project"
        shutil.copytree(ROOT/"examples/verified",root,ignore=shutil.ignore_patterns("target"))
        app=root/"app"
        def verify(*args,status=0,backend="llvm"):
            start=time.monotonic()
            p=subprocess.run([jxz,"verify","--json",*args],cwd=app,
                             env=dict(env,AETHER_BACKEND=backend),text=True,capture_output=True,timeout=35)
            assert p.returncode==status, (args,p.returncode,p.stdout[-800:],p.stderr)
            item=json.loads(p.stdout)
            records.append(dict(args=args,exit=status,backend=backend,ms=(time.monotonic()-start)*1000,
                               **{k:v for k,v in item.items() if k!="binding"}))
            return item
        ok=verify("--strict","--certificate","valid.json")
        assert ok["counts"]=={"checked":7,"counterexample":0,"unknown":0}
        assert {c["rule"] for r in ok["results"] for c in r["claims"]}>={
            "initiation","preservation","precondition","postcondition","index","no-wrap"}
        assert len(verify("--module","queue")["results"])==5
        fifo=next(x for x in ok["results"] if x["name"]=="relay")
        rules=[c["rule"] for c in fifo["claims"]]
        assert rules.count("checked-call")==3 and rules.count("call-precondition")==6
        assert rules.count("index-store")==2 and rules.count("preservation")==4
        assert any(c["rule"]=="read-after-write" for r in ok["results"] for c in r["claims"])
        ir=json.loads(subprocess.check_output([jxz,"proof-ir","--frozen"],cwd=app,env=env))
        relay=next(f for f in ir["functions"] if f["name"]=="relay")
        # Finite functional check, distinct from proving the bounds for all data.
        source=[3,14,1,59,2,65,35,89]
        fifo_cases=0
        for capacity in range(1,9):
            for head in range(capacity):
                for count in range(capacity+1):
                    got=Machine(ir).run(relay,[source,head,capacity,count])
                    assert got==source[:count]+[0]*(8-count),(head,capacity,count,got)
                    fifo_cases+=1
        assert fifo_cases==240
        assert verify("--function","fill","--execute","[29]")["result"]==29
        assert verify("--function","fill","--execute","[33]",status=1)["kind"]=="excluded"
        assert verify("--function","fill","--execute","[29]","--fuel","10",status=1)["kind"]=="unknown"
        assert verify("--all","--strict",status=2)["counts"]["unknown"]>=1
        verify("--function","missing",status=2)
        verify("--timeout","0.000001",status=2)
        def reject(*extra,proof="valid.json",backend="llvm"):
            result=verify("--replay",proof,*extra,backend=backend,status=2)
            assert "certificate rejected" in result["error"],result
        assert verify("--replay","valid.json")["replayed"]
        reject("-O2")
        reject(backend="c")
        reject("--module","shape")
        for kind in ("bits","claim","line","status","target","via"):
            document=json.loads((app/"valid.json").read_bytes())
            if kind=="via":
                calls=next(r["claims"] for r in document["results"] if r["name"]=="relay")
                next(c for c in calls if c["rule"]=="call-precondition")["via"]=[0]
            if kind=="bits":
                document["binding"]["bits"]=32
            if kind=="claim":
                document["results"][1]["claims"][-1]["bounds"][1]=8
            if kind=="line":
                document["results"][1]["claims"][-1]["line"]=99
            if kind=="status":
                document["results"][0]["kind"]="unknown"
            if kind=="target":
                document["binding"]["target"]="aarch64-unknown-none"
            (app/"forged").write_text(json.dumps(document,sort_keys=True,separators=(",",":"))+"\n")
            reject(proof="forged")
        for dep in ("queue/src/lib.aeth","shape/Jxz.toml"):
            path=root/dep
            old=path.read_bytes()
            path.write_bytes(old+b"\n")
            reject()
            path.write_bytes(old)
        native_traps=0
        def trigger(repro, name):
            nonlocal native_traps
            for backend in ("c","llvm"):
                exe=out/"trigger"
                subprocess.run([compiler,"build",repro,"--backend",backend,"-O2","-o",exe],
                               check=True,capture_output=True,timeout=30)
                code=subprocess.run([exe],cwd=out,timeout=3).returncode
                assert code in (-signal.SIGILL,-signal.SIGTRAP),(name,backend,code)
                native_traps+=1
        # Witnesses must reproduce via the IR interpreter and both native emitters.
        for name,dep,before,bug,unknown in [
            ("read_slot","queue","i<used","i<=used","i<opaque(used)"),
            ("next_slot","queue","head+1>=capacity","head+1>capacity","head+1>=opaque(capacity)"),
            ("checked_count","shape","ensures result==length","ensures result==length+1","ensures result==opaque(length)"),
            ("relay","queue","tail=next_slot(tail,capacity)","tail=next_slot(tail,used)","tail=next_slot(tail,opaque(capacity))"),
            ("relay","queue","slots[tail]=","slots[capacity]=","slots[opaque(tail)]="),
            ("replace_slot","queue","storage[index]=item;","storage[index]=item+1;","storage[index]=opaque(item);"),
            ("fill","queue","i+=1","i+=2","i+=opaque(1)")]:
            lib=root/dep/"src/lib.aeth"
            original=lib.read_text()
            assert original.count(before)==1
            lib.write_text(original.replace(before,bug))
            result=verify("--function",name,"--strict",status=1)["results"][0]
            assert result["kind"]=="counterexample"
            witness=result["witness"]
            exec_result=verify("--function",name,"--execute",json.dumps(witness["args"]),status=1)
            assert exec_result["kind"]=="trap" and exec_result["reason"]==witness["trap"]
            args=",".join("[0;8]" if isinstance(x,list) else str(x) for x in witness["args"])
            repro=out/(name+"-"+str(native_traps//2)+".aeth")
            repro.write_text(lib.read_text()+"\nfn main()->i32{"+name+"("+args+");0}\n")
            trigger(repro,name)
            lib.write_text(original.replace(before,unknown)+"\nfn opaque(x:u32)->u32 pure{x}\n")
            report=verify("--function",name,"--strict",status=2)["results"][0]
            assert report["kind"]=="unknown" and "call" in report["reason"],report
            lib.write_text(original)
        assert verify("--replay","valid.json")["replayed"]
        main=app/"src/main.aeth"
        paths=(FIXTURES/"paths.aeth").read_text()
        main.write_text(paths)
        assert "JSON array" in verify("--function","main","--execute","{}",status=2)["error"]
        merged=verify("--function","deeper","--strict")["results"][0]
        assert any(len(c.get("via",[]))==2 for c in merged["claims"])
        assert any(c.get("exits")==2 for c in merged["claims"])
        assert verify("--function","copied","--strict")["counts"]["checked"]==1
        for name,arg in (("short_read","true"),("changed","1"),("maybe_alias","0")):
            failure=verify("--function",name,"--strict",status=1)["results"][0]
            assert failure["kind"]=="counterexample"
            assert failure["witness"]["args"]==[int(arg=="true" or arg=="1")]
            repro=out/(name+".aeth")
            repro.write_text(paths.split("fn main()")[0]+"fn main()->i32{"+name+"("+arg+");0}\n")
            trigger(repro,name)
        finite=(FIXTURES/"finite.aeth").read_text()
        main.write_text(finite)
        def all_inputs(name,*opts,status=0):
            return verify("--function",name,"--exhaustive",*opts,status=status)
        small=all_inputs("folded","--certificate","small.json")
        row=small["results"][0]
        assert row["kind"]=="exhaustive" and small["counts"]["checked"]==0
        assert row["domain"]["tested"]==row["domain"]["accepted"]==256
        assert all_inputs("folded","--replay","small.json")["replayed"]
        for opts in [("--fuel","1200","--exhaustive"),()]:
            verify("--function","folded",*opts,"--replay","small.json",status=2)
        receipt=app/"small.json"
        receipt.write_bytes(receipt.read_bytes().replace(b'"accepted":256',b'"accepted":255'))
        all_inputs("folded","--replay","small.json",status=2)
        assert all_inputs("folded","--fuel","2",status=2)["results"][0]["incomplete_input"]==[0]
        assert all_inputs("swap")["results"][0]["domain"]["excluded"]==4032
        assert all_inputs("sum")["results"][0]["domain"]["accepted"]==65536
        assert all_inputs("blocked",status=2)["results"][0]["domain"]["excluded"]==256
        assert "65536" in all_inputs("large",status=2)["results"][0]["reason"]
        assert verify("--function","hole","--strict",status=2)["results"][0]["kind"]=="unknown"
        hole=all_inputs("hole",status=1)["results"][0]
        assert hole["kind"]=="counterexample" and hole["witness"]["args"]==[117]
        assert hole["domain"]["tested"]==118 and hole["domain"]["accepted"]==117
        assert verify("--function","hole","--execute","[117]",status=1)["kind"]=="trap"
        all_inputs("folded","--strict",status=2)
        verify("--exhaustive",status=2)
        repro=out/"finite-hole.aeth"
        repro.write_text(finite.split("fn main()")[0]+"fn main()->i32{hole(117);0}\n")
        trigger(repro,"hole")
        # A borrowed window with a relative index needs the relationship
        # between end-start and i, not just independent interval bounds.
        views=(FIXTURES/"views.aeth").read_text()
        main.write_text(views)
        window=verify("--strict","--certificate","window.json")
        assert window["counts"]=={"checked":6,"counterexample":0,"unknown":0}
        assert verify("--strict","--replay","window.json")["replayed"]
        checked={r["name"]:r["claims"] for r in window["results"]}
        assert [q["bounds"] for q in checked["slice_value"] if q["rule"]=="index"]==[[0,7]]
        assert any(q["rule"]=="shared-array" and q["extent"]==8 for q in checked["slice_value"])
        assert any(q["rule"]=="read-after-write" for q in checked["caller"])
        assert [q["bounds"] for q in checked["second"] if q["rule"]=="index"]==[[1,7]]
        assert {"checked-call","call-precondition","read-after-write","postcondition"} <= {
            q["rule"] for q in checked["forwarded"]}
        assert any(q["rule"]=="postcondition" for q in checked["delayed"])
        # Subtraction without the ordering guard is allowed to wrap. A
        # reversed difference must not reuse the ordered term, either.
        for wrong in (views.replace("i<end-start, requires start<=end", "i<end-start"),
                      views.replace("i<end-start, requires start<=end", "i<start-end, requires start<=end")):
            main.write_text(wrong)
            outcome=verify("--function","delayed","--strict",status=1)["results"][0]
            assert outcome["kind"]=="counterexample" and outcome["witness"]["trap"]=="postcondition"
            assert verify("--function","delayed","--execute",
                          json.dumps(outcome["witness"]["args"]), status=1)["kind"]=="trap"
        main.write_text(views)
        fixed=("--function","slice_value","--execute")
        assert verify(*fixed,json.dumps([source,4,8,3]))["result"]==89
        assert verify(*fixed,json.dumps([source,4,4,0]),status=1)["kind"]=="excluded"
        for bad in [source[:-1],source+[0],[-1]*8]:
            assert verify(*fixed,json.dumps([bad,0,1,0]),status=1)["kind"]=="unknown"
        fragment=views[views.index("fn slice_value"):views.index("fn caller")]
        for case,old,new in (
            ("inclusive","i<end-start","i<=end-start"),
            ("wrap","requires start<=end, ",""),
            ("changed-base","data[start+i]","let base:u32=8;data[base+i]"),
            ("stale","start:u32","start:mut u32")
        ):
            text=fragment.replace(old,new)
            if case=="stale":
                text=text.replace("data[start+i]","start=8;data[start+i]")
            main.write_text(text+"fn main()->i32{0}\n")
            failure=verify("--function","slice_value","--strict",status=1)["results"][0]
            witness=failure["witness"]
            assert failure["kind"]=="counterexample" and witness["trap"]=="index out of range"
            assert verify(*fixed,json.dumps(witness["args"]),status=1)["kind"]=="trap"
            args=",".join(str(x) for x in witness["args"][1:])
            repro=out/("window-"+case+".aeth")
            repro.write_text(text+"fn main()->i32{let values:[u32;8]=[0;8];slice_value(&values,"+args+");0}\n")
            trigger(repro,"window-"+case)
        for unsupported in (fragment.replace("&[","&mut ["),
                            fragment.replace("data[start+i]","data[helper(start+i)]")+
                            "fn helper(i:u32)->u32 pure {i}\n"):
            main.write_text(unsupported+"fn main()->i32{0}\n")
            failure=verify("--function","slice_value","--strict",status=2)["results"][0]
            assert failure["kind"]=="unknown" and "witness" not in failure
        main.write_text(views.replace("u32;8","u32;9").split("fn main()")[0]+"fn main()->i32{0}\n")
        reject("--strict",proof="window.json")
    def load(name,*opts):
        return json.loads(subprocess.check_output([compiler,"proof-ir",FIXTURES/name,*opts]))
    ir=load("views.aeth")
    window=next(f for f in ir["functions"] if f["name"]=="slice_value")
    windows=dict(valid=0,excluded=0)
    for start in range(9):
        for end in range(9):
            for offset in range(10):
                valid=start<=end and offset<end-start
                try:
                    actual=Machine(ir).run(window,[source,start,end,offset])
                    assert valid and actual==source[start+offset]
                    windows["valid"]+=1
                except Excluded:
                    assert not valid
                    windows["excluded"]+=1
    assert windows==dict(valid=120,excluded=690)
    ir=load("integers.aeth")
    functions={n["name"]:n for n in ir["functions"]}
    def eval_(name,args):
        return Machine(ir).run(functions[name],args)
    assert eval_("main",[])==0
    for x,y in [(1,0),(-128,-1)]:
        try:
            eval_("quotient",[x,y])
        except Trap as t:
            assert "division" in str(t)
        else:
            raise AssertionError((x,y))
    for x in range(-128,128):
        for y in range(-128,128):
            assert eval_("wrap",[x,y])==(x+y+128)%256-128
    ir=load("moves.aeth")
    exercise=next(f for f in ir["functions"] if f["name"]=="exercise")
    for n in (5,-3):
        m=Machine(ir)
        assert m.run(exercise,[n])==max(n,0)
        assert [e["args"][0]["n"] for e in m.events if "drop" in e]==[2,n]
    rewrite=check([compiler,FIXTURES/"identity.aeth"])
    assert len(rewrite["claims"])==7
    orig=load("identity.aeth")
    altered=load("identity.aeth","--fold-identities")
    altered["functions"][-1]["body"][0]["body"][0]["x"]["v"]=42
    try:
        validate(orig,altered)
    except ValueError:
        pass
    else:
        raise AssertionError("unexpected rewrite accepted")
    sizes=[]
    observed={}
    for b in ("c","llvm"):
        for source in sorted(FIXTURES.glob("*.aeth")):
            for flag in ([],["--fold-identities"]):
                exe=out/"program"
                cmd=[compiler,source,"--backend",b,*flag,"-O0","-o",exe]
                subprocess.run(cmd,check=True,capture_output=True,timeout=30)
                executed=subprocess.run([exe],check=True,capture_output=True,timeout=5)
                if source.name=="paired_calls.aeth":
                    assert len(executed.stdout.splitlines())==4096
                assert observed.setdefault(source.name,executed.stdout)==executed.stdout,(b,source.name,flag)
                assert not executed.stderr,executed.stderr[:2048]
                emitted=out/"emitted"
                subprocess.run(cmd[:-1]+[emitted,"--emit-"+b],check=True,capture_output=True)
                sizes.append(dict(backend=b,source=source.name,fold=bool(flag),executable=exe.stat().st_size,
                                  ir=emitted.stat().st_size))
            if source.name=="identity.aeth":
                assert sizes[-1]["ir"]<sizes[-2]["ir"]
    assert native_traps==30
    data=dict(checks=records,window_arithmetic=compare(),wrap_pairs=65536,native_traps=native_traps,fifo_cases=fifo_cases,windows=windows,rewrite=rewrite,sizes=sizes)
    (out/"verify.json").write_text(json.dumps(data,indent=2)+"\n")
    print(len(records),"JXZ checks,",native_traps,"native traps,",fifo_cases,"FIFO cases, 65536 i8 pairs,",
          len(sizes),"native reference runs, 7 identities")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for flag in ("compiler","jxz","work-dir"):
        p.add_argument("--"+flag,type=Path,required=True)
    a=p.parse_args()
    run(a.compiler.resolve(),a.jxz.resolve(),a.work_dir.resolve())
