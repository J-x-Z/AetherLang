#!/usr/bin/env python3
"""Run isolated project pins, version changes, JXZ stamps and atomic bitcode publication."""
import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
from measure import ROOT, checksum
from incremental import parse
sys.path.insert(0, str(ROOT / "scripts"))
from sdk_build import tool_argv


def check(a):
    root = Path(tempfile.mkdtemp(prefix="LLVM kit Ω ", dir=a.work_dir.resolve()))
    kit = root/"kit"
    kit.mkdir()
    for tool in ("aether04", "aether-cc", "llvm-select.sh"):
        path = ROOT/"scripts"/tool
        shutil.copy2(path if path.exists() else ROOT/tool, kit/tool)
    # Surface and Composite clients also accept CC as a wrapper plus flags.
    cc = str(kit/"aether-cc")
    assert tool_argv(cc) == [cc]
    assert tool_argv(f'"{cc}" -O2') == [cc, "-O2"]
    assert tool_argv("ccache clang -g") == ["ccache", "clang", "-g"]
    shutil.copy2(a.compiler, kit/"aethc-native")
    if a.jxz:
        shutil.copy2(a.jxz, kit/"jxz-native")
    (kit/"stdlib").symlink_to(ROOT/"stdlib", target_is_directory=True)
    (root/"src").mkdir()
    (root/"Jxz.toml").write_text("[package]\nname='engine'\nversion='1.0.0'\n")
    code = root/"src/main.aeth"
    code.write_text('use math_case::calc;\nextern "C"{ fn puts(msg:*u8)->i32; }\n'
                    'fn main()->i32{if calc(52)!=42{return 8;}puts("42");return 0;}\n')
    (code.parent/"math_case.aeth").write_text("pub fn calc(v:i32)->i32{v-10}\n")
    env = {k:v for k,v in os.environ.items() if k not in ("AETHER_PATH","CC","AETHER_LLVM_CPU",
           "AETHER_LLVM_VERSION","AETHER_LLVM_PREFIX","AETHER_IR_CC","AETHC","AETHER_BACKEND")
           and not k.startswith("LLVM_SYS_")}
    versions = {}
    for prefix in a.llvm:
        v = subprocess.check_output([prefix/"bin/clang","-dumpversion"],text=True).strip()
        major = v.split(".")[0]
        assert major not in versions and major in ("21","22","23")
        env[f"LLVM_SYS_{major}1_PREFIX"] = str(prefix.resolve())
        versions[major] = v
    app = kit/"aether04"
    pin = root/".aether-llvm"
    gen = kit/"aethc-native"
    failures = []
    def run(*args,ok=True,extra=None):
        proc = subprocess.run(args,cwd=root,env={**env, **(extra or {})},capture_output=True,timeout=180)
        if bool(proc.returncode)==ok:
            raise RuntimeError((args,proc.returncode,proc.stdout[-300:],proc.stderr[-800:]))
        if not ok:
            failures.append(proc.stderr.decode(errors="replace").strip()[:300])
        return proc.stdout
    for bad in (b"", b"23\0", b"23\r", b"21\n22", b"23\n\n", b" 23", b"-23", b"21.1", b"23.1.08",
                b"23.1.9x", b"0"*50,b"24",b"23;touch bad",b"$(touch bad)"):
        pin.write_bytes(bad)
        run(app,"--llvm-version",ok=False)
    assert not (root/"bad").exists()
    run(app,"--llvm-prefix",root/"missing","--llvm-version",ok=False)
    pin.unlink()
    run(app,"--cpu","-not-a-cpu","--llvm-version",ok=False)
    records=[]
    def incremental(case,expect_hits,flags=()):
        if not a.jxz:
            return None
        cmd=[app,*flags,"jxz-native","build","--incremental","--explain","--jobs=2"]
        record=parse(run(*cmd,extra={"AETHER_BACKEND":"llvm"}))
        assert record["total"] > 0 and record["hits"] == (record["total"] if expect_hits else 0), (case,record)
        assert run(root/"target/engine")==b"42\n"
        return record

    for major, version in sorted(versions.items()):
        pin.write_bytes((version+"\r\n").encode())
        assert run(app,"--llvm-version").decode().strip()==version
        assert run(gen,"--llvm-version").decode().strip()==version
        assert run(app,"--llvm",major,"--llvm-version",extra={"AETHER_LLVM_PREFIX":"/absent"}).decode().strip()==version
        assert run(app,"--llvm",version,"--llvm-version",extra={"AETHER_LLVM_VERSION":"42"}).decode().strip()==version
        driver=kit/"aether-cc"
        prefix=Path(env[f"LLVM_SYS_{major}1_PREFIX"])
        out=root/("v"+major+".bc")
        reject=root/"fail"
        reject.write_text("#!/bin/sh\nexit 0\n")
        reject.chmod(0o755)
        data=dict(version=version,levels=[])
        if a.bundled_runtime:
            if platform.system() != "Darwin":
                raise ValueError("--bundled-runtime requires a macOS driver package")
            # Use the actual Systems tool resolver, pinned to the relocated
            # kit. A host installation on PATH must never fill in a missing tool.
            from systems_lto import Commands, Incompatible, llvm_dir
            probe = Commands(root/"lto-tools.jsonl", root)
            tools = prefix/"bin"
            assert llvm_dir(probe,driver,version,tools,need_clang=True,profile=True) == tools
            incomplete = root/("incomplete "+major)
            incomplete.mkdir()
            for name in ("llvm-ar", "llvm-dis"):
                (incomplete/name).symlink_to(tools/name)
            try:
                llvm_dir(probe,driver,version,incomplete)
            except Incompatible as error:
                assert "llvm-bcanalyzer" in str(error) and str(incomplete) in str(error)
            else:
                raise AssertionError("incomplete pinned Systems toolchain accepted")
            # A validly signed compiler-rt can still contain a placeholder
            # LC_ID_DYLIB that only fails when dyld starts an instrumented app.
            src=root/"sanity.c"
            src.write_text("int main(int argc,char **v){volatile int x=argc;return x+1==2?0:1;}\n")
            data["sanitizers"]=[]
            for mode,name in (("address,undefined","asan"),("undefined","ubsan")):
                image=root/f"probe-{major}-{name}"
                run(driver,src,"-O1","-fno-sanitize-recover=all","-fsanitize="+mode,"-o",image)
                link="@rpath/libclang_rt."+name+"_osx_dynamic.dylib"
                deps=run("otool","-L",image).decode()
                assert link in deps and "@@HOMEBREW_" not in deps, deps
                run(image)
                data["sanitizers"].append(link)
        for level in ("0","3"):
            opts=[gen,"build",code,"-O"+level,"--emit-bc","-o",out]
            run(*opts)
            expected=checksum(out)
            run(*opts)
            assert checksum(out)==expected
            run(prefix/"bin/opt","-passes=verify","-verify-each","-disable-output",out)
            if a.bundled_runtime:
                assert b"<MODULE_BLOCK " in run(prefix/"bin/llvm-bcanalyzer","-dump",out)
            ll=run(prefix/"bin/llvm-dis",out,"-o","-")
            assert b'target triple = "' in ll and b'target datalayout = "' in ll
            run(driver,out,"-o",root/"answer")
            assert run(root/"answer")==b"42\n"
            for bad in (["--cc",reject],["--backend","c"],["--emit-obj"]):
                run(*opts,*bad,ok=False)
                assert checksum(out)==expected and not list(root.glob("*.tmp.*"))
            data["levels"].append(dict(level=int(level),sha256=expected))
        run(*opts,"--target","x86_64-unknown-linux-gnu")
        ll=run(prefix/"bin/llvm-dis",out,"-o","-")
        assert b'target triple = "x86_64-unknown-linux-gnu"' in ll
        run(*opts,"--target","x86_64-unknown-linux-gnu",extra={"AETHER_LLVM_CPU":"native"},ok=False)
        data["first"]=incremental("version",False)
        data["warm"]=incremental("warm",True)
        data["cpu"]=incremental("cpu",False,["--cpu","native"])
        data["cpu_warm"]=incremental("cpu warm",True,["--cpu","native"])
        data["default_again"]=incremental("reset",False)
        records.append(data)
        print(version,"passed",flush=True)
    pin.write_text("21.1.999999")
    run(app,"--llvm-version",ok=False)
    assert run(app,"--llvm",major,"--llvm-version").decode().strip()==version
    result=dict(compiler=checksum(gen),host=platform.system(),rows=records,rejections=len(failures))
    (a.work_dir/"toolchains.json").write_text(json.dumps(result,indent=2)+"\n")


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--compiler",type=Path,required=True)
    cli.add_argument("--jxz",type=Path)
    cli.add_argument("--bundled-runtime",action="store_true",help="check macOS compiler-rt after relocation")
    cli.add_argument("--llvm",type=Path,action="append",required=True)
    cli.add_argument("--work-dir",type=Path,required=True)
    args=cli.parse_args()
    args.work_dir.mkdir(parents=True,exist_ok=False)
    check(args)
