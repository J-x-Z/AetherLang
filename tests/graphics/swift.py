#!/usr/bin/env python3
"""Compile and run the standalone Swift frame graph host with a local static Metal subset."""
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
GFX = ROOT / "runtime/graphics"
HOST = ROOT / "examples/graphics/host.swift"
KERNEL = ROOT / "runtime/device/gfx_image.aeth"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify(data):
    if data["rejected"] != ["short shared buffer", "input and output alias"]:
        raise ValueError("missing input guard")
    cases = set()
    # Independent BGRA8 to premultiplied RGBA8 reference in little-endian byte order.
    checksum = 0
    for i in range(67 * 35):
        b, g, r, a = ((i * 0x8CC3117F + 0xA120F043) & 0xFFFFFFFF).to_bytes(4, "little")
        rgba = bytes([(c * a + 127) // 255 for c in (r, g, b)] + [a])
        checksum = (checksum * 31 + int.from_bytes(rgba, "little")) % (1 << 64)
    for row in data["runs"]:
        external, fused = row["external"], row["fused"]
        cases.add((external, fused))
        groups = 1 if fused else 2
        expected = dict(submissions=1, completions=1, groups=groups, dispatches=groups, pixels=67 * 35,
                        checksum=checksum, scratch_bytes=0 if fused else 67 * 35 * 4, copy_bytes=0,
                        imports=2 if external else 0, allocations=0 if external else 2)
        for key, value in expected.items():
            if row[key] != value:
                raise ValueError(f"{key} mismatch in {row}")
    if len(cases) != 4 or len(data["runs"]) != 4:
        raise ValueError("missing external/fusion combination")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", default=os.environ.get("AETHC", "aethc-native"))
    parser.add_argument("--devicec", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("requires macOS, Swift and Metal")
    out = args.work_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        parser.error("use a new or empty work directory")
    include, lib, kernels, tmp = (out / name for name in ("include", "lib", "kernels", "tmp"))
    for folder in (include, lib, kernels, tmp):
        folder.mkdir()
    env = dict(os.environ, TMPDIR=str(tmp), SWIFT_MODULE_CACHE_PATH=str(tmp / "swift"),
               CLANG_MODULE_CACHE_PATH=str(tmp / "clang"))
    compiler = Path(shutil.which(args.compiler) or args.compiler).resolve()
    devicec = args.devicec.resolve()

    def run(*argv):
        p = subprocess.run(argv, text=True, cwd=out, env=env, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=180)
        with (out / "run.jsonl").open("a", encoding="utf-8") as log:
            print(json.dumps(dict(argv=list(map(str, argv)), status=p.returncode,
                                  stdout=p.stdout, stderr=p.stderr)), file=log)
        if p.returncode:
            raise SystemExit(f"{argv[0]} returned {p.returncode}\n{p.stderr}\n{p.stdout}")
        return p.stdout.strip()

    for header in [GFX / "module.modulemap", *sorted(GFX.glob("*.h"))]:
        shutil.copyfile(header, include / header.name)
    entry = out / "swift_host.aeth"
    entry.write_text("#![no_main]\nuse gfx_image::*;\nuse gfx_pool::*;\n", encoding="utf-8")
    graph = out / "graph.o"
    run(compiler, "build", entry, "--sysroot", ROOT, "--backend", "llvm", "-O2", "--emit-obj", "-o", graph)
    shader = kernels / "gfx_image.metal"
    manifest = json.loads(run(devicec, "metal", KERNEL, shader))
    cc = ["clang", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-I", include]
    run(*cc, "-DAG_WITH_METAL", "-c", GFX / "render.c", "-o", out / "render.o")
    run(*cc, "-fobjc-arc", "-fblocks", "-c", GFX / "metal.m", "-o", out / "metal.o")
    archive = lib / "libaether_graphics.a"
    run("libtool", "-static", "-o", archive, graph, out / "render.o", out / "metal.o")
    shutil.copyfile(HOST, out / HOST.name)
    run("swiftc", "-O", "-warnings-as-errors", "-module-cache-path", tmp / "swift",
        "-I", "include", "-L", "lib", "-laether_graphics", HOST.name, "-framework", "Foundation",
        "-framework", "Metal", "-framework", "IOSurface", "-o", "host")
    data = json.loads(run(out / "host", "kernels/gfx_image.metal"))
    verify(data)
    sources = [HOST, KERNEL, GFX / "metal.m", GFX / "render.c", Path(__file__).resolve(),
               *(ROOT / "stdlib" / f"gfx_{mod}.aeth" for mod in ("graph", "image", "pool"))]
    data.update(host=platform.platform(), swift=run("swiftc", "--version"), compiler=run(compiler, "--version"),
                compiler_sha256=sha(compiler), devicec_sha256=sha(devicec), metal_sha256=sha(shader),
                kernel=manifest, archive_sha256=sha(archive), sources={str(p.relative_to(ROOT)): sha(p)
                                                                     for p in sources},
                headers={p.name: sha(p) for p in include.iterdir()})
    report = out / "swift.json"
    report.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(dict(report=str(report), runs=len(data["runs"]), rejected=data["rejected"],
                          checksum=data["runs"][0]["checksum"], device=data["device"])))


if __name__ == "__main__":
    main()
