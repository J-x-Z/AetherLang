#!/usr/bin/env python3
"""Shared native and cross build mechanics for the Systems and Surface SDKs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import struct
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
TARGETS = {cpu+"-"+abi:cpu+"-"+zig for cpu in ("aarch64","x86_64")
           for abi,zig in (("unknown-linux-gnu","linux-gnu"),("pc-windows-gnu","windows-gnu"))}


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def find(name):
    return Path(shutil.which(name) or name).resolve(strict=True)


def tool_argv(value):
    """Accept an executable path as-is, or an explicitly tokenized tool command."""
    if shutil.which(value):
        return [value]
    argv = shlex.split(value)
    if not argv:
        raise ValueError("empty tool command")
    return argv


def verify_object(path, system, arch):
    # Also check the machine of runtime C objects, not just Aether emissions.
    data = path.read_bytes()[:64]
    arm = arch == "aarch64"
    if system == "Darwin":
        ok = data[:4] == b"\xcf\xfa\xed\xfe" and int.from_bytes(data[4:8],"little") == (0x100000c if arm else 0x1000007)
    elif system == "Linux":
        ok = data[:6] == b"\x7fELF\x02\x01" and struct.unpack_from("<HH",data,16) == (1,183 if arm else 62)
    else:
        ok = int.from_bytes(data[:2],"little") == (0xaa64 if arm else 0x8664)
    if not ok:
        raise ValueError(f"{path.name}: object does not match {arch} {system}")


def copy_tree(src,dst):
    for f in sorted(src.rglob("*")):
        if f.is_symlink():
            raise ValueError(f"unexpected symlink {f}")
        if f.is_file() and not any(p.startswith(".") or p in ("target","__pycache__")
                                   for p in f.relative_to(src).parts):
            target = dst/f.relative_to(src)
            target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(f,target)


class ArchiveBuild:
    def __init__(self, a, stage, tmp):
        self.opts = a
        self.stage = stage
        self.tmp = tmp
        self.cross = a.target != "native"
        if self.cross:
            self.arch = a.target.split("-")[0]
            self.system = "Windows" if "windows" in a.target else "Linux"
            self.cc = [a.zig, "cc", "-target", TARGETS[a.target]]
        else:
            self.system = platform.system()
            self.arch = {"arm64":"aarch64", "AMD64":"x86_64"}.get(platform.machine(),platform.machine())
            self.cc = [a.cc]
        if self.system not in ("Darwin","Linux","Windows") or self.arch not in ("aarch64","x86_64"):
            raise ValueError("unsupported SDK target")
        self.env = dict(os.environ, TMPDIR=str(tmp), ZERO_AR_DATE="1")
        for k in ("AETHER_PATH","AETHER_BACKEND"):
            self.env.pop(k,None)
        if self.system=="Darwin":
            self.env.setdefault("MACOSX_DEPLOYMENT_TARGET","12.0")
        else:
            self.env.pop("MACOSX_DEPLOYMENT_TARGET",None)
        self.target = ["--target",a.target] if self.cross else []
        self.compiler = [a.compiler,"build"]
        self.common = ["--sysroot",ROOT,"--backend",a.backend,"-O2"]
        self.inc, self.lib, self.examples = (stage/x for x in ("include","lib","examples"))
        self.inc.mkdir(parents=True)
        self.lib.mkdir()
        self.artifacts = {}

    def run(self, *cmd):
        return subprocess.check_output(cmd,env=self.env,cwd=ROOT,text=True).strip()

    def obj(self, src, *flags):
        src = Path(src)
        output = self.tmp/(src.stem+".o")
        if output.exists():
            raise ValueError(f"duplicate object name {output.name}")
        if src.suffix==".c":
            self.run(*self.cc,"-std=c11","-O3","-fPIC",*flags,"-c",src,"-o",output)
        elif self.cross and self.opts.backend=="c":
            generated=self.tmp/(src.stem+".c")
            self.run(*self.compiler,src,*self.common,*self.target,"--emit-c","-o",generated)
            fp_opts=(ROOT/"stdlib/native_cc.flags").read_text().splitlines()
            self.run(*self.cc,"-std=c11","-O2","-fPIC",*fp_opts,"-c",generated,"-o",output)
        else:
            self.run(*self.compiler,src,*self.common,*self.target,"--cc",self.opts.cc,"--emit-obj","-o",output)
        verify_object(output,self.system,self.arch)
        return output

    def pack(self, name, objects):
        dest = self.lib/("libaether_"+name+".a")
        if self.cross:
            self.run(self.opts.zig,"ar","rcsD",dest,*objects)
        elif self.system=="Darwin":
            self.run("libtool","-static","-o",dest,*objects)
        else:
            self.run("ar","rcsD",dest,*objects)
        self.artifacts[name]=[p.name for p in objects]

    def manifest(self, tools, **metadata):
        a = self.opts
        files={p.relative_to(self.stage).as_posix():digest(p) for p in sorted(self.stage.rglob("*")) if p.is_file()}
        kit=dict(abi=1,system=self.system,arch=self.arch,target=a.target,backend=a.backend,
                 deployment_target=self.env.get("MACOSX_DEPLOYMENT_TARGET"),
                 compiler=self.run(a.compiler,"--version"),compiler_sha256=digest(a.compiler),
                 cc=self.run(*self.cc,"--version").splitlines()[0],tools=tools,archives=self.artifacts,
                 files=files,**metadata)
        (self.stage/"sdk.json").write_text(json.dumps(kit,sort_keys=True,indent=2)+"\n")
        return dict(archives=len(self.artifacts),target=a.target,tools=sorted(tools),files=len(files))


def sdk_main(description, name, build, extra=None):
    p=argparse.ArgumentParser(description=description)
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--compiler",default=os.environ.get("AETHC","aethc-native"))
    p.add_argument("--cc",default=os.environ.get("CC","clang"))
    p.add_argument("--backend",choices=["c","llvm"],default="llvm")
    p.add_argument("--target",choices=["native",*TARGETS],default="native")
    p.add_argument("--zig",default="zig")
    if extra:
        extra(p)
    a=p.parse_args()
    a.compiler=find(a.compiler)
    a.cc=find(a.cc)
    if a.target!="native":
        a.zig=find(a.zig)
    dst=a.out.absolute()
    if os.path.lexists(dst):
        p.error("choose a new SDK output directory")
    dst.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="."+name+"-",dir=dst.parent) as root:
        stage=Path(root)/"sdk"
        result=build(a,stage,Path(root))
        stage.rename(dst)
    print(json.dumps(dict(directory=str(dst),sha256=digest(dst/"sdk.json"),**result)))
