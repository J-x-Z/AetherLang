#!/usr/bin/env python3
"""Cross-link the CPU graphics archive and test two C hosts on diskless Linux."""
import argparse
import csv
import json
import os
from pathlib import Path
import sys

from benchmark import CASES, FIELDS

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "engineering04")]
from engineering04.linux_guest import ARCH, boot
from cross_hosted import Test, language_flags
from measure import ROOT, checksum

NATIVE = ROOT / "runtime/graphics"
BACKENDS = ("c", "llvm")
# Small odd-sized input, 2x scale, and a clipped rectangle with an odd span.
SIZE = (130, 78)
INIT = b"""#!/bin/busybox sh
set -eu
[ "$$" = 1 ] && [ -f /aether-test-ramdisk ] || exit 64
trap 'echo AETHER-LINUX-EXIT "$?"; /bin/busybox reboot -f' EXIT
/bin/busybox uname -mrs
for backend in c llvm; do
    echo GRAPHICS "$backend"
    /bin/graph-"$backend"
    for scenario in %s; do
        /bin/bench-"$backend" 1 %d %d "$scenario" 1 0 - - -
    done
done
echo AETHER-LINUX-PASS
""" % (" ".join(CASES).encode(), *SIZE)


def build(t, target, devicec):
    cc = [t.zig, "cc", "-target", target.replace("-unknown", ""), "-O2"]
    core = t.work / "image_map.aeth"
    info = json.loads(t.run(devicec, "core", ROOT / "runtime/device/gfx_image.aeth", core))
    assert info["abi"] == 1
    for src in (NATIVE / "render.c", HERE / "graph.c", HERE / "bench.c"):
        t.run(*cc, "-std=c11", "-D_POSIX_C_SOURCE=200809L", "-UNDEBUG", "-I", NATIVE,
              "-c", src, "-o", src.stem + ".o")
    files = {}
    for backend in BACKENDS:
        flags = ["--sysroot", ROOT, "--target", target, "--backend", backend, "-O2"]
        for src in (core, NATIVE / "library.aeth"):
            cmd = [t.compiler, "build", src, *flags]
            obj = src.stem + "-" + backend + ".o"
            if backend == "c":
                t.run(*cmd, "--emit-c", "-o", src.stem + ".c")
                t.run(*cc, *language_flags("c"), "-c", src.stem + ".c", "-o", obj)
            else:
                t.run(*cmd, "--cc", t.cc, "--emit-obj", "-o", obj)
        archive = f"libaether_graphics-{backend}.a"
        t.run(t.zig, "ar", "rcs", archive, f"library-{backend}.o", f"image_map-{backend}.o", "render.o")
        for host in ("graph", "bench"):
            name = host + "-" + backend
            t.run(*cc, "-s", host + ".o", archive, "-lm", "-lpthread", "-o", name)
            files["bin/" + name] = t.work / name
    return files


def verify(lines, target):
    assert any(s.startswith("Linux ") and s.endswith(" " + target.split("-")[0]) for s in lines)
    assert "AETHER-LINUX-EXIT 0" in lines
    assert sum(s.startswith("graph ABI, CPU execution") for s in lines) == len(BACKENDS)
    observed = {}
    backend = None
    for line in lines:
        if line.startswith("GRAPHICS "):
            backend = line.split()[1]
        if not line.startswith("1,"):
            continue
        fields = next(csv.reader([line]))
        assert len(fields) == len(FIELDS), line
        row = dict(zip(FIELDS, fields))
        assert (int(row["width"]), int(row["height"])) == SIZE
        key = (backend, row["case"], row["variant"])
        assert key not in observed
        observed[key] = row["checksum"]
    # bench.c checks the full image before and after each interleaved sweep.
    # Compare those verified frames across backends and architectures too.
    reference = {case: observed["c", case, "hand-c"] for case in CASES}
    expected = {}
    for case in CASES:
        variants = ["hand-c", "generated", "fused"]
        if case in ("layers", "damage", "chain", "blur"):
            variants.append("separate")
        for b in BACKENDS:
            for v in variants:
                expected[b, case, v] = reference[case]
    assert observed == expected, observed
    return dict(size=SIZE, image_cases=len(observed), graph_runs=len(BACKENDS), checksums=reference)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for opt in ("compiler", "devicec", "linux-dir", "work-dir"):
        p.add_argument("--" + opt, type=Path, required=True)
    p.add_argument("--arches", nargs="+", choices=ARCH, default=["arm64", "amd64"])
    p.add_argument("--zig", default="zig")
    p.add_argument("--cc", default=os.getenv("AETHER_DEBUG_CC", "clang"))
    p.set_defaults(seed=None, qemu=False)
    a = p.parse_args()
    if not __debug__:
        p.error("verification requires assertions")
    root = a.work_dir.resolve()
    devicec = a.devicec.resolve(strict=True)
    reference = None
    for arch in a.arches:
        work = root / arch
        work.mkdir(parents=True)
        print("Building", arch, flush=True)
        t = Test(argparse.Namespace(**{**vars(a), "work_dir": work}))
        files = build(t, ARCH[arch][0], devicec)
        binaries = {k: checksum(v) for k, v in files.items()}
        report = boot(arch, a.linux_dir.resolve(), work, files, INIT, 120)
        result = verify(report.pop("console"), report["target"])
        assert reference is None or result == reference
        reference = result
        report.update(result, artifacts=binaries, backends=BACKENDS, graphics="CPU only",
                      compiler=checksum(t.compiler), devicec=checksum(devicec))
        (work / "linux.json").write_text(json.dumps(report, indent=2) + "\n")
        print(arch, report["kernel"], result, flush=True)


if __name__ == "__main__":
    main()
