"""Exercise a source build or a relocated POSIX kit with only stdlib Python."""
import argparse
import json
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile

from measure import ROOT,checksum,sample
from incremental import parse
from service import Local,ROW


def exercise(args):
    out=args.work_dir.resolve()
    out.mkdir(parents=True,exist_ok=True)
    work=Path(tempfile.mkdtemp(prefix="client Ω ",dir=out))
    env={k:v for k,v in os.environ.items()
         if not k.startswith(("AETHER_","JXZ_","PYTHON")) and k!="AETHC"}
    env.update(TMPDIR=str(work),CC=str(Path(shutil.which(os.environ.get("CC","clang"))).absolute()),
               JXZ_OFFLINE="1",AETHER_BACKEND="llvm")
    result=dict(steps=[],source="package" if args.package else "tree")
    def call(label,*cmd,cwd=work,local=None,accepted=(0,)):
        data,meta=sample(cmd,cwd=cwd,env=env if local is None else local,accepted=accepted)
        result["steps"].append(dict(name=label,**meta))
        return data
    if args.package:
        package=args.package.resolve()
        manifest=package/"manifest.json"
        meta=json.loads(manifest.read_bytes())
        prefix=work/"prefix"
        call("isolated install","sh",ROOT/"install.sh","--package",package,"--prefix",prefix,
             "--manifest-sha256",checksum(manifest))
        root=(prefix/"bin").resolve()
        expected={f["name"]:f["sha256"] for f in meta["artifacts"]}
        expected.update(meta["stdlib"]["files"])
        assert expected=={p.relative_to(root).as_posix():checksum(p) for p in root.rglob("*")
                          if p.is_file() and p!=root/"manifest.json"}
        for required in ["aether-verify","tools/verify/machine.py","scripts/build_inference.sh",
                         "runtime/tasks/platform.c","examples/education/bb84_web.aeth",
                         "examples/security/locker.aeth","examples/web/hybrid/models.mjs",
                         "examples/security/async_infer.aeth","docs/LANGUAGE04.md",
                         "docs/GUIDE.md","docs/AETHER_SCRIPT_SPEC.md","tests/regressions/script04/precedence.ath",
                         "examples/language04/circuit.ath","examples/language04/math.aeth",
                         "examples/language04/pixels.c","examples/language04/config.json",
                         "runtime/graphics/gfx_pool.h","runtime/graphics/gfx_transfer.h",
                         "tests/engineering04/ordinary_language.py","tests/engineering04/numerical_language.py",
                         "tests/engineering04/deployment_types.py","tests/regressions/language04/typed.aeth",
                         "tests/engineering04/hybrid_web.py","tests/engineering04/hybrid_web.mjs",
                         "tests/engineering04/training.py","tests/engineering04/joint.py","tests/engineering04/shots.py",
                         "tests/regressions/learning04/joint.aeth","tests/regressions/learning04/shots.aeth",
                         "tests/engineering04/locker.py","tests/engineering04/provider.py",
                         "tests/engineering04/smoke.py","tests/regressions/security04/pair_snapshot.aeth",
                         "tests/regressions/verify04/views.aeth","tests/regressions/verify04/finite.aeth","docs/LEARNING04.md","docs/TASKS04.md","docs/ASYNC04.md","docs/TASK_COMPUTE04.md"]:
            assert required in expected,required
        assert not any(n.endswith((".db",".pem",".key",".anm",".p12")) for n in expected)
        result.update(source_commit=meta["source_commit"],artifacts=len(expected),manifest=checksum(manifest))
        compiler=root/"aethc-native"
        jxz=root/"jxz-native"
        env["PATH"]=str(prefix/"bin")+os.pathsep+env["PATH"]
    else:
        root=args.sysroot.resolve()
        compiler=args.compiler.resolve(strict=True)
        jxz=args.jxz.resolve(strict=True)
        env["AETHER_PATH"]=str(root/"stdlib")
        env["AETHER_VERIFY"]=str(root/"tools/verify/aether-verify")
    version=call("compiler",compiler,"--version").decode().split()[1]
    assert call("jxz",jxz,"--version").decode().strip()=="jxz "+version
    result.update(version=version,compiler=checksum(compiler),jxz=checksum(jxz))
    env["AETHC"]=str(compiler)
    project=work/"consumers"
    shutil.copytree(root/"examples/verified",project,ignore=shutil.ignore_patterns("target"))
    workspace=[jxz,"workspace"]
    app=[*workspace,"app"]
    call("all members",*workspace,"--all","check","--frozen",cwd=project)
    text=call("run",*app,"run","--frozen",cwd=project)
    assert b"32 slots, cursor 3" in text,text
    report={}
    for i in range(2):
        cmd=[*app,"verify","--strict","--json","--replay" if i else "--certificate","proof.json"]
        # Check the shipping defaults. aethc is the seed; proof-ir is native.
        local=env.copy()
        if args.package:
            local.pop("AETHC")
        report=json.loads(call("replay" if i else "verify",*cmd,local=local,cwd=project))
        assert report["counts"]=={"checked":7,"unknown":0,"counterexample":0}
        assert report["binding"]["tools"][str(compiler)]==checksum(compiler)
    assert report["replayed"]
    view=root/"tests/regressions/verify04/views.aeth"
    windows=json.loads(call("borrowed windows",*app,"verify",view,"--strict","--json",cwd=project,local=local))
    assert windows["counts"]=={"checked":6,"unknown":0,"counterexample":0}
    result["windows"]=windows["counts"]
    assert call("format",*app,"fmt","--frozen",cwd=project,local=local).startswith(b"use queue::")
    assert not json.loads(call("lint",*app,"lint","--frozen",cwd=project,local=local))["diagnostics"]
    result.update(verified=report["counts"],claims=sum(len(x["claims"]) for x in report["results"]))
    builds=[]
    file=project/"app/src/main.aeth"
    artifacts=project/"app/target"
    ordinary=checksum(artifacts/"app")
    debug=artifacts/".jxz-debug"
    program=debug/"program"
    call("workspace debug",*app,"build","--frozen","-g",cwd=project,local=local)
    assert call("debug image",program)==b"32 slots, cursor 3\n"
    expected={program:checksum(program),artifacts/"app":ordinary}
    if sys.platform=="darwin":
        symbols=debug/"program.dSYM/Contents/Resources/DWARF/program"
        expected[symbols]=checksum(symbols)
    old=file.read_bytes()
    file.write_bytes(b"fn main(")
    call("failed debug build",*app,"build","--frozen","--debug",cwd=project,local=local,accepted=(1,))
    file.write_bytes(old)
    for flag in ("--strip","--incremental"):
        call("reject debug "+flag,*app,"build","-g",flag,cwd=project,local=local,accepted=(2,))
    assert all(checksum(p)==value for p,value in expected.items())
    call("redeploy C debug",*app,"build","--debug","--frozen",cwd=project,
         local={**local,"AETHER_BACKEND":"c"})
    assert call("debug C image",program)==b"32 slots, cursor 3\n"
    assert checksum(artifacts/"app")==ordinary
    for stage in ("cold","warm","edit"):
        if stage=="edit":
            assert "cursor 3" in file.read_text()
            file.write_text(file.read_text().replace("cursor 3","cursor three"))
        info=parse(call(stage,*app,"build","--incremental","--frozen","--explain","--jobs=2",cwd=project))
        builds.append(info)
    assert builds[0]["compiled"]>0 and builds[1]["compiled"]==0 and builds[2]["compiled"]>0,builds
    result["units"]=builds
    assert call("new binary",project/"app/target/app")==b"32 slots, cursor three\n"
    denied=call("stale certificate",*app,"verify","--json","--replay","proof.json",cwd=project,accepted=(2,))
    assert "certificate rejected" in json.loads(denied)["error"]
    if sys.platform=="darwin":
        resources=debug/"program.dSYM/Contents/Resources"
        original=resources.with_name("saved-resources")
        resources.rename(original)
        resources.symlink_to(original,target_is_directory=True)
        protected=checksum(symbols)
        call("reject redirected DWARF cleanup",*app,"clean",cwd=project,accepted=(1,))
        assert checksum(symbols)==protected and program.is_file()
        resources.unlink()
        original.rename(resources)
    keep=debug/"unregistered.txt"
    keep.write_text("retain me")
    call("clean managed debug and release builds",*app,"clean",cwd=project)
    assert keep.read_text()=="retain me" and not program.exists() and not (debug/"program.dSYM").exists()
    program.write_text("foreign program")
    call("refuse unregistered debug output",*app,"build","-g",cwd=project,local=local,accepted=(1,))
    assert program.read_text()=="foreign program"
    shadow=artifacts/"external"
    debug.rename(shadow)
    debug.symlink_to(shadow,target_is_directory=True)
    call("refuse redirected debug directory",*app,"build","-g",cwd=project,local=local,accepted=(1,))
    assert (shadow/"program").read_text()=="foreign program"
    def build(name,example):
        path=work/name
        call(name,compiler,"build",root/"examples"/example,"--sysroot",root,"--backend","llvm","-O2","-o",path)
        return path
    trainer=build("train","learning/train.aeth")
    models=[]
    result["score"]=[]
    for kind in ("1","3"):
        ck=work/("checkpoint-"+kind)
        model=work/("public-"+kind)
        call("fit",trainer,"fit","1",kind,"11","4",ck)
        call("export",trainer,"export",ck,"1",model)
        score=json.loads(call("score",trainer,"score",model,"0","0","99","1"))
        assert score["n"]==128 and score["kind"]==int(kind) and math.isfinite(score["loss"])
        assert score["circuits"]==(128 if kind=="3" else 0)
        result["score"].append(score)
        models.append(model)
    bad=work/"invalid"
    bad.write_bytes(models[0].read_bytes()[:-1])
    invalid=call("truncated",trainer,"score",bad,"0","0","99","1",accepted=(44,))
    assert json.loads(invalid)=={"error":44}
    bb=build("bb84","education/bb84.aeth")
    edu=json.loads(call("education",bb,"4096","12","0","0","2500","731"))
    assert edu["mode"]=="education.bb84.v1" and len(edu["rounds"])==12
    result["education"]=edu["total"]
    server=work/"inference"
    call("build server","sh",root/"scripts/build_inference.sh",server)
    query=work/"query"
    call("build client","sh",root/"scripts/build_inference.sh","--client",query)
    process=Local(server,models)
    try:
        first=process.exchange({"op":"infer","x":ROW})
        second=process.exchange({"op":"simulate","x":ROW})
        assert first["status"]==second["status"]=="ok" and first["p"]!=second["p"]
        ack,reply=map(json.loads,call("native client",query,str(process.info["port"]),
                                      json.dumps({"op":"simulate","x":ROW})).splitlines())
        assert ack["id"]==reply["id"] and reply["p"]==second["p"] and reply["z"]==second["z"]
        future=process.submit(delay_ms=800)
        assert process.cancel(future[2])=="cancelling"
        process.finish(future,"cancelled")
        result["closed"]=process.stop()
    finally:
        process.kill()
    if args.openssl:
        # Use only installed sources, scripts, and tools. Ignore inherited
        # Python module paths. Neither keys nor temporary identities survive.
        demo=work/"protected"
        # A relative compiler must win over a stale PATH, even when Path()
        # has dropped the leading './'. Also exercise stdlib isolation.
        shadow=work/"stale SDK"
        shadow.mkdir()
        driver=shadow/"aethc-native"
        driver.write_text("#!/bin/sh\nexit 78\n")
        driver.chmod(0o700)
        (shadow/"result.aeth").write_text("obsolete result module\n")
        isolated=dict(env,PATH=str(shadow)+os.pathsep+env["PATH"],AETHER_PATH=str(shadow))
        call("installed protected service",sys.executable,"-E","-s","-B",root/"tests/engineering04/locker.py",
             "--compiler","./aethc-native","--jxz",jxz,"--openssl",args.openssl.resolve(strict=True),
             "--libcrypto",args.libcrypto.resolve(strict=True),"--work-dir",demo,cwd=root,local=isolated)
        checks=json.loads((demo/"locker.json").read_bytes())
        assert all(r["build"]["compiler"]==result["compiler"] for r in checks["async"])
        assert {v["asset"] for v in checks["loads"]}=={"file","mlp","hybrid","circuit","checkpoint"}
        assert checks["snapshot"]=={"pair":[1,1],"subsequent_read":2,"wal_restart":[2,2]}
        assert not any(p.is_dir() for p in demo.iterdir())
        result["protected"]=dict(provider=checks["runtime"],loads=len(checks["loads"]),
                                 rejected=len(checks["rejections"]),sha256=checksum(demo/"locker.json"))
        llvm=root/"llvm/bin"
        if (llvm/"wasm-ld").is_file() and (llvm/"clang").is_file() and shutil.which("node",path=env["PATH"]):
            isolated.update(AETHER_WEB_CC=str(llvm/"clang"),AETHER_WEB_LD=str(llvm/"wasm-ld"))
            call("installed public Web parity",sys.executable,"-E","-s","-B",root/"tests/engineering04/hybrid_web.py",
                 "--compiler","./aethc-native","--async-report",demo/"locker.json","--work-dir",work/"web",
                 cwd=root,local=isolated)
            web=json.loads((work/"web/hybrid.json").read_bytes())
            assert web["compiler_sha256"]==result["compiler"] and len(web["checks"]["protectedDeltas"])==2
            result["web"]=web["checks"]
    result["status"]="passed"
    (out/"smoke.json").write_text(json.dumps(result,indent=2)+"\n")
    print(f"SDK {version} passed {len(result['steps'])} steps, cold/warm/edited workspace, "
          f"{result['claims']} claims, two models, BB84 and cancelled loopback job")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--package",type=Path)
    p.add_argument("--compiler",type=Path)
    p.add_argument("--openssl",type=Path,help="also exercise the installed encrypted model server")
    p.add_argument("--libcrypto",type=Path)
    p.add_argument("--jxz",type=Path)
    p.add_argument("--sysroot",type=Path,default=ROOT)
    p.add_argument("--work-dir",required=True,type=Path)
    args=p.parse_args()
    if not __debug__:
        p.error("Run without Python -O. Checks require assertions.")
    if bool(args.openssl)!=bool(args.libcrypto) or (args.openssl and not args.package):
        p.error("use --openssl and --libcrypto together with --package")
    if not args.package and not (args.compiler and args.jxz):
        p.error("pass --package or --compiler and --jxz")
    exercise(args)
