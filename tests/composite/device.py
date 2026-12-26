#!/usr/bin/env python3
"""Run native and ctypes resident DAG tests with explicitly selected real providers."""
import argparse
import ctypes as c
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
I, U, Q, P = c.c_int32, c.c_uint32, c.c_uint64, c.c_void_p


class Stats(c.Structure):
    _fields_ = [(name, Q) for name in (
        "device_id used peak uploaded downloaded passes waits transfer_submits transfer_bytes"
    ).split()] + [("buffers", U), ("kernels", U), ("pending", U), ("failure", I)]


def check(value, expected):
    if value != expected:
        raise AssertionError(f"got {value!r}, expected {expected!r}")


def bind(path):
    library = c.CDLL(str(path))
    signatures = {
        "abi": (U,), "open": (P, I, c.c_char_p, Q, P, Q, c.POINTER(I)),
        "load": (I, P, P, Q), "unload": (I, P, I), "alloc": (I, P, U, U),
        "free": (I, P, I), "upload": (I, P, I, P, U), "read": (I, P, I, P, U),
        "submit": (I, P, I, I, I, I, U), "wait": (I, P),
        "stats": (I, P, c.POINTER(Stats)), "close": (None, P),
    }
    for name, (ret, *args) in signatures.items():
        fn = getattr(library, "acd_" + name)
        fn.argtypes, fn.restype = args, ret
        setattr(library, name, fn)
    check(library.abi(), 1)
    check(c.sizeof(Stats), 88)
    return library


def exercise(lib, backend, provider, images):
    add, mul, fp, fault = (images[name].read_bytes() for name in ("add", "mul", "fp", "fault"))
    path = os.fsencode(provider)
    err = I()
    stats = Stats()

    def new(data, expected=0, target=backend, budget=8 << 20):
        # A borrowed, deliberately misaligned byte span. The caller can drop
        # the bytes immediately after open even though the kernel is resident.
        data_buf = c.create_string_buffer(b"_" + data)
        s = lib.open(target, path, budget, c.byref(data_buf, 1), len(data), c.byref(err))
        check(err.value, expected)
        check(bool(s), expected == 0)
        return s

    def slots(s, count, kind):
        ids = [lib.alloc(s, kind, count) for _ in range(3)]
        check(len(set(ids)) == 3 and min(ids) >= 0, True)
        return ids

    check(lib.wait(None), -1)
    lib.close(None)
    new(add[:48], -30)
    new(add[:-1] + bytes([add[-1] ^ 1]), -30)
    new(add, -32, target=3 - backend)
    new(add, -6, budget=0)
    new(add, -1, target=0)
    s = new(add)
    n = 193
    try:
        check(lib.wait(s), -1)
        check(lib.load(s, add, 12), -30)
        check(lib.alloc(s, 3, 1), -2)
        check(lib.alloc(s, 1, 0), -3)
        check(lib.alloc(s, 1, 4194241), -3)
        check(lib.alloc(s, 1, 4194240), -6)
        check(lib.unload(s, 0), -1)
        stale = lib.load(s, mul, len(mul))
        check(stale, 1)
        check(lib.unload(s, stale), 0)
        check(lib.unload(s, stale), -31)
        f = lib.load(s, fp, len(fp))
        check(f, 2)
        for k in (3, 4, 5):
            check(lib.load(s, mul, len(mul)), k)
        check(lib.load(s, mul, len(mul)), -6)
        a, b, out = slots(s, n, 1)
        extra = [lib.alloc(s, 2, 1) for _ in range(13)]
        check(min(extra) >= 0, True)
        check(lib.alloc(s, 2, 1), -6)
        for slot in extra:
            check(lib.free(s, slot), 0)
        old = lib.alloc(s, 2, n)
        check(lib.free(s, old), 0)
        replacement = lib.alloc(s, 2, n)
        check(replacement != old and replacement >= 0, True)
        check(lib.free(s, old), -31)
        check(lib.free(s, replacement), 0)

        x = (c.c_float * n)(*(i * 0.5 for i in range(n)))
        y = (c.c_float * n)(*((i % 9) - 5 for i in range(n)))
        result = (c.c_float * n)()
        check(lib.read(s, a, result, n), -33)
        check(lib.upload(s, a, x, n + 1), -5)
        check(lib.upload(s, a, x, n - 1), 0)
        check(lib.read(s, a, result, n - 1), 0)
        check(lib.read(s, a, result, n), -33)
        check(lib.upload(s, b, y, n), 0)
        check(lib.submit(s, f, a, b, out, n), -33)
        check(lib.upload(s, a, x, n), 0)
        check(lib.submit(s, stale, a, b, out, n), -31)
        check(lib.submit(s, f, a, b, old, n), -31)
        check(lib.submit(s, 0, a, b, out, n), -2)
        check(lib.submit(s, f, a, b, out, n - 1), -3)
        check(lib.submit(s, f, a, a, out, n), -12)
        check(lib.submit(s, f, a, b, b, n), -12)

        check(lib.submit(s, f, a, b, out, n), 0)
        check(lib.upload(s, b, y, n), -9)
        check(lib.alloc(s, 1, n), -9)
        check(lib.submit(s, f, a, b, out, n), -9)
        check(lib.wait(s), 0)
        check(lib.wait(s), -1)
        check(lib.read(s, out, result, n), 0)
        check(list(result), [x[i] + y[i] for i in range(n)])
        check(lib.stats(s, c.byref(stats)), 0)
        check((stats.passes, stats.buffers, stats.kernels, stats.failure), (1, 3, 5, 0))
        check(lib.submit(s, f, a, b, out, n), 0)  # close must drain this event
    finally:
        lib.close(s)

    s = new(fault)
    try:
        left, right, dst = slots(s, n, 2)
        check(lib.free(s, a), -31)  # buffer handle from the previous session
        values = (U * n)(*range(n))
        check(lib.upload(s, left, values, n), 0)
        check(lib.upload(s, right, values, n), 0)
        check(lib.submit(s, 0, left, right, dst, n), 0)
        check(lib.wait(s), -5)
        check(lib.read(s, dst, values, n), -10)
        check(lib.submit(s, 0, left, right, dst, n), -10)
        check(lib.stats(s, c.byref(stats)), 0)
        check((stats.failure, stats.pending, stats.downloaded), (-5, 0, 0))
        check(lib.free(s, dst), 0)
    finally:
        lib.close(s)
    return {"f32_elements": n, "fault": stats.failure, "stale_rejected": True,
            "busy_rejected": True, "pending_close": True, "budget_rejected": True}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler", default=os.environ.get("AETHC", "aethc-native"))
    p.add_argument("--cc", default=os.environ.get("CC", "clang"))
    p.add_argument("--hardware", choices=["metal", "vulkan", "both"], required=True)
    p.add_argument("--backend", choices=["llvm", "c", "both"], default="both")
    p.add_argument("--library", type=Path, help="prebuilt static archive or shared library")
    p.add_argument("--include", type=Path, default=ROOT / "runtime/composite")
    p.add_argument("--bin-dir", type=Path, help="directory with aether-device, devicec and runtime/device")
    p.add_argument("--metal-provider", type=Path)
    p.add_argument("--vulkan-provider", type=Path)
    p.add_argument("--devicec", type=Path)
    p.add_argument("--pack", type=Path, help="aether-device executable")
    p.add_argument("--work-dir", type=Path, required=True)
    a = p.parse_args()
    out = a.work_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        p.error("use an empty --work-dir")
    apple = sys.platform == "darwin"
    compiler = Path(shutil.which(a.compiler) or a.compiler).resolve()
    sdk = a.bin_dir.resolve() if a.bin_dir else compiler.parent
    devicec = (a.devicec or sdk / "devicec").resolve(strict=True)
    pack = (a.pack or sdk / "aether-device").resolve(strict=True)
    targets = ("metal", "vulkan") if a.hardware == "both" else (a.hardware,)
    providers = {"metal": a.metal_provider or sdk / "runtime/device/metal.dylib",
                 "vulkan": a.vulkan_provider or sdk / "runtime/device/vulkan.so"}
    drivers = ("llvm", "c") if a.backend == "both" else (a.backend,)
    modes = ("library",) if a.library else drivers
    env = dict(os.environ, TMPDIR=str(out))

    def run(*args):
        return subprocess.run(list(map(str, args)), check=True, cwd=ROOT, text=True, timeout=120,
                              env=env, stdout=subprocess.PIPE).stdout

    report = dict(host=[platform.system(), platform.machine()], images={}, results={},
                  scope="real providers, 3 u32 kernels per chain, no intermediate host transfers",
                  elements=[1, 63, 64, 65, 129, 4097, 65537])
    images = {}
    for target in targets:
        providers[target] = providers[target].resolve(strict=True)
        images[target] = {}
        report["images"][target] = {}
        for tag, src in (("add", HERE / "device_add.aeth"), ("mul", HERE / "device_mul.aeth"),
                         ("fp", ROOT / "examples/device/add.aeth"), ("fault", HERE / "device_fault.aeth")):
            path = out / f"{target}-{tag}.adk"
            run(pack, src, "--target", target, "--devicec", devicec, "-o", path)
            images[target][tag] = path
            report["images"][target][tag] = hashlib.sha256(path.read_bytes()).hexdigest()

    ld = [] if apple else ["-ldl"]
    expected = None
    for mode in modes:
        dst = out / mode
        dst.mkdir()
        if a.library:
            archive = a.library.resolve(strict=True)
        else:
            run(compiler, "build", ROOT / "stdlib/comp_device.aeth", "--sysroot", ROOT, "--backend",
                mode, "-O2", "--emit-obj", "-o", dst / "device.o")
            run(a.cc, "-O2", "-fPIC", "-std=c11", "-c", ROOT / "runtime/compute/loader.c",
                "-o", dst / "loader.o")
            archive = dst / "libacd.a"
            run(os.environ.get("AR", "ar"), "rcs", archive, dst / "device.o", dst / "loader.o")
        shared = archive
        if archive.suffix == ".a":
            shared = dst / ("libacd.dylib" if apple else "libacd.so")
            run(a.cc, "-dynamiclib" if apple else "-shared", "-Wl,-u," + ("_" if apple else "") + "acd_abi",
                archive, *ld, "-o", shared)
        client = dst / "device"
        run(a.cc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-I", a.include.resolve(),
            HERE / "device.c", archive, *ld, "-Wl,-rpath," + str(archive.parent), "-o", client)
        lib = bind(shared)
        report["results"][mode] = {}
        for target in targets:
            backend = 1 if target == "metal" else 2
            adks = images[target]
            native = json.loads(run(client, backend, providers[target], adks["add"], adks["mul"]))
            if expected is None:
                expected = native["checksum"]
            check(native["checksum"], expected)
            check(native["passes"], 3 * len(report["elements"]))
            check(native["uploaded"], 8 * sum(report["elements"]))
            check(native["downloaded"], 4 * sum(report["elements"]))
            checks = exercise(lib, backend, providers[target], adks)
            report["results"][mode][target] = dict(native=native, ctypes=checks)
            print(mode, target, native, checks, flush=True)
    report["status"] = "ok"
    (out / "results.json").write_text(json.dumps(report, sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    main()
