#!/usr/bin/env python3
"""Build an isolated Surface SDK. Only the host protocol compiler uses Expat."""
import json
from pathlib import Path
import re
import shutil

from sdk_build import ArchiveBuild, ROOT, copy_tree, sdk_main
from verify_surface import verify_sdk

NATIVE=ROOT/"runtime/surface"
SYS=ROOT/"runtime/systems"
GFX=ROOT/"runtime/graphics"
PROTO=ROOT/"tools/protocol"


def stdlib(stage):
    # Follow the imports of the distributed modules. Keep an independent
    # sysroot for Aether clients without copying unrelated bundled runtimes.
    names=set(("sys_wire sys_wayland sys_protocol sys_surface_wire sys_input sys_transport surface "
               "surface_plan gfx_delta sys_ir sys_region gfx_pool gfx_pacing gfx_transfer").split())
    seen=set()
    target=stage/"stdlib"
    target.mkdir()
    while names-seen:
        name=min(names-seen)
        src=ROOT/"stdlib"/(name+".aeth")
        seen.add(name)
        names.update(re.findall(r"(?m)^use ([a-zA-Z0-9_]+)::",src.read_text()))
        shutil.copyfile(src,target/src.name)


def tools(b):
    dest=b.tmp/"tools" if b.cross else b.stage/"bin"
    dest.mkdir()
    reader=b.tmp/"reader.o"
    b.run(b.opts.cc,"-std=c11","-O2","-c",PROTO/"xml_reader.c","-o",reader)
    commands={"protocol":(PROTO/"driver.aeth",["--link-object",reader,"-l","expat"]),
              "input":(ROOT/"tools/input/main.aeth",[]),
              "transport":(ROOT/"tools/transport/main.aeth",["-I",PROTO])}
    versions={}
    for name,(source,options) in commands.items():
        tool=dest/("aether-"+name)
        b.run(*b.compiler,source,*b.common,*options,"-o",tool)
        version=b.run(tool,"--version")
        if not version.startswith(tool.name+" "):
            raise ValueError("invalid compiler identity: "+version)
        if not b.cross:
            versions[tool.name]=version
    return dest,versions


def generate(b,bin_dir):
    dest=b.stage/"protocols"
    dest.mkdir()
    xml=b.examples/"xml"
    sources=[xml/p for p in ("wayland.xml","xdg-shell.xml","viewporter.xml","fractional-scale-v1.xml")]
    tool=bin_dir/"aether-protocol"
    surface=b.examples/"commit.ap"
    manifest={"commit":json.loads(b.run(tool,"generate",surface,"--out",dest/"commit")),
              "wayland":json.loads(b.run(tool,"wayland","generate",*sources,"--out",dest/"wayland"))}
    b.run(bin_dir/"aether-input","emit",b.examples/"input.aip","--name","demo","--out",dest/"input.generated.h")
    b.run(bin_dir/"aether-transport","generate",surface,b.examples/"routes.atr","--out",dest/"routes")
    for name in ("commit","wayland","routes"):
        (dest/name).chmod(0o755)
    if (dest/"routes/protocol.h").read_bytes()!=(dest/"commit/protocol.h").read_bytes():
        raise ValueError("transport and protocol compiler disagree")
    b.pack("wayland_protocol",[b.obj(dest/"wayland/protocol.c","-I",b.inc)])
    return manifest


def archives(b):
    def unit(name):
        return b.obj(ROOT/"stdlib"/(name+".aeth"))
    def native(src,*flags):
        return b.obj(src,"-I",NATIVE,"-I",SYS,"-I",GFX,*flags)
    for lib,source in (("commit","sys_surface_wire"),("input","sys_input"),("surface","surface"),
                       ("surface_plan","surface_plan"),("protocol","sys_protocol"),
                       ("ir","sys_ir"),("region","sys_region"),("transfer","gfx_transfer")):
        b.pack(lib,[unit(source)])
    b.pack("pool",[unit("gfx_pool"),unit("gfx_pacing")])
    b.pack("protocol_io",[native(SYS/"protocol_io.c")])
    transport=["transport","transport_posix","transport_apr","transport_region","transport_pixels"]
    wl=[unit("sys_wayland")]
    if b.system!="Windows":
        wl.append(native(NATIVE/"wayland_io.c"))
    if b.system=="Darwin":
        transport.append("transport_mach")
        b.pack("delta_video",[native(NATIVE/"delta_video.c")])
    b.pack("transport",[unit("sys_transport"),*(native(NATIVE/(k+".c")) for k in transport)])
    b.pack("wayland",wl)
    flags=[]
    if b.opts.codec_prefix:
        if b.cross:
            raise ValueError("--codec-prefix is only for native SDKs")
        flags=["-I",b.opts.codec_prefix/"include","-DADELTA_WITH_LZ4","-DADELTA_WITH_ZSTD"]
    b.pack("delta",[unit("gfx_delta"),native(NATIVE/"delta_codec.c",*flags)])


def interfaces(b):
    headers="acommit adelta ainput asurface asurface_plan atransport atransport_apr atransport_pixels atransport_region awayland".split()
    if b.system=="Darwin":
        headers.append("adelta_video")
    if b.system!="Windows":
        headers.append("awayland_io")
    for name in [*headers,"asurface_plan_graphics"]:
        shutil.copyfile(NATIVE/(name+".h"),b.inc/(name+".h"))
    for name in ("asys_protocol","asys_region","asys_ir"):
        shutil.copyfile(SYS/(name+".h"),b.inc/(name+".h"))
    for name in ("gfx_pool","gfx_transfer"):
        shutil.copyfile(GFX/(name+".h"),b.inc/(name+".h"))
    # Keep the optional Metal bridge out of the portable module.
    (b.inc/"module.modulemap").write_text("module CAetherSurface {\n"+
                  "".join(f'    header "{h}.h"\n' for h in headers)+"    export *\n}\n")
    copy_tree(NATIVE/"rust",b.stage/"rust/wayland")
    (b.stage/"cmake").mkdir()
    shutil.copyfile(NATIVE/"AetherSurface.cmake",b.stage/"cmake/AetherSurface.cmake")


def build(a,stage,tmp):
    b=ArchiveBuild(a,stage,tmp)
    copy_tree(ROOT/"examples/surface",b.examples)
    copy_tree(ROOT/"examples/systems/protocol",b.examples/"protocol")
    stdlib(stage)
    interfaces(b)
    host,versions=tools(b)
    archives(b)
    generated=generate(b,host)
    for src,dst in ((ROOT/"LICENSE","LICENSE"),(ROOT/"scripts/verify_surface.py","verify.py"),
                    (ROOT/"docs/COCOA_WAY_SURFACE.md","README.md")):
        shutil.copyfile(src,stage/dst)
    (stage/"docs").mkdir()
    documents=("SURFACE","SYS_INPUT","SYS_PROTOCOL","TRANSPORT","GFX_DELTA","GFX_TRANSFER","WAYLAND_IO",
               "WAYPIPE_REFERENCE","SURFACE_PLAN","TRANSPORT_COMPILER","WAYLAND_RS","SURFACE_LANES")
    for name in documents:
        path=ROOT/"docs"/(name+".md")
        if not path.is_file():
            continue
        doc=path.read_text().replace("examples/surface/","examples/").replace("examples/systems/protocol/","examples/protocol/")
        doc=re.sub(r"\]\(\.\./runtime/(?:surface|systems|graphics)/","](../include/",doc)
        def local_link(m):
            title,url=m.groups()
            if (url.startswith(("https://","http://","#")) or (stage/"docs"/url).is_file() or
                    (url.endswith(".md") and url[:-3] in documents and (ROOT/"docs"/url).is_file())):
                return m.group()
            return title
        (stage/"docs"/path.name).write_text(re.sub(r"\[([^\]\n]+)\]\(([^)\n]+)\)",local_link,doc))
    capabilities=dict(posix=b.system!="Windows",iosurface=b.system=="Darwin",video=b.system=="Darwin",
                      codecs=["lz4","zstd"] if a.codec_prefix else [],metal_bridge="optional graphics ABI 1")
    report=b.manifest(versions,schema="aether.surface.sdk.v1",features=capabilities,protocols=generated)
    verify_sdk(stage,native=not b.cross)
    return report


if __name__=="__main__":
    sdk_main(__doc__,"surface",build,lambda p:p.add_argument("--codec-prefix",type=Path,
        help="explicit optional LZ4 and Zstd prefix, consumers must link both libraries"))
