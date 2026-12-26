#!/usr/bin/env python3
"""Build the standalone native Graphics ABI, checked CPU map and selected shaders."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "runtime/graphics"
DEVICE = ROOT / "runtime/device"
APPLE = sys.platform == "darwin"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ship_molten(stage, library, image):
    # The SDK must continue to work when extracted from the compiler package.
    from macos_runtime import dependencies
    source = library.resolve(strict=True)
    if source.name != "libMoltenVK.dylib" or dependencies(source):
        raise ValueError("expected standalone MoltenVK with only Apple dependencies")
    refs = dependencies(image)
    if len(refs) != 1 or Path(refs[0]).name != source.name:
        raise ValueError(f"unexpected Vulkan imports: {refs}")
    private = stage / "lib" / source.name
    shutil.copyfile(source, private)
    private.chmod(0o755)
    shutil.copyfile(source.parents[1] / "LICENSE", stage / "lib/MoltenVK.LICENSE")
    for obj, edits in [(private, ["-id", "@rpath/" + source.name]),
                       (image, ["-change", refs[0], "@loader_path/" + source.name])]:
        subprocess.run(["install_name_tool", *edits, obj], check=True)
        subprocess.run(["codesign", "-f", "-s", "-", "--timestamp=none", obj], check=True)
        subprocess.run(["codesign", "--verify", "--strict", obj], check=True)
    if dependencies(image) != ["@loader_path/" + source.name]:
        raise ValueError("failed to relocate graphics runtime")


def build(a, stage, tmp):
    metal, vk = (a.hardware in (s, "both") for s in ("metal", "vulkan"))
    inc, lib, kernels, tools, samples = [stage / s for s in
                                        ("include", "lib", "kernels", "bin", "examples/graphics")]
    for folder in (inc, lib, kernels, tools, samples):
        folder.mkdir(parents=True)
    env = dict(os.environ, TMPDIR=str(tmp), ZERO_AR_DATE="1")
    times = {}

    def run(*args):
        start = time.monotonic_ns()
        output = subprocess.check_output(args, text=True, env=env, cwd=ROOT).strip()
        times[Path(args[-1]).name] = time.monotonic_ns() - start
        return output

    def emit(target, source, result):
        desc = json.loads(run(a.devicec, target, source, result))
        if desc["abi"] != 1 or not result.stat().st_size:
            raise ValueError(f"unsupported kernel {source}")
        return desc

    flags = ["--sysroot", ROOT, "--backend", a.backend, "-O" + a.opt]
    cc = [os.environ.get("CC", "clang"), "-std=c11", "-O2", "-fPIC", "-Wall", "-Wextra", "-Werror"]
    objects, ld = [], []
    # Keep device compilation available to a host without an Aether checkout.
    shutil.copy2(a.devicec, tools/"devicec")
    shaders = {}
    for name in ("gfx_image", "gfx_tile"):
        source = DEVICE / (name + ".aeth")
        shutil.copyfile(source, kernels / source.name)
        if metal:
            shaders[name + ".metal"] = emit("metal", source, kernels / (name + ".metal"))
        if vk:
            glsl = tmp / (name + ".comp")
            shaders[name + ".spv"] = emit("vulkan", source, glsl)
            run("glslc", "--target-env=vulkan1.0", "-fshader-stage=compute", "-O", glsl, "-o", kernels / (name + ".spv"))
    core = tmp / "image_map.aeth"
    shaders["cpu"] = emit("core", DEVICE / "gfx_image.aeth", core)
    for unit in [core, NATIVE / "library.aeth"]:
        obj = tmp / (unit.stem + ".o")
        run(a.compiler, "build", unit, *flags, "--emit-obj", "-o", obj)
        objects.append(obj)
    run(a.compiler, "build", ROOT / "tools/graphics/main.aeth", *flags, "-o", tools / "aether-graphics")

    def native(source, *opts):
        obj = tmp / (Path(source).stem + ".o")
        run(*cc, *opts, "-c", NATIVE / source, "-o", obj)
        objects.append(obj)

    if metal:
        cc += ["-DAG_WITH_METAL"]
        for name in ["metal.m", "metal_surface.m", "present.m"]:
            native(name, "-fobjc-arc", "-fblocks")
        shaders["gfx_present.metal"] = emit("metal-render", DEVICE / "gfx_image.aeth", kernels / "gfx_present.metal")
        point = tmp/"gfx_pixel.metal"
        shaders["gfx_present.metal"]["point"] = emit("metal-pixel", DEVICE / "gfx_pixel.aeth", point)
        shutil.copyfile(DEVICE/"gfx_pixel.aeth", kernels/"gfx_pixel.aeth")
        with (kernels/"gfx_present.metal").open("ab") as out:
            out.write(point.read_bytes())
        ld += ["-framework", "Metal", "-framework", "Foundation", "-framework", "IOSurface"]
        shaders["example.metal"] = emit("metal", ROOT / "examples/graphics/metal.aeth", kernels / "example.metal")
    if vk:
        cc += ["-DAG_WITH_VULKAN"]
        if a.vulkan_include:
            cc += ["-I", a.vulkan_include.resolve(strict=True)]
        ld.append(a.vulkan_library.resolve(strict=True) if a.vulkan_library else "-lvulkan")
        native("vulkan.c")
        native("replay.c")
    native("render.c")
    archive = lib / "libaether_graphics.a"
    image = lib / ("libaether_graphics.dylib" if APPLE else "libaether_graphics.so")
    if APPLE:
        run("libtool", "-static", *objects, "-o", archive)
        run(cc[0], "-dynamiclib", "-Wl,-install_name,@rpath/" + image.name,
            *objects, *ld, "-o", image)
        if vk:
            ship_molten(stage, a.vulkan_library, image)
    else:
        run("ar", "rcs", archive, *objects)
        run(cc[0], "-shared", "-Wl,-z,defs", "-Wl,-soname," + image.name,
            *objects, *ld, "-lm", "-o", image)
    for f in [*sorted(NATIVE.glob("*.h")), NATIVE / "module.modulemap"]:
        shutil.copyfile(f, inc / f.name)
    for f in sorted((ROOT / "examples/graphics").iterdir()):
        if f.suffix in (".swift", ".rs", ".c", ".cpp", ".aeth", ".m"):
            shutil.copyfile(f, samples / f.name)
    shutil.copyfile(ROOT / "LICENSE", stage / "LICENSE")
    shutil.copyfile(ROOT / "docs/GFX_SDK.md", stage / "README.md")
    config = dict(abi=1, compiler=run(a.compiler, "--version"), cc=run(cc[0], "--version").splitlines()[0],
                  backend=a.backend, opt=int(a.opt), system=platform.system(), arch=platform.machine(),
                  devices=["cpu"] + (["metal"] if metal else []) + (["vulkan"] if vk else []),
                  kernels=shaders, devicec_sha256=sha(a.devicec), compiler_sha256=sha(a.compiler))
    files = {str(p.relative_to(stage)): sha(p) for p in sorted(stage.rglob("*")) if p.is_file()}
    config["files"] = files
    (stage / "sdk.json").write_text(json.dumps(config, indent=2, sort_keys=True) + "\n")
    return times


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--compiler", default=os.environ.get("AETHC", "aethc-native"))
    p.add_argument("--devicec", default="devicec")
    p.add_argument("--backend", choices=["llvm", "c"], default="llvm")
    p.add_argument("--opt", choices=["0", "2"], default="2")
    p.add_argument("--hardware", choices=["none", "metal", "vulkan", "both"], default="none")
    p.add_argument("--vulkan-include", type=Path)
    p.add_argument("--vulkan-library", type=Path)
    a = p.parse_args()
    if a.hardware in ("metal", "both") and not APPLE:
        p.error("Metal requires a macOS host")
    if a.hardware in ("vulkan", "both") and APPLE:
        prefix = Path(os.environ.get("HOMEBREW_PREFIX", "/opt/homebrew"))
        a.vulkan_include = a.vulkan_include or prefix / "include"
        a.vulkan_library = a.vulkan_library or prefix / "lib/libMoltenVK.dylib"
    for field in ("compiler", "devicec"):
        value = getattr(a, field)
        setattr(a, field, Path(shutil.which(value) or value).resolve(strict=True))
    if os.path.lexists(a.out):
        p.error("choose a new SDK output directory")
    dst = a.out.absolute()
    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dst.parent, prefix=".graphics-") as path:
        stage = Path(path) / "sdk"
        times = build(a, stage, Path(path))
        stage.rename(dst)
    print(json.dumps(dict(directory=str(dst), sha256=sha(dst / "sdk.json"), build_ns=times)))


if __name__ == "__main__":
    main()
