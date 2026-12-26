#!/usr/bin/env python3
"""Verify a Systems SDK from a trusted source without invoking its programs."""
import argparse
import hashlib
import json
import os
import platform
from pathlib import Path

ARCHIVES = set("ir region pool queue protocol protocol_io device devices commands endpoint dx blocks profile vector".split())
MODELS = set("console timer input sensor shared_mem gpu".split())
TOOLS = {"aether-" + t for t in ("vdevice", "protocol", "blocks", "dx", "profile")}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_sdk(root, expected=None, native=False):
    root = Path(root).resolve(strict=True)
    metadata = root / "sdk.json"
    if metadata.is_symlink() or not metadata.is_file():
        raise ValueError("expected a regular sdk.json")
    if expected is not None and expected != sha(metadata):
        raise ValueError("unexpected sdk.json digest")
    kit = json.loads(metadata.read_bytes())
    system, arch = kit["system"], kit["arch"]
    if (kit["abi"] != 1 or system not in ("Windows", "Linux", "Darwin") or
            arch not in ("aarch64", "x86_64") or kit["backend"] not in ("llvm", "c")):
        raise ValueError("unsupported SDK ABI or architecture")
    target = kit["target"]
    if target != "native" and (system, target) not in {
            ("Windows", arch+"-pc-windows-gnu"), ("Linux", arch+"-unknown-linux-gnu")}:
        raise ValueError("inconsistent cross target")
    if native:
        machine = {"arm64":"aarch64", "AMD64":"x86_64"}.get(platform.machine(), platform.machine())
        if target != "native" or (system, arch) != (platform.system(), machine):
            raise ValueError("expected native SDK and host tools")
    tools = TOOLS if target == "native" else set()
    if (set(kit["tools"]) != tools or set(kit["archives"]) != ARCHIVES or set(kit["layouts"]) != MODELS):
        raise ValueError("incomplete SDK component inventory")
    files = kit["files"]
    required = {"LICENSE", "include/module.modulemap", "cmake/AetherSystems.cmake", "Package.swift",
                "rust/Cargo.toml", "rust/src/lib.rs", "examples/doorbell.c", "include/gfx_pool.h",
                "include/gfx_commands.h", "examples/protocol/generated/layout.json", "README.md", "verify.py"}
    required.update("bin/" + name for name in tools)
    required.update("stdlib/" + name + ".aeth" for name in (
        "sys_device_model","sys_wire","sys_blocks_ops","sys_protocol","sys_vector","atomic","simd"))
    if "gfx_pacing.o" not in kit["archives"]["pool"]:
        raise ValueError("pool must provide the frame pacing interface")
    required.update("lib/libaether_" + name + ".a" for name in ARCHIVES)
    required.update("include/devices/" + name + "/device.h" for name in MODELS)
    required.update("include/asys_" + name + ".h" for name in ARCHIVES - {"commands","pool","devices","protocol_io"})
    if not required <= files.keys():
        raise ValueError("incomplete SDK manifest: " + ", ".join(sorted(required - files.keys())))
    for name, checksum in files.items():
        path = root / name
        if (not name or path.relative_to(root).as_posix() != name or path.resolve() != path
                or not path.is_file() or sha(path) != checksum):
            raise ValueError("SDK manifest mismatch: " + name)
        if name.startswith("bin/") and not os.access(path, os.X_OK):
            raise ValueError("SDK tool is not executable: " + name)
    return kit


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sdk", type=Path, default=Path(__file__).resolve().parent)
    p.add_argument("--sha256", help="expected external digest of sdk.json")
    p.add_argument("--native", action="store_true", help="also require local architecture and host tools")
    a = p.parse_args()
    try:
        kit = verify_sdk(a.sdk, a.sha256, a.native)
    except (KeyError, ValueError, TypeError, OSError) as e:
        p.error(str(e))
    print(json.dumps(dict(sha256=sha(a.sdk/"sdk.json"), abi=kit["abi"], target=kit["target"],
                          files=len(kit["files"]), archives=len(kit["archives"]), tools=sorted(kit["tools"]))))


if __name__ == "__main__":
    main()
