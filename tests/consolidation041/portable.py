"""Run public SDK fixtures under archived diskless Linux and cross-check PE output.

The kernels, busybox and glibc are the engineering04 Linux test assets.
For the extra providers, supply local .deb files matching providers.tsv.
For Windows crypto links supply an unpacked MSYS2 UCRT64 package root.
No network, private identity, persistent guest disk or host key service.
"""
import argparse
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent/"engineering04"))
from linux_guest import ARCH, boot
from cross_hosted import Test, WIN, inspect_pe, language_flags
from measure import checksum
import pqkat

SOURCES = {"ordered":"consolidation041/ordered.aeth",
           "secret":"consolidation041/secret_scope.aeth",
           "provider":"consolidation041/provider.aeth",
           "ed":"fileveil/openssl_kat.aeth",
           "pq":"consolidation041/pqkat.aeth"}


def dependencies(arch, source, work):
    files = {}
    for line in (HERE/"providers.tsv").read_text().splitlines():
        machine, package_sha, url, member, name, pin = line.split("\t")
        if machine != arch:
            continue
        package = source/Path(url).name
        assert checksum(package)==package_sha, package.name
        data = subprocess.check_output(["bsdtar","-xOf",package,"data.tar.xz"])
        with tarfile.open(fileobj=io.BytesIO(data),mode="r:xz") as archive:
            blob = archive.extractfile(member).read()
        assert sha256(blob).hexdigest()==pin
        out = work/name
        out.write_bytes(blob)
        files["lib/"+name] = out
    assert len(files)==3
    return files


def windows_exports(kit, readobj):
    # Check imports against the supplied DLL without putting it on PATH or
    # loading any Windows code into the build host.
    dll, = (kit/"bin").glob("libcrypto-*-x64.dll")
    listing = subprocess.check_output([readobj,"--coff-exports",dll],text=True)
    assert "Format: COFF-x86-64" in listing
    exports = {s.strip()[6:] for s in listing.splitlines() if s.strip().startswith("Name: ")}
    assert "OPENSSL_cleanse" in exports
    return dll, exports


def check_imports(img, name, dll, exports):
    required = {"secret":"OPENSSL_cleanse", "provider":"EVP_KDF_fetch",
                "ed":"EVP_DigestVerify", "pq":"EVP_PKEY_encapsulate"}
    pe = inspect_pe(img)
    crypto = [entry for entry in pe["imports"] if entry["dll"].lower().startswith("libcrypto")]
    if name=="ordered":
        assert not crypto
        return []
    entry, = crypto
    symbols = set(entry["symbols"])
    assert entry["dll"].lower() == dll.name.lower()
    assert required[name] in symbols and symbols <= exports
    return sorted(symbols)


def compile_case(t,kit,target,backend,level,name,libs):
    stem = f"{name}-{backend}-{level}"
    flags = [t.compiler,"build",kit/"tests"/SOURCES[name],"--sysroot",kit,
             "--backend",backend,"--target",target,"-O"+str(level)]
    if name=="pq":
        flags += ["-I",kit/"examples/security"]
    trip = target.replace("-unknown","").replace("-pc","")
    # The diskless Debian 13 image and its provider dependencies use glibc
    # 2.41. Keep the link at the same optimization level as the object so
    # debug builds get the sanitizer runtime selected by zig cc.
    if target != WIN:
        trip += ".2.41"
    zig = [t.zig,"cc","-target",trip,"-O"+str(level)]
    obj = stem+".o"
    if backend=="c":
        t.run(*flags,"--emit-c","-o",stem+".c")
        t.run(*zig,*language_flags("c"),"-c",stem+".c","-o",obj)
    else:
        t.run(*flags,"--cc",t.cc,"--emit-obj","-o",obj)
    img = t.work/(stem+(".exe" if target==WIN else ""))
    extra = []
    if name=="secret":
        extra.extend(["-DSECRET_TEST_DIRECT",kit/"tests/consolidation041/secret_watch.c"])
    if name!="ordered":
        if target==WIN and not libs:
            return None
        extra.extend(libs.values())
        if target==WIN:
            # The Windows stdlib uses CNG, including helpers that have not
            # yet been eliminated from unoptimized LLVM objects.
            extra.append("-lbcrypt")
    t.run(*zig,"-s",obj,*extra,"-lm","-o",img)
    return img


def ram_test(arch,assets,work,files,programs):
    # Build an init script exclusively from fixed test names. Print only
    # public KAT statuses, library versions and ordinary program outputs.
    script = """#!/bin/busybox sh
set -eu
[ "$$" = 1 ] && [ -f /aether-test-ramdisk ] || exit 64
trap 'echo AETHER-EXIT "$?"; /bin/busybox reboot -f' EXIT
/bin/busybox --install -s /bin
export PATH=/bin LC_ALL=C HOME=/tmp TMPDIR=/tmp
mount -t devtmpfs devtmpfs /dev
mount -t proc proc /proc
uname -mrs
cd /tmp
"""
    for name in programs:
        script += f"echo START-{name}\n/bin/{name} < /fixture\necho OK-{name}\n"
    script += "echo AETHER-LINUX-PASS\n"
    raw = boot(arch,assets,work,files,script.encode(),180)
    console = raw["console"]
    for prog in programs:
        start = console.index("START-"+prog)
        end = console.index("OK-"+prog)
        assert start < end
        if prog.startswith("ordered-"):
            assert "pairs 5439" in console[start:end]
        if prog.startswith("ed-"):
            assert any('"external_Ed25519_RFC8032":true' in row for row in console[start:end])
    return raw


def run(a, arch):
    win = arch=="win64"
    work = a.work_dir/arch
    kit = a.kit
    target = WIN if win else ARCH[arch][0]
    t = Test(SimpleNamespace(work_dir=work,compiler=kit/"aethc-native",cc=a.cc,
                             seed=None,zig=a.zig,qemu=False))
    libs = {} if win else dependencies(arch,a.provider_dir,work)
    if win and a.windows_provider:
        dll, exports = windows_exports(a.windows_provider, a.readobj)
        libs["libcrypto.dll.a"] = a.windows_provider/"lib/libcrypto.dll.a"
    else:
        dll, exports = None, set()
    files = dict(libs)
    report = dict(target=target,host_executed=False,sdk_manifest=checksum(kit/"manifest.json"),
                  compiler=checksum(t.compiler),providers={k:checksum(v) for k,v in libs.items()},
                  objects={},linked={},tests={},level=list(a.levels))
    if win:
        report["crypto_imports"] = {}
        if dll:
            report["providers"][dll.name] = checksum(dll)
    if not win:
        vectors = work/"vectors"
        vectors.mkdir()
        report["samples"] = pqkat.prepare(vectors,None)
        files.update({"tmp/"+p.name:p for p in vectors.iterdir()})
        files["fixture"] = b"Q"*1285
    programs = []
    for backend in ("c","llvm"):
        for level in a.levels:
            for name,path in SOURCES.items():
                img = compile_case(t,kit,target,backend,level,name,libs)
                stem = f"{name}-{backend}-{level}"
                report["tests"][path] = checksum(kit/"tests"/path)
                report["objects"][stem] = checksum(work/(stem+".o"))
                if img is not None:
                    if win:
                        report["crypto_imports"][stem] = check_imports(img,name,dll,exports)
                    report["linked"][stem] = checksum(img)
                    programs.append(stem)
                    files["bin/"+stem] = img
    if not win:
        report["tcg"] = ram_test(arch,a.linux_dir,work,files,programs)
        report["tcg"]["passed"] = programs
    (work/"portable.json").write_text(json.dumps(report,indent=2)+"\n")
    print(target,len(report["objects"]),"objects",len(programs),"links",
          len(report.get("tcg",{}).get("passed",[])),"Linux TCG passes",flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("kit","work-dir","linux-dir","provider-dir"):
        p.add_argument("--"+name,required=name in ("kit","work-dir"),type=Path)
    p.add_argument("--arches",nargs="+",choices=("win64","arm64","amd64"),default=["arm64","amd64","win64"])
    p.add_argument("--levels",nargs="+",type=int,choices=range(4),default=[0,3])
    p.add_argument("--cc",default=os.environ.get("AETHER_DEBUG_CC","clang"))
    p.add_argument("--zig",default="zig")
    p.add_argument("--windows-provider",type=lambda s:Path(s).resolve(strict=True))
    p.add_argument("--readobj",default="llvm-readobj")
    a=p.parse_args()
    if not __debug__ or len(set(a.arches))!=len(a.arches) or len(set(a.levels))!=len(a.levels):
        p.error("use normal Python and distinct architectures and levels")
    if set(a.arches)-{"win64"} and (not a.linux_dir or not a.provider_dir):
        p.error("Linux guests require --linux-dir and --provider-dir")
    a.kit=a.kit.resolve(strict=True)
    a.work_dir=a.work_dir.resolve()
    a.work_dir.mkdir(exist_ok=False,parents=True)
    for arch in a.arches:
        run(a,arch)
