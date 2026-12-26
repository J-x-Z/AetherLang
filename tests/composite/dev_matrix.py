#!/usr/bin/env python3
"""macOS arm64. Vary LLVM host code generation, hold ADK1 and providers fixed."""
import argparse
import contextlib
import csv
import ctypes as c
import hashlib
import json
import math
import os
import platform
from pathlib import Path
import re
import subprocess

from device import ROOT, I, P, Q, U, Stats, bind, check

# One fixed native caller. Do not time ctypes crossings, verification, shader
# compilation or stats calls. Each successful submit consumes exactly one event.
CALLER = r"""
#include "ac_device.h"
#include <time.h>
static uint64_t now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC_RAW, &t);
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}
#define CALL(expr) do { int status = (expr); if (status) return status; } while(0)
int matrix_chain(void *s, int mul, const int *slots, uint32_t n,
                 const uint32_t *x, const uint32_t *y, uint32_t *result, uint64_t *elapsed) {
    int a = slots[0], b = slots[1], tmp = slots[2], out = slots[3];
    uint64_t t0 = now();
    CALL(acd_upload(s, a, x, n));
    CALL(acd_upload(s, b, y, n));
    uint64_t t1 = now();
    CALL(acd_submit(s, 0, a, b, tmp, n));
    CALL(acd_wait(s));
    CALL(acd_submit(s, mul, tmp, b, out, n));
    CALL(acd_wait(s));
    CALL(acd_submit(s, 0, out, a, tmp, n));
    CALL(acd_wait(s));
    uint64_t t2 = now();
    CALL(acd_read(s, tmp, result, n));
    uint64_t t3 = now();
    elapsed[0] = t1 - t0; elapsed[1] = t2 - t1;
    elapsed[2] = t3 - t2; elapsed[3] = t3 - t0;
    return 0;
}
"""
TIMES = ["upload_ns", "submit_wait_ns", "read_ns", "total_ns"]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def quantiles(values):
    seq = sorted(values)
    return {f"p{p}": seq[math.ceil(len(seq) * p / 100) - 1] for p in (50, 95, 99)}


def version(line):
    return re.search(r"version (\d+\.\d+\.\d+)", line).group(1)


def build(a, dst, report):
    commands = []
    def run(*cmd):
        cmd = list(map(str, cmd))
        commands.append(cmd)
        return subprocess.check_output(cmd, env=dict(os.environ, TMPDIR=str(dst)), text=True,
                                       cwd=ROOT, timeout=120).strip()

    sdk = run("/usr/bin/xcrun", "--sdk", "macosx", "--show-sdk-path")
    cc = [a.host_cc.resolve(strict=True), "-isysroot", sdk]
    common = ["-O2", "-fPIC", "-mcpu=" + a.cpu]
    report["caller"] = run(cc[0], "--version").splitlines()[0]
    report["aether"] = run(a.compiler, "--version").splitlines()[0]
    ir, caller, loader = dst / "comp_device.ll", dst / "caller.o", dst / "loader.o"
    run(a.compiler, "build", ROOT / "stdlib/comp_device.aeth", "--sysroot", ROOT,
        "--backend", "llvm", "-O0", "--emit-llvm", "-o", ir)
    report["ir_sha256"] = digest(ir)
    (dst / "caller.c").write_text(CALLER)
    run(*cc, "-std=c11", *common, "-I", ROOT / "runtime/composite", "-c", dst / "caller.c", "-o", caller)
    run(*cc, "-std=c11", *common, "-c", ROOT / "runtime/compute/loader.c", "-o", loader)

    libs = {}
    for prefix in a.llvm_prefix:
        tools = prefix.resolve(strict=True) / "bin"
        clang, opt = tools / "clang", tools / "opt"
        v = version(run(clang, "--version"))
        check(version(run(opt, "--version")), v)
        if v in libs:
            raise ValueError("duplicate LLVM version " + v)
        obj, lib = dst / f"device-{v}.o", dst / f"device-{v}.dylib"
        run(opt, "-passes=verify", "-disable-output", ir)
        run(clang, "--no-default-config", "-isysroot", sdk, *common, "-Wno-override-module",
            "-x", "ir", "-c", ir, "-o", obj)
        run(*cc, "-dynamiclib", obj, loader, caller, "-o", lib)
        report["llvm"][v] = dict(host_object_sha256=digest(obj), target=run(clang, "-dumpmachine"))
        libs[v] = bind(lib)
        libs[v].matrix_chain.argtypes = [P, I, c.POINTER(I), U, P, P, P, c.POINTER(Q)]
        libs[v].matrix_chain.restype = I
    (dst / "commands.json").write_text(json.dumps(commands, indent=2) + "\n")
    return libs


def execute(a, libs, target, report, rows):
    provider = (a.metal_provider if target == "metal" else a.vulkan_provider).resolve(strict=True)
    blobs = [(a.adk_dir / f"{target}-{op}.adk") for op in ("add", "mul")]
    report["fixed"][target] = dict(provider_sha256=digest(provider), adk_sha256=list(map(digest, blobs)))
    add, mul = [p.read_bytes() for p in blobs]
    n = a.elements
    x = (U * n)(*(0x9e3779b9 * i + n for i in range(n)))
    y = (U * n)(*(0xf35aa0b1 * i + 17 for i in range(n)))
    expected = (U * n)(*((u + v) * v + u for u, v in zip(x, y)))
    actual, times = (U * n)(), (Q * 4)()
    loaded = []
    with contextlib.ExitStack() as stack:
        for v, lib in libs.items():
            err = I()
            s = lib.open(1 if target == "metal" else 2, os.fsencode(provider),
                         16 << 20, add, len(add), c.byref(err))
            check(err.value, 0)
            check(bool(s), True)
            stack.callback(lib.close, s)
            idx = lib.load(s, mul, len(mul))
            check(idx, 1)
            slots = (I * 4)(*(lib.alloc(s, 2, n) for _ in range(4)))
            check(min(slots) >= 0 and len(set(slots)) == 4, True)
            loaded.append((v, lib, s, idx, slots))
        for step in range(a.samples + a.warmup):
            x[0] = n + step + 1
            expected[0] = (x[0] + y[0]) * y[0] + x[0]
            gold = bytes(expected)
            offset = step % len(loaded)
            for rank, (v, lib, s, idx, slots) in enumerate(loaded[offset:] + loaded[:offset]):
                before, after = Stats(), Stats()
                check(lib.stats(s, c.byref(before)), 0)
                check(lib.matrix_chain(s, idx, slots, n, x, y, actual, times), 0)
                check(lib.stats(s, c.byref(after)), 0)
                if bytes(actual) != gold:
                    raise AssertionError((target, v, step, "result mismatch"))
                def delta(name):
                    return getattr(after, name) - getattr(before, name)
                check((after.failure, after.pending, after.buffers, after.kernels), (0, 0, 4, 2))
                check((delta("passes"), delta("uploaded"), delta("downloaded")), (3, 8 * n, 4 * n))
                check(delta("waits"), 3 + delta("transfer_submits"))
                check(sum(times[:3]), times[3])
                rows.append(dict(target=target, llvm=v, sample=step - a.warmup, rank=rank,
                                 elements=n, uploaded=delta("uploaded"), downloaded=delta("downloaded"),
                                 staged=delta("transfer_bytes"), waits=delta("waits"),
                                 peak_bytes=after.peak, result_sha256=hashlib.sha256(gold).hexdigest(),
                                 **dict(zip(TIMES, times))))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler", type=Path, required=True)
    p.add_argument("--llvm-prefix", type=Path, action="append", required=True)
    p.add_argument("--host-cc", type=Path, default=Path("/usr/bin/clang"))
    p.add_argument("--cpu", default="apple-m4")
    p.add_argument("--adk-dir", type=Path, required=True, help="output of tests/composite/device.py")
    p.add_argument("--metal-provider", type=Path, required=True)
    p.add_argument("--vulkan-provider", type=Path, required=True)
    p.add_argument("--elements", type=int, default=65537)
    p.add_argument("--samples", type=int, default=33)
    p.add_argument("--warmup", type=int, default=3)
    p.add_argument("--work-dir", type=Path, required=True)
    a = p.parse_args()
    if (platform.system(), platform.machine()) != ("Darwin", "arm64"):
        p.error("requires macOS arm64 with Metal and a Vulkan provider")
    if not (1 <= a.elements <= 262144 and 1 <= a.samples <= 1000 and 0 <= a.warmup <= 100):
        p.error("elements 1..262144, samples 1..1000, warmup 0..100")
    dst = a.work_dir.resolve()
    dst.mkdir(parents=True, exist_ok=True)
    if any(dst.iterdir()):
        p.error("choose an empty --work-dir")
    a.compiler = a.compiler.resolve(strict=True)
    report = dict(host=[platform.system(), platform.machine()], cpu=a.cpu,
                  scope="native host wall clock, same ADK pair per target, serial rotated LLVM order",
                  samples=a.samples, warmup=a.warmup, elements=a.elements, llvm={}, fixed={}, cells={})
    libs = build(a, dst, report)
    rows = []
    for target in ("metal", "vulkan"):
        execute(a, libs, target, report, rows)
        report["cells"][target] = {}
        for v in libs:
            data = [row for row in rows if row["target"] == target and row["llvm"] == v and row["sample"] >= 0]
            check(len(data), a.samples)
            cell = {k: quantiles(row[k] for row in data) for k in TIMES}
            cell.update(uploaded=data[0]["uploaded"], downloaded=data[0]["downloaded"],
                        max_staged=max(row["staged"] for row in data), max_peak=max(row["peak_bytes"] for row in data))
            report["cells"][target][v] = cell
            print(target, v, cell["submit_wait_ns"], cell["total_ns"], flush=True)
    with (dst / "samples.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    report["status"] = "ok"
    (dst / "results.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
