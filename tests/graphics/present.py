#!/usr/bin/env python3
"""Run offscreen Metal render passes against the Aether CPU reference on macOS."""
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
IMAGE = ROOT / "runtime/device/gfx_image.aeth"
TEST = Path(__file__).with_suffix(".m")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, help="Use a packaged Metal SDK instead of building from source")
    parser.add_argument("--compiler", default=os.environ.get("AETHC", "aethc-native"))
    parser.add_argument("--devicec", help="devicec with the metal-render target")
    parser.add_argument("--backend", choices=["llvm", "c"], default="llvm")
    parser.add_argument("--work-dir", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("requires a macOS Metal device")
    sdk = args.sdk.resolve() if args.sdk else None
    out = args.work_dir.resolve()
    if sdk and (out == sdk or sdk in out.parents):
        parser.error("use a work directory outside the SDK")
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        parser.error("use a new or empty work directory")
    tmp = out / "tmp"
    tmp.mkdir()
    env = dict(os.environ, TMPDIR=str(tmp), CLANG_MODULE_CACHE_PATH=str(tmp / "modules"))

    def run(*argv):
        p = subprocess.run(argv, cwd=out, text=True, env=env, capture_output=True, timeout=180)
        with (out / "run.jsonl").open("a", encoding="utf-8") as log:
            print(json.dumps(dict(argv=list(map(str, argv)), status=p.returncode, stdout=p.stdout,
                                  stderr=p.stderr)), file=log)
        if p.returncode:
            raise SystemExit(f"{argv[0]} returned {p.returncode}\n{p.stderr}\n{p.stdout}")
        return p.stdout.strip()

    inc = sdk / "include" if sdk else GFX
    example = (sdk or ROOT) / "examples/graphics/present.m"
    cc = [os.environ.get("CC", "clang"), "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
          "-fobjc-arc", "-fblocks", "-DAG_WITH_METAL", "-I", inc]
    report = dict(arch=platform.machine(), macos=platform.mac_ver()[0], sdk=bool(sdk))
    if sdk:
        shader = sdk / "kernels/gfx_present.metal"
        archive = sdk / "lib/libaether_graphics.a"
        if not all(p.is_file() for p in (shader, archive, inc / "gfx_present.h", example)):
            parser.error("missing Metal render pass files in the SDK")
    else:
        compiler = Path(shutil.which(args.compiler) or args.compiler).resolve()
        flags = ["--sysroot", ROOT, "--backend", args.backend, "-O2"]
        if args.devicec:
            dc = Path(shutil.which(args.devicec) or args.devicec).resolve()
        else:
            dc = out / "devicec"
            run(compiler, "build", ROOT / "src_aether/core/devicec.aeth", *flags, "-o", dc)
        shader = out / "gfx_present.metal"
        manifest = json.loads(run(dc, "metal-render", IMAGE, shader))
        point = out/"pixel.metal"
        meta = json.loads(run(dc, "metal-pixel", IMAGE.with_name("gfx_pixel.aeth"), point))
        assert meta["target"]==7 and meta["buffers"]==2
        with shader.open("ab") as f:
            f.write(point.read_bytes())
        if (manifest["abi"], manifest["target"], manifest["buffers"], manifest["shared"]) != (1, 6, 4, 0):
            raise ValueError(f"unexpected Metal render ABI {manifest}")
        core, host = out / "image_map.aeth", out / "host.aeth"
        run(dc, "core", IMAGE, core)
        host.write_text("#![no_main]\nuse gfx_cpu::*;\n", encoding="utf-8")
        for unit in (core, host):
            run(compiler, "build", unit, *flags, "--emit-obj", "-o", unit.with_suffix(".o"))
        run(*cc, "-c", GFX / "present.m", "-o", out / "present.o")
        archive = out / "libaether_present.a"
        run("libtool", "-static", "-o", archive, core.with_suffix(".o"), host.with_suffix(".o"),
            out / "present.o")
        report.update(backend=args.backend, compiler_sha256=sha(compiler), devicec_sha256=sha(dc),
                      manifest=manifest, kernel_sha256=sha(IMAGE), adapter_sha256=sha(GFX / "present.m"))

    for name, source in (("example", example), ("test", TEST), ("drawable", TEST.with_name("drawable.m"))):
        binary = out / name
        run(*cc, source, archive, "-framework", "Metal", "-framework", "Foundation",
            "-framework", "IOSurface", "-framework", "QuartzCore", "-o", binary)
        report[name] = json.loads(run(binary, shader))
        report[name + "_sha256"] = sha(source)
    assert report["drawable"]["pixels"] == 3*1920*1080
    report.update(shader_sha256=sha(shader), library_sha256=sha(archive), header_sha256=sha(inc / "gfx_present.h"))
    for name, expected in (
        ("example", dict(iosurface=True, drawn=620, preserved=231, checked=851, fault=0)),
        ("test", dict(formats=3, checked=6688, drawn=2796, preserved=3892, specialized=7,
                      generic_fallback=7, replica2=5, full=836, fault=77, alias_rejected=True,
                      point_maps=2, metadata_bytes=64, in_flight=0, guards=25,
                      rotated=836, retained_receipt=True)),
    ):
        for key, value in expected.items():
            if report[name][key] != value:
                raise ValueError(f"unexpected {name} {key} in {report[name]}")
    path = out / "present.json"
    path.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(dict(report=str(path), example=report["example"], test=report["test"],
                          drawable=report["drawable"])))


if __name__ == "__main__":
    main()
