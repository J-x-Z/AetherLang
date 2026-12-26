#!/usr/bin/env python3
"""Build and exercise the native compute adapter on a real Vulkan queue."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
GFX = ROOT / "runtime/graphics"
TESTS = ROOT / "tests/graphics"


def run(*args):
    return subprocess.run(args, check=True, text=True, stdout=subprocess.PIPE, timeout=120,
                          env={**os.environ, "MVK_CONFIG_LOG_LEVEL": "1"}).stdout.strip()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def options(description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--compiler", default=os.environ.get("AETHC", "aethc-native"))
    parser.add_argument("--devicec", type=Path, help="reuse devicec supporting the 2D workgroup layout")
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--glslc", default="glslc")
    return parser


def tools(args):
    out = args.work_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    dc = (args.devicec or out / "devicec").resolve()
    if not args.devicec:
        run(args.compiler, "build", ROOT / "src_aether/core/devicec.aeth", "--sysroot", ROOT,
            "--backend", os.environ.get("AETHER_BACKEND", "llvm"), "-O2", "-o", dc)
    cc, library = compiler(GFX)
    return out, dc, cc, library


def compiler(include):
    cc = [os.getenv("CC", "clang"), "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-I", include]
    if sys.platform == "darwin":
        prefix = Path(os.environ.get("HOMEBREW_PREFIX", "/opt/homebrew" if platform.machine() == "arm64"
                                      else "/usr/local"))
        cc.extend(["-I", prefix / "include"])
        library = prefix / "lib/libMoltenVK.dylib"
    else:
        library = "-lvulkan-1" if os.name == "nt" else "-lvulkan"
    return cc, library


def build_shader(dc, glslc, src, target):
    source = target.with_suffix(".comp")
    manifest = json.loads(run(dc, "vulkan", src, source))
    if (manifest["buffers"] != 4 or manifest["lanes"] != 64 or
            "gl_WorkGroupID.y" not in source.read_text(encoding="utf-8")):
        raise ValueError("expected a four-binding, 64-lane devicec kernel with 2D workgroup flattening")
    run(glslc, "-O", "-fshader-stage=compute", source, "-o", target)
    return {"input_sha256": sha(src), "spv_sha256": sha(target), "manifest": manifest}


def main():
    args = options(__doc__).parse_args()
    out, dc, cc, library = tools(args)
    gfx, rows = out / "gfx_image.spv", out / "rows.spv"
    kernels = {"gfx": build_shader(dc, args.glslc, ROOT / "runtime/device/gfx_image.aeth", gfx),
               "rows": build_shader(dc, args.glslc, TESTS / "vulkan_rows.aeth", rows)}
    binary = out / "vulkan-test"
    run(*cc, GFX / "vulkan.c", TESTS / "vulkan.c", library, "-o", binary)
    name, line = run(binary, gfx, rows).splitlines()
    result = {k: int(v) for k, v in (x.split("=") for x in line.split())}
    result.update(status="passed", name=name, devicec_sha256=sha(dc), kernels=kernels,
                  runtime_sha256=sha(GFX / "vulkan.c"), arch=platform.machine(), platform=platform.system(),
                  provider=Path(library).name)
    (out / "vulkan.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
