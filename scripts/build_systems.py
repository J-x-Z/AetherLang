#!/usr/bin/env python3
"""Stage a relocatable Systems SDK. All tools run on the build host, all archives target one ABI."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import struct
import subprocess
import tempfile

from verify_systems import verify_sdk

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "runtime/systems"
UNITS = {
    "ir": ("sys_ir",), "region": ("sys_region",), "pool": ("gfx_pool","gfx_pacing"),
    "queue": ("sys_queue","queue_wait.c"), "protocol": ("sys_protocol",),
    "protocol_io": ("protocol_io.c",), "device": ("sys_device",),
    "commands": ("gfx_commands",), "endpoint": ("sys_window","sys_gpu_endpoint"),
    "dx": ("sys_dx",), "blocks": ("sys_blocks",), "profile": ("sys_profile",),
    "vector": ("sys_vector","vector_native.c"),
}
TOOLS = dict(vdevice="systems",protocol="protocol",dx="dx",profile="profile",blocks="blocks")
TARGETS = {cpu+"-"+abi:cpu+"-"+zig for cpu in ("aarch64","x86_64")
           for abi,zig in (("unknown-linux-gnu","linux-gnu"),("pc-windows-gnu","windows-gnu"))}
MODELS = ("console","timer","input","sensor","shared_mem","gpu")


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def find(name):
    return Path(shutil.which(name) or name).resolve(strict=True)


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


def copy_manuals(stage):
    docs=stage/"docs"
    docs.mkdir()
    inputs=sorted((ROOT/"docs").glob("SYS_*.md"))
    # Repository guides also cite the source and developer regressions. Keep
    # those references as plain text when the standalone kit lacks that file.
    mapping=(("../examples/systems/","../examples/"),("../runtime/systems/rust/","../rust/"),
             ("../runtime/systems/swift/","../"),("../runtime/systems/AetherSystems.cmake","../cmake/AetherSystems.cmake"),
             ("../runtime/systems/","../include/"),("../runtime/graphics/","../include/"))
    def replace(match):
        label,link=match.groups()
        if link.startswith(("https://","http://","#")):
            return match.group()
        for prefix,relative in mapping:
            if link.startswith(prefix):
                link=relative+link[len(prefix):]
                break
        path=link.split("#")[0]
        if (docs/path).is_file() or (ROOT/"docs"/path) in inputs:
            return f"[{label}]({link})"
        return label
    for doc in inputs:
        text=re.sub(r"\[([^\]\n]+)\]\(([^)\n]+)\)",replace,doc.read_text())
        (docs/doc.name).write_text(text.replace("examples/systems/","examples/"))


def build(a,stage,tmp):
    cross = a.target != "native"
    if cross:
        arch = a.target.split("-")[0]
        system = "Windows" if "windows" in a.target else "Linux"
        cc = [a.zig,"cc","-target",TARGETS[a.target]]
    else:
        system = platform.system()
        arch = {"arm64":"aarch64","AMD64":"x86_64"}.get(platform.machine(),platform.machine())
        cc = [a.cc]
    if system not in ("Darwin","Linux","Windows") or arch not in ("aarch64","x86_64"):
        raise ValueError("unsupported SDK target")
    env = dict(os.environ,TMPDIR=str(tmp),ZERO_AR_DATE="1")
    for k in ("AETHER_PATH","AETHER_BACKEND"):
        env.pop(k,None)
    if system=="Darwin":
        env.setdefault("MACOSX_DEPLOYMENT_TARGET","12.0")
    else:
        env.pop("MACOSX_DEPLOYMENT_TARGET",None)

    def run(*cmd):
        return subprocess.check_output(cmd,env=env,cwd=ROOT,text=True).strip()

    target = ["--target",a.target] if cross else []
    compiler = [a.compiler,"build"]
    common = ["--sysroot",ROOT,"--backend",a.backend,"-O2"]
    inc,lib,examples = [stage/x for x in ("include","lib","examples")]
    inc.mkdir(parents=True)
    lib.mkdir()
    copy_tree(ROOT/"examples/systems",examples)
    artifacts = {}
    def obj(src):
        src = Path(src)
        output = tmp/(src.stem+".o")
        if output.exists():
            raise ValueError(f"duplicate object name {output.name}")
        if src.suffix==".c":
            run(*cc,"-std=c11","-O3","-fPIC","-I",NATIVE,"-c",src,"-o",output)
        elif cross and a.backend=="c":
            generated=tmp/(src.stem+".c")
            run(*compiler,src,*common,*target,"--emit-c","-o",generated)
            fp_opts=(ROOT/"stdlib/native_cc.flags").read_text().splitlines()
            run(*cc,"-std=c11","-O2","-fPIC",*fp_opts,"-c",generated,"-o",output)
        else:
            run(*compiler,src,*common,*target,"--cc",a.cc,"--emit-obj","-o",output)
        verify_object(output,system,arch)
        return output

    def pack(name,objects):
        dest = lib/("libaether_"+name+".a")
        if cross:
            run(a.zig,"ar","rcsD",dest,*objects)
        elif system=="Darwin":
            run("libtool","-static","-o",dest,*objects)
        else:
            run("ar","rcsD",dest,*objects)
        artifacts[name]=[p.name for p in objects]

    host=tmp/"host" if cross else stage/"bin"
    host.mkdir()
    tools={}
    for name,folder in TOOLS.items():
        if cross and name not in ("vdevice","protocol"):
            continue
        source=ROOT/"tools"/folder/"main.aeth"
        tool=host/("aether-"+name)
        opts=["-I",ROOT/"src_aether/core"] if name=="dx" else []
        run(*compiler,source,*common,*opts,"-o",tool)
        version=run(tool,"--version")
        if not version.startswith("aether-"+name+" "):
            raise ValueError(version)
        if not cross:
            tools[tool.name]=version
    for h in [*sorted(NATIVE.glob("asys_*.h")), ROOT/"runtime/graphics/gfx_pool.h",
              ROOT/"runtime/graphics/gfx_commands.h"]:
        shutil.copyfile(h,inc/h.name)
    for name,units in UNITS.items():
        pack(name,[obj(NATIVE/u if u.endswith(".c") else ROOT/"stdlib"/(u+".aeth")) for u in units])
    built=[]
    layouts={}
    for name in MODELS:
        inp=examples/"devices"/(name+".json")
        package=inc/"devices"/name
        package.parent.mkdir(exist_ok=True)
        info=json.loads(run(host/"aether-vdevice","generate",inp,"--out",package))
        if info["abi"]!=1 or info["name"]!=name:
            raise ValueError(f"invalid device identity for {name}")
        # Generators intentionally use private output directories. The staged
        # copy contains only distributable examples and must allow traversal.
        package.chmod(0o755)
        layouts[name]=info["layout"]
        unit=tmp/("avd_"+name+".aeth")
        shutil.copyfile(package/"device.aeth",unit)
        built.append(obj(unit))
    pack("devices",built)
    schema=examples/"protocol/guest.ap"
    protocol=json.loads(run(host/"aether-protocol","generate",schema,"--out",schema.parent/"generated"))
    (schema.parent/"generated").chmod(0o755)
    shutil.copyfile(ROOT/"LICENSE",stage/"LICENSE")
    shutil.copyfile(ROOT/"docs/SYSTEMS.md",stage/"README.md")
    shutil.copyfile(ROOT/"scripts/verify_systems.py",stage/"verify.py")
    shutil.copyfile(NATIVE/"module.modulemap",inc/"module.modulemap")
    (stage/"cmake").mkdir()
    shutil.copyfile(NATIVE/"AetherSystems.cmake",stage/"cmake/AetherSystems.cmake")
    copy_tree(NATIVE/"rust",stage/"rust")
    copy_tree(NATIVE/"swift",stage)
    # Direct imports of generated code, queue LTO, protocol and vector clients.
    (stage/"stdlib").mkdir()
    for name in ("sys_device_model","sys_wire","sys_blocks_ops","sys_protocol","sys_vector","atomic","simd"):
        shutil.copyfile(ROOT/"stdlib"/(name+".aeth"),stage/"stdlib"/(name+".aeth"))
    if not cross:
        (stage/"scripts").mkdir()
        for name in ("systems_lto.py","systems_lto_ld.py"):
            shutil.copyfile(ROOT/"scripts"/name,stage/"scripts"/name)
    copy_manuals(stage)
    config=dict(abi=1,system=system,arch=arch,target=a.target,backend=a.backend,
                deployment_target=env.get("MACOSX_DEPLOYMENT_TARGET"),
                compiler=run(a.compiler,"--version"),compiler_sha256=digest(a.compiler),
                cc=run(*cc,"--version").splitlines()[0],tools=tools,archives=artifacts,
                protocol=protocol,layouts=layouts,features=dict(posix_sockets=system!="Windows",
                    windows_events=system=="Windows",graphics="optional-host",hardware_drivers=False))
    files={p.relative_to(stage).as_posix():digest(p) for p in sorted(stage.rglob("*")) if p.is_file()}
    (stage/"sdk.json").write_text(json.dumps(dict(config,files=files),sort_keys=True,indent=2)+"\n")
    verify_sdk(stage, native=not cross)
    return dict(archives=len(artifacts),target=a.target,tools=sorted(tools),files=len(files))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--compiler",default=os.environ.get("AETHC","aethc-native"))
    p.add_argument("--cc",default=os.environ.get("CC","clang"))
    p.add_argument("--backend",choices=["c","llvm"],default="llvm")
    p.add_argument("--target",choices=["native",*TARGETS],default="native")
    p.add_argument("--zig",default="zig")
    a=p.parse_args()
    a.compiler=find(a.compiler)
    a.cc=find(a.cc)
    if a.target!="native":
        a.zig=find(a.zig)
    dst=a.out.absolute()
    if os.path.lexists(dst):
        p.error("choose a new SDK output directory")
    dst.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".systems-",dir=dst.parent) as root:
        stage=Path(root)/"sdk"
        result=build(a,stage,Path(root))
        stage.rename(dst)
    print(json.dumps(dict(directory=str(dst),sha256=digest(dst/"sdk.json"),**result)))


if __name__=="__main__":
    main()
