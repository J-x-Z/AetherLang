"""Check a trusted local graphics kit for omissions or mismatched files before loading it."""
import hashlib
import json
import os
from pathlib import Path
import platform


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_sdk(root, hardware="none"):
    root = Path(root).resolve(strict=True)
    metadata = root/"sdk.json"
    if metadata.is_symlink() or not metadata.is_file():
        raise ValueError("expected a regular sdk.json")
    kit = json.loads(metadata.read_bytes())
    if kit["abi"] != 1 or (kit["system"], kit["arch"]) != (platform.system(), platform.machine()):
        raise ValueError("graphics SDK ABI or platform mismatch")
    devices = set(kit["devices"])
    selected = {"cpu"} | {b for b in ("metal", "vulkan") if hardware in ("both", b)}
    if not selected <= devices or devices - {"metal", "vulkan", "cpu"}:
        raise ValueError("graphics SDK does not include the requested backend")
    mac = kit["system"] == "Darwin"
    required = {"bin/aether-graphics", "bin/devicec", "lib/libaether_graphics.a",
                "lib/libaether_graphics." + ("dylib" if mac else "so"), "include/aether_graphics.h",
                "include/module.modulemap", "kernels/gfx_image.aeth", "kernels/gfx_tile.aeth",
                "examples/graphics/host.cpp", "examples/graphics/pool_pacing.c", "LICENSE"}
    if "metal" in devices:
        required.add("kernels/gfx_pixel.aeth")
        required.update({"kernels/" + s + ".metal" for s in ("gfx_image", "gfx_tile", "gfx_present", "example")})
    if "vulkan" in devices:
        required.update({"kernels/gfx_image.spv", "kernels/gfx_tile.spv"})
        if mac:
            required.update({"lib/libMoltenVK.dylib", "lib/MoltenVK.LICENSE"})
    missing = required - kit["files"].keys()
    if missing:
        raise ValueError("incomplete graphics SDK manifest: " + ", ".join(sorted(missing)))
    for name, expected in kit["files"].items():
        path = root / name
        if (not name or path.relative_to(root).as_posix() != name or path.resolve() != path
                or not path.is_file() or digest(path) != expected):
            raise ValueError("graphics SDK manifest mismatch: " + name)
        if name.startswith("bin/") and not os.access(path, os.X_OK):
            raise ValueError("graphics SDK tool is not executable: " + name)
    if kit["devicec_sha256"] != kit["files"]["bin/devicec"]:
        raise ValueError("devicec differs from the shader compiler")
    return kit
