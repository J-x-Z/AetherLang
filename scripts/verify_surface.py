#!/usr/bin/env python3
"""Check a standalone Surface SDK against an independently supplied digest."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_sdk(root, expected=None, native=False):
    root=Path(root).resolve(strict=True)
    metadata=root/"sdk.json"
    if metadata.is_symlink() or not metadata.is_file() or expected and digest(metadata)!=expected:
        raise ValueError("missing or unexpected sdk.json")
    kit=json.loads(metadata.read_bytes())
    arch,system,target=kit["arch"],kit["system"],kit["target"]
    if (kit["schema"]!="aether.surface.sdk.v1" or kit["abi"]!=1 or arch not in ("aarch64","x86_64")
            or system not in ("Darwin","Linux","Windows") or kit["backend"] not in ("llvm","c")):
        raise ValueError("unknown surface runtime, architecture or ABI")
    if target!="native" and (target,system) not in {
            (arch+"-pc-windows-gnu","Windows"),(arch+"-unknown-linux-gnu","Linux")}:
        raise ValueError("target does not match SDK platform")
    if native:
        machine={"arm64":"aarch64","AMD64":"x86_64"}.get(platform.machine(),platform.machine())
        if target!="native" or (system,arch)!=(platform.system(),machine):
            raise ValueError("native SDK required")
    tools={"aether-protocol","aether-input","aether-transport"} if target=="native" else set()
    libs={"surface","surface_plan","wayland","wayland_protocol","transport","delta","input",
          "commit","ir","region","pool","transfer","protocol","protocol_io"}
    if system=="Darwin":
        libs.add("delta_video")
    if set(kit["tools"])!=tools or set(kit["archives"])!=libs:
        raise ValueError("incomplete surface tools or archives")
    features=kit["features"]
    if (features["posix"]!=(system!="Windows") or features["iosurface"]!=(system=="Darwin")
            or features["video"]!=(system=="Darwin") or features["codecs"] not in ([],["lz4","zstd"])
            or (target!="native" and features["codecs"])):
        raise ValueError("features do not match target")
    if (("wayland_io.o" in kit["archives"]["wayland"])!=(system!="Windows") or
            ("transport_mach.o" in kit["archives"]["transport"])!=(system=="Darwin")):
        raise ValueError("invalid platform features")
    required={"LICENSE","verify.py","README.md","examples/commit.ap","examples/xml/wayland.xml",
              "include/module.modulemap","cmake/AetherSurface.cmake","rust/wayland/lib.rs",
              "protocols/wayland/protocol.c","protocols/wayland/fixtures.json",
              "protocols/routes/transport.h","protocols/routes/transport.json",
              "protocols/routes/protocol.h","protocols/input.generated.h"}
    for source in ("wayland","commit"):
        required.update(f"protocols/{source}/"+file for file in ("protocol.h","protocol.hpp",
                        "protocol.aeth","protocol.rs","protocol.ir.json","Protocol.swift","module.modulemap"))
    required.update("bin/"+name for name in tools)
    required.update("lib/libaether_"+name+".a" for name in libs)
    required.update("include/"+h+".h" for h in ("asurface","asurface_plan","adelta","acommit",
                    "ainput","awayland","atransport","atransport_apr","atransport_region",
                    "atransport_pixels","asys_protocol","asys_region","asys_ir","gfx_pool","gfx_transfer"))
    required.update("stdlib/"+u+".aeth" for u in ("sys_wire","sys_surface_wire","sys_protocol",
                    "sys_input","sys_wayland","sys_transport","surface","surface_plan","gfx_delta",
                    "sys_ir","sys_region","gfx_pool","gfx_pacing","gfx_transfer","text","bytes"))
    if system=="Darwin":
        required.add("include/adelta_video.h")
    if system!="Windows":
        required.add("include/awayland_io.h")
    files=kit["files"]
    if not required<=files.keys():
        raise ValueError("missing entries: "+", ".join(sorted(required-files.keys())))
    current=set()
    for path in root.rglob("*"):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError("unexpected SDK file type")
        if path.is_file() and path!=metadata:
            current.add(path.relative_to(root).as_posix())
    if current!=files.keys():
        raise ValueError("unexpected or missing SDK files")
    if {n for n in current if n.startswith("bin/")}!={"bin/"+name for name in tools}:
        raise ValueError("unexpected SDK tool")
    if files["protocols/routes/protocol.h"]!=files["protocols/commit/protocol.h"]:
        raise ValueError("APR1 route and protocol layouts differ")
    for name in sorted(current):
        path=root/name
        if digest(path)!=files[name] or name.startswith("bin/") and not os.access(path,os.X_OK):
            raise ValueError("invalid tool or digest for "+name)
    return kit


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sdk",type=Path,default=Path(__file__).resolve().parent)
    p.add_argument("--sha256")
    p.add_argument("--native",action="store_true")
    a=p.parse_args()
    try:
        result=verify_sdk(a.sdk,a.sha256,a.native)
    except (KeyError,ValueError,TypeError,OSError) as e:
        p.error(str(e))
    print(json.dumps(dict(sha256=digest(a.sdk/"sdk.json"),abi=result["abi"],target=result["target"],
                          files=len(result["files"]),archives=sorted(result["archives"]),tools=sorted(result["tools"]))))
