#!/usr/bin/env python3
"""Measure real single-queue AGC1 playback, alternating the two variants after first use."""
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import sys

from vulkan import ROOT, GFX, TESTS, build_shader, compiler, options, run, sha, tools


def parse(line):
    return {k: int(v) if v.isdigit() else v for k, v in (part.split("=") for part in line.split())}


def summary(rows):
    # Nearest-rank percentiles. Only include GPU sums with all timestamps.
    result = {}
    for name in ("cpu_ns", "gpu_ns", "elapsed_ns"):
        values = sorted(row[name] for row in rows if name != "gpu_ns" or
                        row["gpu_samples"] == row["submissions"])
        item = {"n": len(values)}
        if values:
            for p in (50, 95, 99):
                item[f"p{p}"] = values[math.ceil(len(values) * p / 100) - 1]
        result[name] = item
    return result


def build(args):
    if args.sdk:
        sdk = args.sdk.resolve()
        out = args.work_dir.resolve()
        out.mkdir(parents=True, exist_ok=True)
        cc, lib = compiler(sdk / "include")
        probe = subprocess.run([*cc, "-E", "-x", "c", "-include", "vulkan/vulkan.h", "-"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        if probe.returncode:
            raise SystemExit("SDK replay requires usable Vulkan headers. Set CPATH to the directory "
                             "containing vulkan/vulkan.h.")
        if sys.platform == "darwin":
            lib = sdk / "lib/libMoltenVK.dylib"
            if not lib.is_file():
                raise SystemExit("SDK replay requires a Vulkan SDK bundle containing lib/libMoltenVK.dylib")
            cc.extend(["-Xlinker", "-rpath", "-Xlinker", lib.parent])
        source = sdk / "examples/graphics/vulkan_replay.c"
        archive = sdk / "lib/libaether_graphics.a"
        shader = sdk / "kernels/gfx_image.spv"
        provenance = {"mode": "sdk", "spv_sha256": sha(shader)}
    else:
        out, dc, cc, lib = tools(args)
        source = ROOT / "examples/graphics/vulkan_replay.c"
        shader = out / "gfx_image.spv"
        provenance = build_shader(dc, args.glslc, ROOT / "runtime/device/gfx_image.aeth", shader)
        command = ROOT / "stdlib/gfx_commands.aeth"
        backend = os.environ.get("AETHER_BACKEND", "llvm")
        provenance.update(mode="source", devicec_sha256=sha(dc), backend=backend,
                          commands_sha256=sha(command), adapter_sha256=sha(GFX / "vulkan.c"),
                          replay_sha256=sha(GFX / "replay.c"))
        objects = [out / "commands.o"]
        run(args.compiler, "build", command, "--sysroot", ROOT, "--backend", backend,
            "-O2", "--emit-obj", "-o", objects[0])
        for name in ("vulkan", "replay"):
            objects.append(out / (name + ".o"))
            run(*cc, "-c", GFX / (name + ".c"), "-o", objects[-1])
        archive = out / "libreplay-test.a"
        if sys.platform == "darwin":
            run("libtool", "-static", "-o", archive, *objects)
        else:
            run("ar", "rcs", archive, *objects)
    provenance.update(example_sha256=sha(source), library_sha256=sha(archive), provider=Path(lib).name)
    demo = out / "vulkan_replay"
    guards = out / "replay_guards"
    run(*cc, source, archive, lib, "-o", demo)
    run(*cc, TESTS / "vulkan_replay_guards.c", archive, lib, "-o", guards)
    return out, shader, demo, guards, provenance


def main():
    parser = options(__doc__)
    parser.add_argument("--sdk", type=Path, help="use the SDK example, static library and SPIR-V")
    args = parser.parse_args()
    out, shader, demo, guards, provenance = build(args)
    checks = parse(run(guards, shader))
    output = run(demo, shader, "--measure")
    (out / "samples.txt").write_text(output + "\n", encoding="utf-8")
    device, *lines = output.splitlines()
    rows = [parse(line) for line in lines]
    expected = [("first", 0, "raw"), ("first", 0, "optimized")]
    for i in range(1, 32):
        expected.extend(("warm", i, ("raw", "optimized")[(i+j) % 2]) for j in (0, 1))
    if [(r["phase"], r["round"], r["variant"]) for r in rows] != expected:
        raise ValueError("incomplete timing sequence")
    counts = {}
    stats = {}
    for variant in ("raw", "optimized"):
        subset = [r for r in rows if r["variant"] == variant]
        shape = {"commands": 204, "binds": 192, "barriers": 6, "submissions": 3}
        if variant == "optimized":
            shape = {"commands": 10, "binds": 3, "barriers": 3, "submissions": 1}
        shape.update(descriptors=3, dispatches=3, pixels=64*37, automatic=0, completed=shape["submissions"])
        if any(row[key] != value for row in subset for key, value in shape.items()):
            raise ValueError(f"unexpected command counts for {variant}")
        counts[variant] = shape
        stats[variant] = summary(subset[1:])
    report = dict(status="passed", device=device, arch=platform.machine(), platform=platform.system(),
                  provenance=provenance, guards=checks, counts=counts, first=rows[:2],
                  warm=rows[2:], percentiles="nearest-rank", summary=stats)
    (out / "replay.json").write_text(json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "warm"}, sort_keys=True))


if __name__ == "__main__":
    main()
