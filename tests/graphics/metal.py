#!/usr/bin/env python3
"""Run small, real Metal dispatches on macOS. All outputs stay under --work-dir."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]


def run(*args):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, text=True, timeout=120).stdout.strip()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", default=os.environ.get("AETHC", "aethc-native"))
    parser.add_argument("--devicec", type=Path, help="reuse an existing devicec with special_u32")
    parser.add_argument("--work-dir", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("a macOS Metal device is required")
    out = args.work_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    gfx = ROOT / "runtime/graphics"
    tests = ROOT / "tests/graphics"
    examples = ROOT / "examples/graphics"
    devicec = args.devicec or out / "devicec"
    if not args.devicec:
        run(args.compiler, "build", ROOT / "src_aether/core/devicec.aeth", "--sysroot", ROOT,
            "--backend", os.environ.get("AETHER_BACKEND", "llvm"), "-O2", "-o", devicec)
    kernels = {}
    for name, src, shared in (("example", examples / "metal.aeth", 0),
                              ("shared", tests / "metal_shared.aeth", 1)):
        target = out / (name + ".metal")
        manifest = json.loads(run(devicec.resolve(), "metal", src, target))
        if manifest["buffers"] != 4 or manifest["shared"] != shared or manifest["lanes"] != 64:
            raise ValueError("unexpected devicec metadata")
        kernels[name] = {"input_sha256": sha(src), "msl_sha256": sha(target), "manifest": manifest}

    clang = ["clang", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-fobjc-arc", "-fblocks",
             "-mmacosx-version-min=11.0", "-I", gfx]
    objects = []
    for name in ("metal", "metal_surface"):
        obj = out / (name + ".o")
        run(*clang, "-c", gfx / (name + ".m"), "-o", obj)
        objects.append(obj)
    lib = out / "libaether_metal.a"
    run("libtool", "-static", "-o", lib, *objects)
    binary = out / "metal-test"
    run(*clang, tests / "metal.m", lib, "-framework", "Foundation", "-framework", "Metal",
        "-framework", "IOSurface", "-o", binary)
    report = json.loads(run(binary, out / "example.metal", out / "shared.metal"))
    report.update(arch=platform.machine(), macos=platform.mac_ver()[0], devicec_sha256=sha(devicec),
                  kernels=kernels, library_sha256=sha(lib), header_sha256=sha(gfx / "gfx_metal.h"))
    rustc = shutil.which("rustc")
    if rustc:
        rust = out / "metal-rust"
        run(rustc, "--edition=2021", "-D", "warnings", examples / "metal.rs", "-o", rust,
            "-L", f"native={out}", "-l", "static=aether_metal", "-l", "framework=Foundation",
            "-l", "framework=Metal", "-l", "framework=IOSurface", "-l", "objc")
        summary = dict(part.split("=") for part in run(rust, out / "example.metal").split())
        report["rust"] = {k: int(v) for k, v in summary.items()}
        if any(report["rust"][key] != value for key, value in
               (("checked", 73), ("dispatches", 1), ("payload_copy_bytes", 0))):
            raise ValueError("unexpected Rust result")
    else:
        report["rust"] = {"skipped": "rustc unavailable"}
    (out / "metal.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
