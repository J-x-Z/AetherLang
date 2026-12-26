#!/usr/bin/env python3
"""Verify a Composite SDK against an optional independently supplied manifest digest."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform

HEADERS = ("ac_plan.h", "ac_host.h", "ac_run.h", "ac_bundle.h", "ac_device.h")
SCRIPTS = ("aether-opt", "aether-cc", "aether-ir", "llvm-select.sh")
VERIFIERS = ("llvm_translation.py", "ac_arm64.py", "machine.py", "kernel.py")
OBJECTS = ["comp_plan.o", "comp_device.o", "comp_bundle.o", "ac_host.o", "loader.o"]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_image(data, system, arch, role):
    if len(data) < 64:
        raise ValueError("truncated "+role)
    if system == "Darwin":
        kinds = {"object": (1,), "executable": (2,), "shared": (6,)}
        cpu = 0x100000c if arch == "aarch64" else 0x1000007
        valid = (data[:4] == b"\xcf\xfa\xed\xfe" and int.from_bytes(data[4:8],"little") == cpu
                 and int.from_bytes(data[12:16],"little") in kinds[role])
    else:
        kinds = {"object": (1,), "executable": (2,3), "shared": (3,)}
        valid = (data[:6] == b"\x7fELF\x02\x01" and int.from_bytes(data[16:18],"little") in kinds[role]
                 and int.from_bytes(data[18:20],"little") == (183 if arch=="aarch64" else 62))
    if not valid:
        raise ValueError(f"{role} is not a native 64-bit image for {system} {arch}")


def check_archive(data, system, arch):
    # BSD extended names and short GNU names cover the five fixed members.
    if not data.startswith(b"!<arch>\n"):
        raise ValueError("missing composite archive")
    pos = 8
    members = []
    while pos < len(data):
        head = data[pos:pos+60]
        if len(head) != 60 or head[-2:] != b"\x60\n":
            raise ValueError("invalid archive header")
        n = int(head[48:58])
        pos += 60
        if n <= 0 or n > len(data)-pos:
            raise ValueError("invalid archive extent")
        name = head[:16].strip().decode("ascii")
        payload = data[pos:pos+n]
        pos += n+(n & 1)
        if name.startswith("#1/"):
            count = int(name[3:])
            if count <= 0 or count > n:
                raise ValueError("invalid archive member name")
            name = payload[:count].rstrip(b"\0").decode("ascii")
            payload = payload[count:]
        if name in ("/", "/SYM64/", "__.SYMDEF", "__.SYMDEF SORTED"):
            continue
        members.append(name.rstrip("/"))
        check_image(payload, system, arch, "object")
    if pos != len(data) or members != OBJECTS:
        raise ValueError("unexpected composite archive members")


def verify_sdk(root, expected=None, native=False):
    root = Path(root).resolve(strict=True)
    metadata = root/"sdk.json"
    if metadata.is_symlink() or not metadata.is_file():
        raise ValueError("missing sdk.json")
    raw = metadata.read_bytes()
    if expected is not None and hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("unexpected sdk.json digest")
    kit = json.loads(raw)
    arch, system = kit["arch"], kit["system"]
    if (kit["schema"] != "aether.composite.sdk.v1" or kit["abi"] != 1 or kit["target"] != "native"
            or system not in ("Darwin","Linux") or arch not in ("aarch64","x86_64")
            or kit["backend"] not in ("llvm","c")):
        raise ValueError("unsupported Composite SDK platform or ABI")
    if native:
        machine = {"arm64":"aarch64", "AMD64":"x86_64"}.get(platform.machine(), platform.machine())
        if (system, arch) != (platform.system(), machine):
            raise ValueError("host and SDK platform differ")
    tools = {"aethc-native", "aether-codegen", *SCRIPTS}
    shared = "lib/libaether_composite."+("dylib" if system=="Darwin" else "so")
    archive = "lib/libaether_composite.a"
    if (kit["archives"] != {"composite": OBJECTS} or kit["shared"] != shared
            or set(kit["tools"]) != tools or kit["tools"]["aethc-native"] != kit["compiler"]
            or kit["tools"]["aether-codegen"] != "aether-codegen 1 (AC1)"
            or kit["tools"]["aether-opt"] != "aether-opt 1 (AC1)"
            or kit["features"] != {"cpu": True, "gpu": "external", "pic": True}):
        raise ValueError("invalid Composite SDK tools or libraries")
    required = {"LICENSE","README.md","verify.py","docs/COMPOSITE_PLAN.md","docs/COMPOSITE_HOST.md","include/module.modulemap",
                "cmake/AetherComposite.cmake","stdlib/native_cc.flags","examples/composite/pixels.aeth",
                "examples/composite/client.c",archive,shared}
    required.update("tools/verify/"+name for name in VERIFIERS)
    required.update("bin/"+name for name in tools)
    required.update("include/"+name for name in HEADERS)
    required.update("tools/composite/ac_"+name+".py" for name in
                    ("tune","abi","registry","reference","bench","verify","link","profile"))
    required.update("stdlib/"+name+".aeth" for name in
                    ("comp_bundle","comp_device","comp_ir","comp_egraph","comp_plan","comp_run",
                     "device","compute","alloc","atomic","result"))
    files = kit["files"]
    if not isinstance(files, dict) or not required <= files.keys():
        raise ValueError("missing Composite SDK files")
    if files["bin/aethc-native"] != kit["compiler_sha256"]:
        raise ValueError("compiler identity mismatch")
    current = set()
    for path in root.rglob("*"):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError("unexpected SDK file type")
        if path.is_file() and path != metadata:
            current.add(path.relative_to(root).as_posix())
    if current != files.keys():
        raise ValueError("unexpected or missing SDK files")
    if ({x for x in current if x.startswith("bin/")} != {"bin/"+name for name in tools}
            or {x for x in current if x.startswith("lib/")} != {archive,shared}):
        raise ValueError("unexpected SDK tool or library")
    for name in sorted(current):
        path = root/name
        if (not path.stat().st_size or digest(path) != files[name]
                or name.startswith("bin/") and not os.access(path, os.X_OK)):
            raise ValueError("invalid file or digest for "+name)
    for tool in ("aether-codegen","aethc-native"):
        check_image((root/"bin"/tool).read_bytes(), system, arch, "executable")
    check_image((root/shared).read_bytes(), system, arch, "shared")
    check_archive((root/archive).read_bytes(), system, arch)
    return kit


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--sha256")
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args()
    try:
        sdk = verify_sdk(args.sdk, args.sha256, args.native)
    except (KeyError, ValueError, TypeError, OSError) as e:
        parser.error(str(e))
    print(json.dumps(dict(sha256=digest(args.sdk/"sdk.json"), abi=sdk["abi"], target=sdk["target"],
                          files=len(sdk["files"]), archives=sorted(sdk["archives"]), tools=sorted(sdk["tools"]))))
