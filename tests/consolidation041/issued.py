"""Run the pinned public FileVeil compiler pass on local Grover test builds only.

AetherLang emits unoptimized LLVM or C. The pass is an LLVM 21 plugin,
so normalize both with that exact compiler and then vary *its* pipeline.
Run from a private working directory. No import of a signing identity.
"""
import argparse
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import tempfile

from mark import GROVER, REFERENCE, sha
from cpu import checksum, dump, identity


def call(w, *args, env=None, accepted=(0,)):
    p = subprocess.run(args, cwd=w, env=env, stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=100)
    if p.returncode not in accepted:
        # Never forward provider logs or credential arguments to the report.
        detail = "" if env else p.stderr.decode(errors="replace")[:800]
        raise RuntimeError((Path(args[0]).name, p.returncode, detail))
    return p.stdout


def bridge(a, original):
    # LLVM 23's textual printer prefixes hexadecimal FP literals with f.
    # Adapt only the binary64 literals in this fixture. Use stdin both
    # times so the bitcode identity check includes no path differences.
    src=original.read_bytes()
    spelling,n=re.subn(rb"(?<= )f0x([A-F0-9]{16})(?=[,\s])",rb"0x\1",src)
    if not n:
        return original,dict(count=0)
    def assemble(buf):
        return subprocess.run([a.producer/"bin/llvm-as","-o","-"],input=buf,stdout=subprocess.PIPE,
                              check=True,timeout=60).stdout
    reference=assemble(src)
    assert reference and reference==assemble(spelling)
    path=original.with_name("consumer.ll")
    path.write_bytes(spelling)
    return path,dict(count=n,bitcode=sha(reference),assembler=checksum(a.producer/"bin/llvm-as"))


def apply(a, w, env, key, level, action, image, *extra):
    data = call(w, a.fileveil, "--json", "software", action, image, *extra,
                "--mode", "compiler", "--key", key, "--optimization", level,
                "--llvm-directory", a.llvm, "--plugin", a.plugin, env=env, accepted=(0, 4))
    report = json.loads(data)
    soft = report["advanced"]["software"]
    assert report["result"] in ("partially_verified", "verified_within_scope")
    assert soft["mode"]=="compiler" and soft["action"]==action and not soft["network_used"]
    if action!="mark":
        assert report["input_sha256"]==checksum(image)
    return soft["binary"], report["result"]


def program(a, out, env, key, driver, backend, info):
    build=out/f"{driver}-{backend}"
    build.mkdir()
    cc=a.kit/driver
    # FileVeil's plugin needs the correct object layout before it emits
    # platform sections. Derive the native layout from Clang in both arms.
    original=build/("program.c" if backend=="c" else "program.ll")
    source=build/"normalized.ll"
    call(build,cc,"build",GROVER,"--sysroot",a.sysroot,"--backend",backend,
         "-O0","--emit-c" if backend=="c" else "--emit-llvm","-o",original)
    inp,adapted=bridge(a,original) if backend=="llvm" else (original,dict(count=0))
    sdk=call(build,"xcrun","--show-sdk-path").decode().strip()
    clang=[a.llvm/"bin/clang","-isysroot",sdk,"-mmacosx-version-min=11.0"]
    call(build,*clang,"-Xclang","-disable-llvm-passes","-Xclang","-disable-O0-optnone",
         "-O0","-S","-emit-llvm",inp,"-o",source)
    ir=source.read_bytes()
    assert b'target triple = "arm64-apple-' in ir and b'target datalayout =' in ir
    origin=sha(ir)
    for level in a.levels:
        cwd=build/level
        cwd.mkdir()
        flags=["-"+level] if level!="LTO" else ["-O3","-flto",f"-Wl,-lto_library,{a.llvm}/lib/libLTO.dylib"]
        work="aether-test-"+driver+"-"+backend
        copy="public-fixture-"+level
        call(cwd,*clang,*flags,source,"-o","base")
        apply(a,cwd,env,key,level,"mark",source,"--work-id",work,"--copy-id",copy,
              "--author","Local test only","--version","fixture-1","--output",cwd/"issued")
        assert checksum(source)==origin
        for version in ("base","issued"):
            call(cwd,a.llvm/"bin/llvm-strip","-o",version+"-s",version)
        witness=None
        for version in ("base","issued","base-s","issued-s"):
            path=cwd/version
            before=checksum(path)
            issued=version.startswith("issued")
            binary,result=apply(a,cwd,env,key,level,"verify" if issued else "detect",path)
            assert before==checksum(path)
            if issued:
                assert binary["known_watermark"]=="detected"
                packet,=binary["packets"]
                assert packet["signature"]=="valid" and packet["decoded"] and packet["carrier_witness_matches"]
                assert packet["input_sha256"]==origin and packet["work_id_digest"]==sha(work.encode())
                assert packet["copy_id_digest"]==sha(copy.encode())
                if witness is None:
                    witness=packet["packet_sha256"]
                assert packet["packet_sha256"]==witness
            else:
                assert binary["known_watermark"]=="not_detected" and not binary["packets"]
            call(cwd,"codesign","--verify","--strict",path)
            dest=cwd/(version+".aqi")
            stdout=call(cwd,path,dest)
            assert re.fullmatch(rb"marked=5 probability=0\.94531250 instructions=[1-9][0-9]*\n",stdout)
            assert info.setdefault("qisa",checksum(dest))==checksum(dest)
            assert info.setdefault("output",sha(stdout))==sha(stdout)
            info["rows"].append(dict(compiler=driver,backend=backend,level=level,variant=version,
                                bytes=path.stat().st_size,sha256=before,source=origin,issued=issued,
                                original=checksum(original),conversion=adapted,
                                structure=binary["known_watermark"],verified_packet=witness if issued else None,
                                provider_status=result,strict_codesign=True))
        dump(out/"results.json",info)
        print(driver,backend,level,"2 positive + 2 negative, QISA exact",flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for opt in ("kit","fileveil","plugin","llvm","producer","work-dir"):
        p.add_argument("--"+opt,type=Path,required=True)
    p.add_argument("--sysroot",type=Path)
    p.add_argument("--compilers",nargs="+",choices=["aethc","aethc-native"],default=["aethc","aethc-native"])
    p.add_argument("--backends",nargs="+",choices=["llvm","c"],default=["llvm","c"])
    p.add_argument("--levels",nargs="+",choices=["O2","O3","LTO"],default=["O2","O3","LTO"])
    a=p.parse_args()
    if not __debug__ or platform.system()!="Darwin" or platform.machine()!="arm64":
        p.error("requires macOS arm64 and Python assertions")
    pins=REFERENCE.read_text()
    for name,token in (("fileveil",'"$FILEVEIL"'),("plugin","scratch/official-pass/FileVeilWatermark.dylib")):
        pin=re.search(r'check '+re.escape(token)+r' ([a-f0-9]{64})',pins)[1]
        path=getattr(a,name).resolve(strict=True)
        if checksum(path)!=pin:
            p.error(f"{name} does not match tests/fileveil/reference.sh")
        setattr(a,name,path)
    for var in ("AETHER_BACKEND","AETHER_PATH","AETHER_SYSROOT"):
        os.environ.pop(var,None)
    a.kit=a.kit.resolve(strict=True)
    a.llvm=a.llvm.absolute()
    a.producer=a.producer.resolve(strict=True)
    a.sysroot=(a.sysroot or a.kit).resolve(strict=True)
    os.umask(0o077)
    a.work_dir.mkdir(exist_ok=True,parents=True)
    out=Path(tempfile.mkdtemp(prefix="issued-",dir=a.work_dir.resolve()))
    print(out,flush=True)
    llvm=call(out,a.llvm/"bin/llvm-config","--version").decode().strip()
    if llvm!="21.1.8":
        p.error("the pinned FileVeil test plugin requires LLVM 21.1.8")
    info=dict(platform=platform.platform(),plugin=checksum(a.plugin),fileveil=checksum(a.fileveil),
              pass_llvm=llvm,fixture=checksum(GROVER),tools={d:identity(a.kit/d) for d in a.compilers},
              status="incomplete",rows=[])
    with tempfile.TemporaryDirectory(dir=out) as temp:
        home=Path(temp)
        env={k:str(home) for k in ("HOME","TMPDIR","XDG_CONFIG_HOME","XDG_CACHE_HOME","XDG_DATA_HOME")}
        env["PATH"]="/usr/bin:/bin:/usr/sbin"
        key=home/"fixture.key"
        call(home,a.fileveil,"heritage-keygen","--output",key,env=env)
        for driver in a.compilers:
            for backend in a.backends:
                program(a,out,env,key,driver,backend,info)
    info.update(status="passed",scope="Disposable local identity, public example, no distribution or external trust.")
    dump(out/"results.json",info)


if __name__=="__main__":
    main()
