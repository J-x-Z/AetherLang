#!/usr/bin/env python3
"""Stage a relocatable Systems SDK. All tools run on the build host, all archives target one ABI."""
import json
import re
import shutil

from verify_systems import verify_sdk
from sdk_build import ArchiveBuild, ROOT, copy_tree, sdk_main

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
MODELS = ("console","timer","input","sensor","shared_mem","gpu")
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
    b = ArchiveBuild(a,stage,tmp)
    inc,examples = b.inc,b.examples
    cross,system,run = b.cross,b.system,b.run
    copy_tree(ROOT/"examples/systems",examples)
    host=tmp/"host" if cross else stage/"bin"
    host.mkdir()
    tools={}
    for name,folder in TOOLS.items():
        if cross and name not in ("vdevice","protocol"):
            continue
        source=ROOT/"tools"/folder/"main.aeth"
        tool=host/("aether-"+name)
        opts=["-I",ROOT/"src_aether/core"] if name=="dx" else []
        run(*b.compiler,source,*b.common,*opts,"-o",tool)
        version=run(tool,"--version")
        if not version.startswith("aether-"+name+" "):
            raise ValueError(version)
        if not cross:
            tools[tool.name]=version
    for h in [*sorted(NATIVE.glob("asys_*.h")), ROOT/"runtime/graphics/gfx_pool.h",
              ROOT/"runtime/graphics/gfx_commands.h"]:
        shutil.copyfile(h,inc/h.name)
    for name,units in UNITS.items():
        b.pack(name,[b.obj(NATIVE/u,"-I",NATIVE) if u.endswith(".c") else b.obj(ROOT/"stdlib"/(u+".aeth")) for u in units])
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
        built.append(b.obj(unit))
    b.pack("devices",built)
    schema=examples/"protocol/guest.ap"
    protocol=json.loads(run(host/"aether-protocol","generate",schema,"--out",schema.parent/"generated"))
    (schema.parent/"generated").chmod(0o755)
    shutil.copyfile(ROOT/"LICENSE",stage/"LICENSE")
    shutil.copyfile(ROOT/"docs/SYSTEMS.md",stage/"README.md")
    shutil.copyfile(ROOT/"scripts/verify_systems.py",stage/"verify.py")
    shutil.copyfile(NATIVE/"sdk.modulemap",inc/"module.modulemap")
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
    report=b.manifest(tools,protocol=protocol,layouts=layouts,
                      features=dict(posix_sockets=system!="Windows",windows_events=system=="Windows",
                                    graphics="optional-host",hardware_drivers=False))
    verify_sdk(stage,native=not cross)
    return report


if __name__=="__main__":
    sdk_main(__doc__,"systems",build)
