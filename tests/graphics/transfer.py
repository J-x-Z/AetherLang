#!/usr/bin/env python3
"""Check actual rectangular CPU transfers and optionally the matching Metal plans."""
import argparse
import ctypes as c
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
GFX = ROOT / "runtime/graphics"
U, Q, P, I = c.c_uint32, c.c_uint64, c.c_void_p, c.c_int32
MAX = (1 << 64) - 1
CPU, GPU, SHARED, GUEST, EXTERNAL = range(1, 6)
MAPPED, BOUND, IMPORTED, EXPORTED, COHERENT, READY, EXPLICIT, VERIFIED, ACQUIRED = (1 << k for k in range(9))
BORROW, GPU_COPY, GPU_FORMAT, CAN_CPU, FLUSH = (1 << k for k in range(5))


class Endpoint(c.Structure):
    _fields_ = [(k, Q) for k in "object generation bytes offset valid_through required completed".split()] + [
        (k, U) for k in "kind format stride alignment access state owner acquired_by device".split()] + [("mapped", P)]


class Request(c.Structure):
    _fields_ = [(k, Q) for k in "frame src_generation dst_generation".split()] + [
        (k, U) for k in "owner device gpu_alignment caps width height x y w h".split()]


class Plan(c.Structure):
    _fields_ = [(k, Q) for k in "full_bytes copied_bytes avoided_bytes".split()] + [
        (k, U) for k in "path obligations copies spans src_word src_words dst_word dst_words pixels".split()
    ] + [("params", U*32)]


class Stats(c.Structure):
    _fields_ = [(k, Q*8) for k in "completed copies bytes avoided".split()] + [("failed", Q)]


class View(c.Structure):
    _fields_ = [("buffer", P), ("offset", U), ("count", U)]


def require(value, message):
    if not value:
        raise ValueError(message)


def ok(code):
    if code:
        raise ValueError(f"unexpected transfer or Metal result {code}")


def change(value, **fields):
    result = type(value).from_buffer_copy(value)
    for name, v in fields.items():
        setattr(result, name, v)
    return result


def bindings(lib):
    for name in ("ag_transfer_plan", "ag_transfer_cpu"):
        f = getattr(lib, name)
        f.argtypes = list(map(c.POINTER, (Endpoint, Endpoint, Request, Plan)))
        f.restype = I
    lib.ag_transfer_account.argtypes = [c.POINTER(Stats), c.POINTER(Plan), I]
    lib.ag_transfer_account.restype = I


def endpoint(data, obj, stride, at=0):
    return Endpoint(obj, 17, c.sizeof(data), at*4, 93, 0, 0, CPU, 1, stride, 4, 3, 0, 20, 0, 0, c.addressof(data))


def edges(lib):
    source, dest = (U*96)(*range(96)), (U*96)()
    a, b = endpoint(source, 1, 12), endpoint(dest, 2, 12)
    job = Request(3, 17, 17, 20, 0, 0, CAN_CPU, 10, 8, 2, 1, 7, 4)
    decision, execute, account = lib.ag_transfer_plan, lib.ag_transfer_cpu, lib.ag_transfer_account
    stats, plan = Stats(), Plan()
    rejected = []

    def reject(src, dst, request, code):
        before = bytes(plan), bytes(source), bytes(dest)
        require(decision(src, dst, request, plan) == code, f"expected plan status {code}")
        require(execute(src, dst, request, plan) == code, f"expected execution status {code}")
        require((bytes(plan), bytes(source), bytes(dest)) == before, "failed operation wrote data")
        rejected.append(code)

    reject(change(a, bytes=375), b, job, -2)
    reject(change(a, offset=MAX), b, job, -2)
    reject(change(a, mapped=MAX-3), b, job, -2)
    reject(change(a, alignment=3), b, job, -1)
    reject(change(a, access=2), b, job, -4)
    reject(a, change(b, access=1), job, -4)
    reject(a, b, change(job, x=10), -2)
    reject(a, b, change(job, src_generation=16), -3)
    reject(a, b, change(job, frame=94), -3)
    reject(a, b, change(job, width=16385), -1)
    reject(a, a, job, -6)
    reject(a, change(b, mapped=a.mapped), job, -6)
    reject(a, change(a, format=2), change(job, caps=BORROW), -6)
    reject(a, change(b, kind=GPU, state=MAPPED), job, -4)
    reject(a, change(b, kind=GUEST, state=MAPPED | COHERENT), job, -4)
    reject(a, change(b, kind=EXTERNAL, state=IMPORTED | COHERENT), job, -4)
    reject(a, change(b, kind=SHARED, state=MAPPED), job, -5)
    noncoherent = change(b, kind=SHARED, state=MAPPED | READY)
    reject(a, noncoherent, job, -7)
    ok(execute(a, noncoherent, change(job, caps=CAN_CPU | FLUSH), plan))
    require(plan.obligations == 1 and dest[14] == 14, "missing flush obligation")
    borrowed = change(job, caps=BORROW)
    ok(decision(a, a, borrowed, plan))
    require(plan.path == 1 and not plan.copies and plan.avoided_bytes == 320, "reuse")
    ok(account(stats, plan, 0))
    ok(execute(a, b, change(job, w=0), plan))
    require(plan.path == 0 and not plan.copies, "idle")
    ok(account(stats, plan, 0))
    guest = change(a, kind=GUEST, state=VERIFIED | EXPLICIT | MAPPED | ACQUIRED | COHERENT,
                   owner=43, acquired_by=20, required=7, completed=7)
    reject(change(guest, completed=6), b, job, -5)
    reject(change(guest, required=0), b, job, -1)
    reject(change(guest, acquired_by=42), b, job, -4)
    reject(change(guest, mapped=None), b, job, -4)
    ok(decision(guest, guest, borrowed, plan))
    require(plan.path == 3 and plan.obligations == 6, "shared view")
    ok(account(stats, plan, 0))
    ok(execute(guest, b, job, plan))
    require(plan.path == 6 and plan.obligations == 2, "lease handback")
    ok(account(stats, plan, 0))
    ext = change(guest, kind=EXTERNAL, state=EXPLICIT | COHERENT | EXPORTED | VERIFIED, owner=20,
                 acquired_by=0, mapped=None)
    reject(ext, b, job, -7)
    dev = change(job, device=1, gpu_alignment=4, caps=GPU_COPY | GPU_FORMAT | CAN_CPU)
    native = change(ext, state=EXPLICIT | COHERENT | IMPORTED | VERIFIED | BOUND, device=1)
    ok(decision(ext, native, change(dev, caps=BORROW), plan))
    require(plan.path == 2, "verified native import")
    reject(ext, change(native, device=2), change(dev, caps=BORROW), -7)
    reject(ext, change(native, state=EXPLICIT | COHERENT | EXPORTED | VERIFIED | BOUND),
           change(dev, caps=BORROW), -4)
    private = change(a, kind=GPU, mapped=None, state=BOUND, device=1)
    reject(private, a, borrowed, -4)
    other = change(private, object=2)
    reject(private, change(other, device=2), dev, -7)
    ok(decision(private, other, dev, plan))
    require(plan.path == 4 and execute(private, other, dev, plan) == -7, "private GPU isolation")
    shared = change(b, kind=SHARED, state=MAPPED | COHERENT | BOUND, device=1)
    ok(execute(change(shared, object=1, mapped=a.mapped), shared, change(dev, gpu_alignment=256), plan))
    require(plan.path == 6, "unaligned GPU fallback")
    # Distinct subviews of one arena can transfer when their complete
    # padded footprints do not overlap.
    arena = (U*192)(*range(192))
    left, right = endpoint(arena, 1, 12), endpoint(arena, 1, 12, 96)
    ok(execute(left, right, job, plan))
    require(arena[96+14] == 14 and arena[96+13] == 109, "arena boundaries")
    reject(left, change(right, offset=95*4-8), job, -6)
    ok(account(stats, None, -1))
    stats.bytes[6] = MAX
    before = bytes(stats)
    require(account(stats, plan, 0) == -8 and bytes(stats) == before, "stats overflow")
    return dict(rejected=len(rejected), failures=stats.failed, zero_copy_routes=[1, 2, 3])


def copy_oracle(lib):
    rng = random.Random(0x5352)
    stats, plan, digest = Stats(), Plan(), hashlib.sha256()
    expected = [0]*8
    moved = [0]*8
    avoided = [0]*8
    for i in range(512):
        width, height = rng.randint(1, 43), rng.randint(1, 27)
        x, y = rng.randrange(width), rng.randrange(height)
        w, h = rng.randint(1, width-x), rng.randint(1, height-y)
        sa, sb = width + rng.randrange(6), width + rng.randrange(6)
        if i % 11 == 0:
            x, y, w, h, sa, sb = 0, 0, width, height, width, width
        start, end = rng.randrange(6), rng.randrange(6)
        src = (U*(start+height*sa+8))()
        dst = (U*(end+height*sb+8))()
        for j in range(len(src)):
            src[j] = rng.getrandbits(32)
        c.memset(c.addressof(dst), 0xA7, c.sizeof(dst))
        reference = bytearray(bytes(dst))
        original = bytes(src)
        a, b = endpoint(src, 1, sa, start), endpoint(dst, 2, sb, end)
        a.format, b.format = 1 + (i & 1), 1 + ((i >> 1) & 1)
        route = 7 if a.format != b.format else 6
        job = Request(3, 17, 17, 20, 0, 0, CAN_CPU, width, height, x, y, w, h)
        for row in range(y, y+h):
            for col in range(x, x+w):
                j, k = (start + row*sa + col)*4, (end + row*sb + col)*4
                pixel = original[j:j+4]
                reference[k:k+4] = pixel[2::-1]+pixel[3:] if route == 7 else pixel
        ok(lib.ag_transfer_cpu(a, b, job, plan))
        ok(lib.ag_transfer_account(stats, plan, 0))
        require(plan.path == route and bytes(src) == original and bytes(dst) == reference, f"rectangle {i}")
        spans = 1 if route == 6 and sa == sb == w else h
        require(plan.spans == spans and plan.copied_bytes == w*h*4, "row spans")
        digest.update(bytes(dst))
        expected[route] += 1
        moved[route] += w*h*4
        avoided[route] += (width*height-w*h)*4
    require(list(stats.completed) == list(stats.copies) == expected and list(stats.bytes) == moved
            and list(stats.avoided) == avoided, "route accounting")
    return dict(cases=sum(expected), moved=moved, avoided=avoided, sha256=digest.hexdigest())


def metal(lib, provider, shader):
    from contextlib import ExitStack

    def fn(name, *args, result=I):
        symbol = getattr(provider, "ag_metal_" + name)
        symbol.argtypes, symbol.restype = args, result
        return symbol

    out = c.POINTER(P)
    release = fn("release", P, result=None)
    with ExitStack() as stack:
        def own(f, *args):
            v = P()
            status = f(*args, c.byref(v))
            if v.value:
                stack.callback(release, v)
            ok(status)
            return v

        context = own(fn("open", P, P, U, U, out), None, None, 2, 1)
        kernel = own(fn("prepare", P, P, Q, U, out), context, shader, len(shader), 0)
        alloc = fn("alloc", P, Q, out)
        source, dest = own(alloc, context, 4096), own(alloc, context, 4096)
        native = fn("native", P, result=P)(source)
        imported = own(fn("import", P, P, out), context, native)
        address = fn("contents", P, result=P)
        src = (U*1024).from_address(address(source))
        dst = (U*1024).from_address(address(dest))
        require(address(imported) == c.addressof(src), "imported different backing")
        for i in range(len(src)):
            src[i] = (i * 0x42310257 + 17) % (1 << 32)
        state = MAPPED | BOUND | COHERENT
        producer = change(endpoint(src, 1, 48, 4), kind=SHARED, state=state, device=1)
        a = change(producer, state=state | IMPORTED | VERIFIED)
        b = change(endpoint(dst, 2, 51, 8), kind=SHARED, state=state, device=1)
        job = Request(4, 17, 17, 20, 1, 4, BORROW | GPU_COPY | GPU_FORMAT | CAN_CPU,
                      41, 19, 3, 5, 33, 11)
        plan, stats = Plan(), Stats()
        ok(lib.ag_transfer_plan(producer, a, job, plan))
        require(plan.path == 2, "Metal import not reused")
        ok(lib.ag_transfer_account(stats, plan, 0))
        checks = []
        for fmt in (1, 2):
            c.memset(c.addressof(dst), 0xA1, 4096)
            original, reference = bytes(src), bytearray(bytes(dst))
            for y in range(job.y, job.y + job.h):
                for x in range(job.x, job.x + job.w):
                    j = a.offset + (y * a.stride + x) * 4
                    k = b.offset + (y * b.stride + x) * 4
                    pixel = original[j:j+4]
                    reference[k:k+4] = pixel if fmt == 1 else pixel[2::-1]+pixel[3:]
            ok(lib.ag_transfer_plan(a, change(b, format=fmt), job, plan))
            require(plan.path == 3+fmt, "expected GPU plan")
            frame = own(fn("begin", P, out), context)
            read, write = View(imported, plan.src_word, plan.src_words), View(dest, plan.dst_word, plan.dst_words)
            dispatch = fn("dispatch", P, P, P, View, View, View, U, U)
            ok(dispatch(frame, kernel, plan.params, read, read, write, plan.pixels, 64))
            ok(fn("submit", P, P, P)(frame, None, None))
            ok(fn("wait", P, P)(frame, None))
            require(bytes(dst) == reference and bytes(src) == original, "Metal pixels or padding")
            ok(lib.ag_transfer_account(stats, plan, 0))
            checks.append(hashlib.sha256(bytes(dst)).hexdigest())
        require(list(stats.completed)[2:6] == [1, 0, 1, 1] and list(stats.bytes)[4:6] == [1452, 1452],
                "Metal route accounting")
        return dict(checksums=checks, moved=list(stats.bytes), avoided=list(stats.avoided))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", default=os.environ.get("AETHC", "aethc-native"))
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--devicec", type=Path, help="also run a small real Metal copy and swizzle on macOS")
    args = parser.parse_args()
    if args.devicec and sys.platform != "darwin":
        parser.error("--devicec needs a macOS Metal device")
    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    if any(work.iterdir()):
        parser.error("use a new or empty directory")
    compiler = Path(shutil.which(args.compiler) or args.compiler).resolve()
    tmp = work / "tmp"
    tmp.mkdir()
    env = dict(os.environ, TMPDIR=str(tmp), CLANG_MODULE_CACHE_PATH=str(tmp / "modules"))

    def run(*argv):
        p = subprocess.run(argv, cwd=work, env=env, text=True, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=120)
        with (work / "run.jsonl").open("a", encoding="utf-8") as log:
            print(json.dumps(dict(argv=list(map(str, argv)), status=p.returncode,
                                  stdout=p.stdout, stderr=p.stderr)), file=log)
        if p.returncode:
            raise SystemExit(f"{argv[0]} returned {p.returncode}\n{p.stderr}\n{p.stdout}")
        return p.stdout.strip()

    entry = work / "transfer.aeth"
    entry.write_text("#![no_main]\nuse gfx_transfer::*;\n", encoding="utf-8")
    abi = work / "layout.c"
    layout = ['#include "gfx_transfer.h"', '#include <stddef.h>']
    for name, struct in [("Endpoint", Endpoint), ("Request", Request), ("Plan", Plan), ("Stats", Stats)]:
        tag = "AGTransfer" + name
        layout.append(f'_Static_assert(sizeof({tag}) == {c.sizeof(struct)}, "{tag}");')
        for field, _ in struct._fields_:
            layout.append(f'_Static_assert(offsetof({tag},{field}) == {getattr(struct, field).offset}, "{field}");')
    abi.write_text("\n".join(layout) + "\n", encoding="utf-8")
    cc = [os.environ.get("CC", "clang"), "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-I", GFX]
    run(*cc, "-fsyntax-only", abi)
    link = ["-dynamiclib" if sys.platform == "darwin" else "-shared"]
    report = dict(compiler=run(compiler, "--version"), compiler_sha256=sha(compiler),
                  host=platform.platform(), backends={})
    files = [GFX / "gfx_transfer.h", Path(__file__).resolve(),
             *(ROOT / "stdlib" / f"gfx_{name}.aeth" for name in ("transfer", "rows", "image", "graph"))]
    if args.devicec:
        kernel = ROOT / "runtime/device/gfx_image.aeth"
        msl = work / "gfx_image.metal"
        report["manifest"] = json.loads(run(args.devicec.resolve(), "metal", kernel, msl))
        report["devicec_sha256"], report["shader_sha256"] = sha(args.devicec), sha(msl)
        files.extend([kernel, GFX / "metal.m", GFX / "gfx_metal.h"])
        run(*cc, "-fobjc-arc", "-fblocks", "-c", GFX / "metal.m", "-o", work / "metal.o")
        # Load Objective-C classes once, shared by both Aether backends.
        run(cc[0], "-dynamiclib", work / "metal.o", "-framework", "Metal", "-framework", "Foundation",
            "-o", work / "metal.dylib")
        provider = c.CDLL(str(work / "metal.dylib"))
    for backend in ("llvm", "c"):
        obj, libpath = work / f"{backend}.o", work / f"{backend}.so"
        run(compiler, "build", entry, "--sysroot", ROOT, "--backend", backend,
            "-O2", "--emit-obj", "-o", obj)
        run(cc[0], obj, *link, "-o", libpath)
        lib = c.CDLL(str(libpath))
        bindings(lib)
        result = dict(edges=edges(lib), cpu=copy_oracle(lib))
        if args.devicec:
            result["metal"] = metal(lib, provider, msl.read_bytes())
        report["backends"][backend] = result
    require(report["backends"]["llvm"] == report["backends"]["c"], "backend mismatch")
    report["sources"] = {str(p.relative_to(ROOT)): sha(p) for p in files}
    target = work / "transfer.json"
    target.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(dict(report=str(target), backends=["llvm", "c"], **report["backends"]["c"])))


if __name__ == "__main__":
    main()
