"""JXZ workspace identity, platform gates, opt-in features and LSP parity."""
import argparse
import json
import os
import platform
import shutil
import sys
import tempfile
from pathlib import Path

from measure import ROOT,sample,checksum
sys.path.insert(0,str(ROOT/"tests"))
from editor04 import decode,frame,opened,query,request


def run(a):
    out=a.work_dir.resolve()
    out.mkdir(exist_ok=True,parents=True)
    work=Path(tempfile.mkdtemp(prefix="Ω=workspace@",dir=out))
    drivers=[a.compiler.resolve()]+([a.seed.resolve()] if a.seed else [])
    report=[]
    def cmd(*args,expect=0,stdin=None):
        invocation=[a.jxz.resolve(),"workspace",*args]
        data,m=sample(invocation,cwd=work,env=env,stdin=stdin,accepted=(expect,))
        report.append(dict(args=args,compiler=checksum(compiler),**m))
        return data
    def file(name,s):
        p=work/name
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_text(s)
        return p
    root=file("Jxz.toml","[workspace]\nmembers=['app', 'pkg=4', 'pkg 2']\n")
    libs=[]
    for v in (4,2):
        base="pkg=4" if v==4 else "pkg 2"
        file(base+"/Jxz.toml",f"[package]\nname='mathx'\nversion='{v}.0.0'\n"
              "[build]\nmodule_paths=['private libs','lower-priority']\n")
        file(base+"/private libs/digit_impl.aeth",f"pub fn value()->i32{{{v}}}")
        file(base+"/lower-priority/digit_impl.aeth","pub fn value()->i32{99}")
        libs.append(file(base+"/src/lib.aeth",f"use digit_impl;pub fn digit()->i32{{digit_impl::value()}}\npub fn v{v}()->i32{{{v}}}\n"))
    platform_name={"Darwin":"macos","Linux":"linux","Windows":"windows"}[platform.system()]
    inactive="linux" if platform_name!="linux" else "windows"
    manifest=f"""[package]
name="calc"
[dependencies]
first={{path="../pkg=4",package="mathx"}}
second={{feature="bonus",package="mathx",path="../pkg 2",target="{platform_name}"}}
ignored={{path="absent",target="{inactive}"}}
"""
    project=file("app/Jxz.toml",manifest)
    main=file("app/src/main.aeth","use first;use second;\nfn main()->i32{first::digit()*10+second::digit()-42}\n")
    flag="--features=bonus"
    for compiler in drivers:
        env={**os.environ,"AETHC":str(compiler),"AETHER_PATH":str(ROOT/"stdlib"),
             "AETHER_BACKEND":"llvm","AETHER_VERIFY":str(ROOT/"tools/verify/aether-verify")}
        project.write_text(manifest)
        cmd("app","check","--frozen",expect=1)
        cmd("app","check","--frozen",flag)
        for opts in ("--features=typo","--features=","--features=bonus,"):
            cmd("app","fetch",opts,expect=1)
        cmd("app","fetch","--frozen",flag)
        cmd("app","run","--frozen",flag)
        record=work/"app/target/.jxz-dependencies"
        first=record.read_bytes()
        assert b"\tfirst\tmathx\t4.0.0\t" in first and b"\tsecond\tmathx\t2.0.0\t" in first
        assert b"ignored" not in first
        project.write_text("\n".join(manifest.splitlines()[:3]+list(reversed(manifest.splitlines()[3:])))+"\n")
        cmd("app","build",flag,"--frozen")
        assert first==record.read_bytes()
        if compiler==drivers[0]:
            messages=[request(1,"initialize",dict(rootUri=work.as_uri(),capabilities={})),opened(main),
                      query(2,"definition",main,"first::digit",skip=7),query(3,"definition",main,"second::digit",skip=8),
                      query(4,"completion",main,"first::digit",skip=7),query(5,"completion",main,"second::digit",skip=8),
                      request(999,"shutdown"),dict(jsonrpc="2.0",method="exit")]
            raw=cmd("app","lsp",flag,"--frozen",stdin=b"".join(map(frame,messages)))
            replies={m["id"]:m for m in decode(raw) if "id" in m}
            for i,v in enumerate((4,2)):
                assert replies[2+i]["result"]["uri"]==libs[i].as_uri(),replies
                assert sorted(item["label"] for item in replies[4+i]["result"])==["digit",f"v{v}"]
            assert first==record.read_bytes()
        file("facade/src/lib.aeth","use extra;pub fn value()->i32{extra::digit()}")
        file("facade/Jxz.toml","[package]\nname='facade'\n[dependencies]\nextra={feature='digit',path='../pkg 2',package='mathx'}")
        project.write_text("[package]\nname='calc'\n[dependencies]\nfacade={path='../facade',features='digit'}")
        original=main.read_text()
        main.write_text("use facade;fn main()->i32{facade::value()-2}")
        cmd("--all","check","--frozen")
        cmd("app","run","--frozen")
        project.write_text(project.read_text().replace("features='digit'","features='bad'"))
        cmd("app","fetch","--frozen",expect=1)
        project.write_text("[package]\nname='calc'\n[dependencies]\nmissing={path='absent',target='windows'}")
        cmd("app","fetch","--frozen","--target","x86_64-linux-gnu")
        cmd("app","fetch","--frozen","--target","x86_64-windows-gnu",expect=1)
        project.write_text(project.read_text().replace("windows","aarch64-linux-gnu"))
        cmd("app","fetch","--frozen","--target","x86_64-linux-gnu")
        cmd("app","fetch","--frozen","--target","aarch64-linux-gnu",expect=1)
        main.write_text(original)
        project.write_text(manifest)
    cmd("not-member","check",expect=1)
    cmd("--all","run",expect=2)
    for names in (["app","app"],["../app"],["app","absent"],[]):
        root.write_text("[workspace]\nmembers="+json.dumps(names))
        cmd("app","fetch",expect=1)
    if os.name=="posix":
        outer=work.parent/(work.name+"-outside")
        outer.mkdir()
        (outer/"Jxz.toml").write_text("[package]\nname='outside'\n")
        (work/"escape").symlink_to(outer,target_is_directory=True)
        root.write_text("[workspace]\nmembers=['app','escape']")
        cmd("app","fetch",expect=1)
    compiler=drivers[0]
    env["AETHC"]=str(compiler)
    work=shutil.copytree(ROOT/"examples/verified",work/"verified",ignore=shutil.ignore_patterns("target"))
    cmd("--all","check","--frozen")
    assert b"32 slots, cursor 3" in cmd("app","run","--frozen")
    proof=json.loads(cmd("app","verify","--strict","--json"))
    assert len(proof["results"])==7
    (out/"workspace.json").write_text(json.dumps(report,indent=2)+"\n")
    print(len(report),"workspace commands. Both go-to definitions, completions and 7 proof reports checked.")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    for key in ("compiler","seed","jxz","work-dir"):
        parser.add_argument("--"+key,type=Path,required=key!="seed")
    run(parser.parse_args())
