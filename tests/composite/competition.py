#!/usr/bin/env python3
"""Check real graph competition, measurement reuse and linked execution."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sdk",type=Path,required=True)
    p.add_argument("--bin-dir",type=Path,help="full kit providing optional hardware compilers")
    p.add_argument("--work-dir",type=Path,required=True)
    p.add_argument("--hardware",choices=("none","metal","vulkan","both"),default="none")
    p.add_argument("--peers",action="store_true",help="require rustc, Node and wasm-ld")
    p.add_argument("--rounds",type=int,default=7)
    a=p.parse_args()
    if not __debug__: p.error("use a non-optimized interpreter")
    if a.hardware!="none" and a.bin_dir is None: p.error("--bin-dir required to run GPU tests")
    sdk=a.sdk.resolve(strict=True)
    work=a.work_dir.resolve()
    if work==sdk or sdk in work.parents: p.error("choose a directory outside the SDK")
    work.mkdir(parents=True,exist_ok=False)
    examples=sdk/"examples/composite"
    opt=sdk/"bin/aether-opt"
    env=dict(os.environ,TMPDIR=str(work),AETHER_PYTHON=sys.executable)
    for k in ("AETHC","AETHER_PATH","AETHER_BACKEND"): env.pop(k,None)
    commands=[]
    def run(*cmd,fail=None):
        args=list(map(str,cmd))
        result=subprocess.run(args,env=env,cwd=work,timeout=420,capture_output=True,text=True)
        commands.append(dict(command=args,exit=result.returncode,stderr=result.stderr[-1024:]))
        (work/"commands.json").write_text(json.dumps(commands,indent=2)+"\n")
        if fail:
            assert result.returncode==2 and fail in result.stderr and "Traceback" not in result.stderr,commands[-1]
        else:
            assert not result.returncode,commands[-1]
        return result.stdout

    def request(*args): return json.loads(run(opt,*args,"--json"))
    def build(name,src,*flags,fail=None,mode="tune"):
        target=work/name
        kit=["--bin-dir",a.bin_dir.resolve()] if a.bin_dir else []
        run(opt,mode,src,"--output",target,"--rounds",a.rounds,"--warmup",2,
            "--cache",work/"cache",*kit,*flags,fail=fail)
        if fail:
            assert not (target/"report.json").exists()
            return
        doc=json.loads((target/"report.json").read_bytes())
        assert doc["format"]=="aether.competition.1"
        if mode in ("build","tune"):
            model=doc["model"]
            assert digest(target/model["archive"])==model["sha256"]
            assert doc["validation"]["refused_without_fallback"]
            for size,r in doc["shapes"].items():
                assert r["execution"]["selected"]["verification"]["words"]==int(size)
                assert r["execution"]["portable"]["verification"]["words"]==int(size)
                assert r["execution"]["selected"]["selection"]>0
                assert r["execution"]["portable"]["selection"]==0
                assert r["execution"]["selected"]["runtime"]["error"]==0
                for step in r["plan"]["steps"]:
                    if step["id"]:
                        assert step["id"] in model["linked"] and str(step["id"]) in r["measurements"]
        return doc

    px,math=examples/"pixels.aeth",examples/"math.aeth"
    common=["--functions","swizzle,blend","--symbol","image","--sizes","17,4097"]
    host="llvm,c,direct-llvm,isa,clang"
    if a.peers: host+=",rust,wasm"
    devices=["metal","vulkan"] if a.hardware=="both" else ([] if a.hardware=="none" else [a.hardware])
    policy=[*common,"--backends",",".join([host,*devices]),"--require-all"]
    first=build("online",px,*policy,"--database","db")
    assert first["toolchain"]["compiler_sha256"]==digest(sdk/"bin/aethc-native")
    assert not first["rejections"] and all(c["verified"] for c in first["candidates"])
    assert all(v["profile_source"]=="measured" for v in first["shapes"].values())
    assert set(first["shapes"])=={"17","4097"}
    assert all(c["backend"]!="wasm" or c["id"] not in first["model"]["linked"] for c in first["candidates"])
    # C peers must match the public callback *type*, not just register sizes.
    peer=next(c for c in first["candidates"] if c["backend"]=="clang")
    (work/"signature.c").write_text('#include "ac_host.h"\n#include "online/'+peer["source"]+
                                    '"\nACKernel checked = '+peer["symbol"]+';\n')
    run(sdk/"bin/aether-cc","-std=c11","-Werror","-I",sdk/"include","-fsyntax-only","signature.c")
    explain=request("explain","online","--shape",4097)
    assert explain["shapes"]=={"4097":first["shapes"]["4097"]}
    export=request("profiles","--database","db","--export","trials.json")
    restored=request("profiles","--database","restored","--import","trials.json")
    assert restored["records"]==export["records"] and restored["imported"]==2
    repeated=build("offline",px,*policy,"--database","restored","--offline-match",mode="build")
    assert repeated["model"]==first["model"]
    for n,r in repeated["shapes"].items():
        assert r["profile_source"]=="reused" and r["plan"]==first["shapes"][n]["plan"]
    for c in repeated["candidates"]:
        if not c["domain"] and c["backend"]!="wasm": assert c["cache"]=="local-hit"
    broken=json.loads((work/"trials.json").read_bytes())
    broken["trials"][0]["measurements"]["rounds"]+=1
    (work/"changed.json").write_text(json.dumps(broken))
    run(opt,"profiles","--database","rejected","--import","changed.json",fail="corrupt trial")
    assert not (work/"rejected").exists()
    build("changed_offset",px,*policy,"--database","restored","--offline-match","--offset",1,
          fail="no exact cached measurements")
    build("bad_budget",px,*common,"--budget",1,fail="budget cannot cover")
    build("bad_pin",px,*common,"--pin","llvm",fail="one verified backend")
    build("unknown",px,*common,"--backends","invented",fail="unknown backend")
    build("bad_float_device",math,"--functions","quadratic","--backends","metal",
          "--require-all",fail="no verified metal")
    assert any("strict float" in r["reason"] for r in json.loads(
        (work/"bad_float_device/rejected.json").read_bytes())["rejections"])
    build("missed_pin",px,*common,"--pin","c,llvm","--budget",2,fail="pin unavailable")
    build("misplaced_pin",px,*common,"--pin","c,llvm",mode="verify",fail="require tune or build")
    build("limit",px,*common,"--memory",4096,fail="exceed --memory")
    for bad,graph,reason in (("forward",[dict(function="blend",y=1)],"graph reference"),
                             ("unused",["swizzle",dict(function="blend",x="x")],"unreachable"),
                             ("type",[dict(function="blend",x=False)],"graph reference")):
        (work/"bad.json").write_text(json.dumps(graph))
        build(bad,px,"--graph","bad.json",fail=reason)
    fp=build("strict",math,"--functions","bias,quadratic","--sizes","3,17,4097",
             "--backends",host,"--offset",1,"--require-all")
    assert fp["precision"]==dict(dtype="f32",max_device_ulp=0)
    assert all(c["verification"]["max_ulp"]==0 for c in fp["candidates"] if c["verified"])
    pins=["c","direct-llvm","isa","llvm"]
    if devices: pins[:len(devices)]=devices
    fork=build("fork",px,"--graph",examples/"fanout.json","--sizes","65,1025",
               "--backends",",".join(dict.fromkeys(pins)),"--pin",",".join(pins),"--require-all")
    names={q["id"]:q["backend"] for q in fork["candidates"]}
    for record in fork["shapes"].values():
        assert [names[s["id"]] for s in record["plan"]["steps"]]==pins
        stats=record["execution"]["selected"]["runtime"]
        assert stats["calls"]==4-len(devices) and stats["dispatches"]==len(devices)
        if devices: assert stats["uploaded"] and stats["downloaded"]
    # Repeated functions share implementations, but each placement still
    # needs a plan. Exercise the bounded 1024-placement frontier.
    long=build("chain",px,"--functions",",".join(["difference"]*128),"--max-span",2,
               "--sizes","1025","--search","--backends","llvm,c,direct-llvm,isa")
    plan=long["shapes"]["1025"]["plan"]
    assert plan["placements"]>1024 and plan["screened"]>0
    assert len(plan["steps"])==128 and plan["placements"]-plan["screened"]<=1024
    result=dict(candidates=len(first["candidates"]),archive=first["model"]["sha256"],
                samples=a.rounds,profiles=restored["imported"],pinned=pins,
                fp_candidates=len(fp["candidates"]),successful=sum(not c["exit"] for c in commands),
                negative=sum(bool(c["exit"]) for c in commands),placements=plan["placements"],
                screened=plan["screened"],host=first["hardware"],tools=first["toolchain"])
    (work/"competition.json").write_text(json.dumps(result,indent=2)+"\n")
    print(json.dumps({k:v for k,v in result.items() if k not in ("tools","host")}))


if __name__=="__main__":
    main()
