#!/usr/bin/env python3
"""Run an x86-64 Linux VM or build a Windows x64 or Android arm64 Vulkan test kit."""

import argparse
import hashlib
from pathlib import Path
import shutil
import sys
import tempfile

from device_support import ROOT, Runner, Tools
from linux_guest import guest
from quantum_scale import EQUAL, MIB, allowance, estimate, feedback, headroom

FIX = ROOT / "tests/regressions"
SOURCES = {
    "scale": FIX / "compute/grid_scale.aeth",
    "joint22": FIX / "vqpu/joint22.aeth",
    "scale_compact": FIX / "vqpu/scale_compact.aeth",
}


def compile_suite(a, t, directory, backend):
    if a.android:
        triple = "aarch64-linux-android"
        cc = [a.cc, "-fPIE", "-pie", "-Wl,-z,max-page-size=16384", "-Wl,-z,common-page-size=16384"]
    elif a.windows:
        triple = "x86_64-pc-windows-gnu"
        cc = ["zig", "cc", "-target", "x86_64-windows-gnu"]
    else:
        triple = "x86_64-unknown-linux-musl"
        cc = ["zig", "cc", "-target", "x86_64-linux-musl", "-static"]
    cc.extend(["-O2", "-s"])
    sources = dict(SOURCES)
    if a.android:
        sources["dispatch"] = FIX / "device/dispatch.aeth"
    for unit, source in sources.items():
        emit, suffix = ("--emit-obj", ".o") if backend == "llvm" else ("--emit-c", ".c")
        obj = t.out / (unit + "-" + backend + suffix)
        t.run(
            [
                a.compiler.resolve(),
                source,
                "--sysroot",
                ROOT,
                "--target",
                triple,
                "--backend",
                backend,
                "-O2",
                emit,
                "-o",
                obj,
            ]
        )
        objects = [obj]
        if unit == "scale":
            objects.append(FIX / "compute/device_timing.c")
            if a.windows:
                objects.append("-lpsapi")
            if a.android:
                objects.append("-ldl")
        if unit == "dispatch":
            objects.extend([ROOT / "runtime/compute/loader.c", "-ldl"])
        name = unit if a.linux else f"{unit}-{backend}"
        exe = directory / (name + ".exe" if a.windows else name)
        t.run([*cc, *objects, "-lm", "-o", exe])
    if a.linux:
        t.run([*cc, FIX / "compute/grid_init.c", "-o", directory / "init"])


def linux(a):
    t = Runner(a)
    for backend in a.backends:
        directory = t.out / backend
        directory.mkdir(exist_ok=True)
        compile_suite(a, t, directory, backend)
        # The VM bounds RAM independently. No swap, host disks, shares or network.
        if (
            max(estimate(k, q, 1)["combined"] for k, q in [("cpu", 22), ("joint", 0), ("compact", 0)])
            > 256 * MIB
        ):
            raise RuntimeError("guest address space too small")
        if allowance(*headroom(), 1 << 30) < 768 * MIB:
            raise RuntimeError("not enough physical headroom for a 512 MiB guest and QEMU")
        serial = guest(t.run, directory, a.linux, ["init", *SOURCES], ram=512)
        for pattern in (
            "words32=ok",
            "cpu q=16 amplitudes=65536",
            "cpu q=22 amplitudes=4194304",
            "rollback=2 remaining=0",
            "tableau q=2048",
            "sparse q=62 support=4096",
            "mps q=256",
            "scale Linux exit=0\n",
        ):
            if pattern not in serial:
                raise RuntimeError((pattern, serial[-1000:]))
        print("PASS Linux QEMU", backend, directory)
        print(serial[-980:], flush=True)


def portable(a):
    t = Tools(a)
    label = "android-arm64" if a.android else "windows-x64"
    directory = Path(tempfile.mkdtemp(prefix=label + "-", dir=t.out))
    for backend in a.backends:
        compile_suite(a, t, directory, backend)
    # Compile the device program on the host. No target-side glslc, SDK or compiler.
    image = t.kernel("runtime/device/vqpu.aeth", "vulkan")[0]
    shutil.copyfile(image, directory / image.name)
    qc = t.out / "qisac"
    t.build("src_aether/core/qisac.aeth", qc, a.backends[0], link=False)
    for q in [n for n, _ in EQUAL] + [17]:
        path = feedback(t, qc, q)
        shutil.copyfile(path, directory / path.name)
    driver = [sys.executable, "-B", ROOT / "scripts/build_vulkan.py", "--cc", a.cc]
    if a.android:
        from quantum_scale_android import add_runner

        t.run([*driver, "--android", "--output", directory / "vulkan.so"])
        for source in ["examples/device/pair.aeth", "tests/regressions/device/last_lane.aeth"]:
            probe = t.kernel(source, "vulkan")[0]
            shutil.copyfile(probe, directory / probe.name)
        add_runner(directory)
    else:
        t.run(
            [
                *driver,
                "--target",
                "x86_64-windows-gnu",
                "--include",
                a.include.resolve(),
                "--library",
                a.library.resolve(),
                "--output",
                directory / "vulkan.dll",
            ]
        )
        windows_runner(a, directory)
    files = sorted(directory.iterdir())
    (directory / "SHA256SUMS").write_text(
        "".join(f"{hashlib.sha256(file.read_bytes()).hexdigest()}  {file.name}\n" for file in files)
    )
    print(label, "compiled and linked, execution pending", directory)


def windows_runner(a, directory):
    for script in ["quantum_scale.py", "device_support.py"]:
        shutil.copyfile(ROOT / "tests" / script, directory / script)
    default = "llvm" if "llvm" in a.backends else "c"
    (directory / "run.cmd").write_bytes(
        (
            '@echo off\r\ncd /d "%~dp0" || exit /b 1\r\n'
            "py -3 -B quantum_scale.py --prebuilt . --work-dir results --device vulkan "
            f"--provider .\\vulkan.dll --backends {default} %*\r\nexit /b %errorlevel%\r\n"
        ).encode("ascii")
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--linux", type=Path, help="trusted x86-64 Linux bzImage with initramfs and serial")
    mode.add_argument("--windows", action="store_true")
    mode.add_argument("--android", action="store_true", help="build a standalone arm64 Android kit")
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--backends", nargs="+", choices=["c", "llvm"], default=["llvm"])
    parser.add_argument("--cc", help="MinGW or NDK aarch64-linux-android<API>-clang driver")
    parser.add_argument("--include", type=Path, help="Vulkan headers")
    parser.add_argument("--library", type=Path, help="Windows Vulkan import library")
    parser.add_argument("--devicec", type=Path)
    parser.set_defaults(device=None)
    args = parser.parse_args()
    if args.windows and not (args.cc and args.include and args.library):
        parser.error("Windows requires --cc, --include and --library")
    if args.android and not args.cc:
        parser.error("Android requires --cc with an arm64 NDK compiler")
    if args.linux:
        linux(args)
    else:
        portable(args)
