#!/usr/bin/env python3
"""Differential pixel witnesses and native C ABI checks for both Core backends."""
import argparse
import ctypes as ct
import hashlib
import json
import math
import os
from pathlib import Path
import random
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
U, I, Q, D, P = ct.c_uint32, ct.c_int32, ct.c_uint64, ct.c_double, ct.c_void_p
NONE = (1 << 64) - 1
EXACT, NUMERIC, VISUAL, APPROXIMATE = range(4)
RGBA8, BGRA8, YUVA8, RGB10A2, R32F, RGBA32F = range(1, 7)
MATCH, DIFFERENT, INSUFFICIENT = range(3)
ARGUMENT, RANGE, SEMANTICS, POLICY = (-1, -2, -3, -4)


class View(ct.Structure):
    _fields_ = [("data", P), ("bytes", Q)] + [(k, U) for k in
                "width height stride format color alpha boundary".split()]


class Policy(ct.Structure):
    _fields_ = [("mode", U), ("max_ulp", U), ("absolute", D), ("relative", D), ("max_bad_pixels", Q)]


class Result(ct.Structure):
    _fields_ = ([(k, Q) for k in
                 "pixels different outside uncertain first_pixel first_uncertain worst_abs worst_rel worst_ulp".split()]
                + [("max_abs", D), ("max_rel", D)]
                + [(k, U) for k in "max_ulp max_visual first_channel left_bits right_bits tags".split()]
                + [("status", I), ("mode", U)])


def run(*args):
    subprocess.run(args, check=True, timeout=120)


def abi_source():
    checks = ['#include "gfx_equiv.h"', "#include <stddef.h>"]
    for name, cls in (("AGEqView", View), ("AGEqPolicy", Policy), ("AGEqResult", Result)):
        checks.append(f'_Static_assert(sizeof({name}) == {ct.sizeof(cls)}, "size of {name}");')
        for member, _ in cls._fields_:
            offset = getattr(cls, member).offset
            checks.append(f'_Static_assert(offsetof({name},{member}) == {offset}, "{name}.{member}");')
    checks.append("""
int main(void) {
    float a[2] = {1.0f, 2.0f}, b[2] = {1.0f, 0x1.000002p1f};
    AGEqView x = {a,sizeof a,2,1,2,AG_EQ_R32F,AG_EQ_DATA,AG_EQ_NO_ALPHA,AG_EQ_CLAMP};
    AGEqView y = x;
    y.data = b;
    AGEqPolicy p = {.mode=AG_EQ_NUMERIC,.max_ulp=1};
    AGEqResult r;
    if (ag_equiv_abi()!=AG_EQ_ABI || ag_equiv_compare(&x,&y,NULL,&r)!=AG_EQ_DIFFERENT ||
        r.first_pixel!=1 || r.worst_ulp!=1 || r.max_ulp!=1) return 1;
    return ag_equiv_compare(&x,&y,&p,&r)!=AG_EQ_MATCH || r.outside!=0;
}
""")
    return "\n".join(checks)


def build(args, backend):
    out = args.work_dir
    obj = out / (backend + ".o")
    run(args.compiler, "build", ROOT / "stdlib/gfx_equiv.aeth", "--sysroot", ROOT,
        "--backend", backend, "-O2", "--emit-obj", "-o", obj)
    cc = os.environ.get("CC", "clang")
    host = out / ("host-" + backend)
    run(cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", ROOT / "runtime/graphics",
        out / "abi.c", obj, "-o", host)
    run(host)
    lib = out / (backend + (".dll" if os.name == "nt" else ".so"))
    run(cc, "-dynamiclib" if sys.platform == "darwin" else "-shared", obj, "-o", lib)
    fn = ct.CDLL(str(lib)).ag_equiv_compare
    fn.argtypes = [ct.POINTER(View), ct.POINTER(View), ct.POINTER(Policy), ct.POINTER(Result)]
    fn.restype = I
    return fn


def image(fmt, width, height, padding, words, alpha=1, filler=0):
    # Deliberately unaligned. The last row has no trailing padding.
    unit = 4 if fmt == RGBA32F else 1
    elements = []
    for row in range(height):
        start = row * width * unit
        elements.extend(words[start:start + width * unit])
        if row + 1 < height:
            elements.extend([filler] * padding * unit)
    raw = struct.pack(f"={len(elements)}I", *elements)
    data = ct.create_string_buffer(b"#" + raw)
    view = View(ct.addressof(data)+1, len(raw), width, height, width+padding, fmt,
                4 if fmt == R32F else 3 if fmt == YUVA8 else 1, 4 if fmt == R32F else alpha, 1)
    view.owner = data
    return view


def lanes(fmt, words, i):
    if fmt == R32F:
        return [words[i]]
    if fmt == RGBA32F:
        return words[4*i:4*i+4]
    bits = 10 if fmt == RGB10A2 else 8
    return [(words[i] >> (bits*c)) & ((1 << bits)-1) for c in range(4)]


def fp(word):
    return struct.unpack("=f", struct.pack("=I", word))[0]


def rank(word):
    return -(word & 0x7fffffff) if word >> 31 else word


def oracle(fmt, count, xs, ys, p, alpha):
    # Independent binary32 decoding, ordered rank and rounded compositing.
    d = {name: 0 for name, _ in Result._fields_}
    d.update(mode=p.mode, first_pixel=NONE, first_uncertain=NONE, first_channel=0xffffffff,
             worst_abs=NONE, worst_rel=NONE, worst_ulp=NONE, pixels=count)
    hard = False
    for i in range(count):
        a, b = lanes(fmt, xs, i), lanes(fmt, ys, i)
        d["different"] += a != b
        bad = uncertain = False
        for channel, (x, y) in enumerate(zip(a, b)):
            j = i*len(a)+channel
            u, v = (fp(x), fp(y)) if fmt >= R32F else (x, y)
            ok = x == y
            if math.isfinite(u) and math.isfinite(v):
                absolute = abs(u-v)
                scale = max(abs(u), abs(v))
                relative = absolute/scale if scale else 0.0
                ulps = abs(rank(x)-rank(y)) if fmt >= R32F else 0
                for key, diff in (("abs", absolute), ("rel", relative), ("ulp", ulps)):
                    if diff > d["max_" + key]:
                        d["max_" + key], d["worst_" + key] = diff, j
                if p.mode == VISUAL and channel < 3:
                    def display(c, opacity):
                        return (c*opacity + 127)//255 if alpha == 1 else c
                    gap = abs(display(x, a[3])-display(y, b[3]))
                    d["max_visual"] = max(d["max_visual"], gap)
                    ok = gap <= p.absolute
                elif p.mode in (NUMERIC, APPROXIMATE):
                    ok = absolute <= p.absolute + p.relative*scale or (p.max_ulp and ulps <= p.max_ulp)
            elif p.mode != EXACT:
                if math.isnan(u) and math.isnan(v):
                    uncertain = True
                    ok = True
                else:
                    ok = u == v
                    hard |= not ok
            if not ok:
                bad = True
                if d["first_pixel"] == NONE:
                    d.update(first_pixel=i, first_channel=channel, left_bits=x, right_bits=y)
        d["outside"] += bad
        d["uncertain"] += uncertain
        if uncertain and d["first_uncertain"] == NONE:
            d["first_uncertain"] = i
    if hard or d["outside"] > p.max_bad_pixels:
        d["status"] = DIFFERENT
    elif d["uncertain"]:
        d["status"] = INSUFFICIENT
    return d


def verify(fn, rounds):
    rng = random.Random(71299)
    totals = dict(comparisons=0, pixels=0, invalid=0, insufficient=0, different=0, match=0)

    def compare(fmt, xs, ys, p=None, width=None, alpha=1):
        n = len(xs)//(4 if fmt == RGBA32F else 1)
        width = width or n
        a = image(fmt, width, n//width, 3, xs, alpha, 0xffffffff)
        b = image(fmt, width, n//width, 1, ys, alpha, 0x77777777)
        expected = oracle(fmt, n, xs, ys, p or Policy(), a.alpha)
        out = Result()
        status = fn(a, b, p, out)
        actual = {k: getattr(out, k) for k, _ in Result._fields_}
        if status != expected["status"] or actual != expected:
            raise AssertionError((fmt, xs, ys, p.mode if p else None, actual, expected))
        totals["comparisons"] += 1
        totals["pixels"] += n
        totals[("match", "different", "insufficient")[status]] += 1
        return status

    def reject(a, b, policy, status, tags=0):
        r = Result()
        observed = fn(a, b, policy, r)
        if observed != status or r.status != status or r.tags != tags or r.pixels:
            raise AssertionError((observed, status, r.status, r.tags, tags, r.pixels))
        totals["invalid"] += 1

    # Exact representations, signed zeros, matching NaNs, infinities,
    # monotone ULP distance across zero, subnormals and opposite extremes.
    nan, inf, top = 0x7fc12345, 0x7f800000, 0x7f7fffff
    signed = [0, 0x80000000, 1, 0x80000001, top, top | 0x80000000]
    compare(R32F, signed, signed[::-1])
    compare(R32F, [0], [0x80000000], Policy(NUMERIC))
    compare(R32F, [0], [0x80000000])
    compare(R32F, [nan, 0x7f800001], [nan, 0x7fc00001])
    compare(R32F, [nan], [nan], Policy(NUMERIC))
    compare(R32F, [nan], [nan+1], Policy(APPROXIMATE))
    compare(R32F, [inf, 0], [inf, 0], Policy(NUMERIC))
    compare(R32F, [inf, 0], [inf | 0x80000000, 0], Policy(APPROXIMATE, 0, 0, 0, 1))
    compare(R32F, [nan, inf], [inf, inf], Policy(NUMERIC, 0xffffffff))
    compare(R32F, [1], [0x80000001], Policy(NUMERIC, 2))
    compare(R32F, [1], [0x80000001], Policy(NUMERIC, 1))
    compare(R32F, [top], [top | 0x80000000], Policy(NUMERIC, 0, 0, 2))
    compare(R32F, [0x3f800000], [0x3fc00000], Policy(NUMERIC, 0, .125, .25))
    compare(R32F, [0x3f800000], [0x3fc00000], Policy(NUMERIC, 0, .124, .25))
    compare(RGBA32F, [0, nan, 1, 0], [0, nan, 3, 0], Policy(NUMERIC))
    # Hidden straight RGB differs behind zero alpha. Visible comparisons
    # never excuse a changed alpha, even at the maximum color tolerance.
    compare(RGBA8, [0xff0000], [0x00ff00], Policy(VISUAL))
    compare(BGRA8, [0x40000100], [0x40000300], Policy(VISUAL))
    compare(BGRA8, [0x40000100], [0x40000300], Policy(VISUAL), alpha=2)
    compare(BGRA8, [0x40000100], [0x41000100], Policy(VISUAL, 0, 255))
    compare(RGBA8, [0, 0], [0x12345678, 0], Policy(APPROXIMATE, 0, 0, 0, 1))
    compare(RGBA8, [0, 0], [0x12345678, 1], Policy(APPROXIMATE, 0, 0, 0, 1))
    compare(RGB10A2, [0, 1023], [0xc0000000, 0])
    compare(YUVA8, [0xffffffff]*6, [0xffffffff]*6, width=2)

    # Refuse semantic changes even with a large tolerance. Reject impossible
    # dimensions and pointer wraparound before attempting any pixel loads.
    base = image(RGBA8, 2, 2, 2, [0]*4)
    for attr, value, tag in (("width", 3, 1), ("height", 3, 1), ("format", BGRA8, 2),
                             ("color", 2, 4), ("alpha", 2, 8), ("boundary", 4, 16)):
        other = View.from_buffer_copy(base)
        setattr(other, attr, value)
        other.data = None
        reject(base, other, Policy(APPROXIMATE, 0, 255, 2, 2), SEMANTICS, tag)
    for attr, tag in (("color", 4), ("alpha", 8), ("boundary", 16), ("format", 2)):
        invalid = View.from_buffer_copy(base)
        setattr(invalid, attr, 0)
        reject(invalid, invalid, None, SEMANTICS, tag)
    for attr, value in (("bytes", base.bytes - 1), ("stride", 1), ("data", None), ("data", NONE-1)):
        invalid = View.from_buffer_copy(base)
        setattr(invalid, attr, value)
        reject(invalid, base, None, RANGE)
    huge = View(1, NONE, 0xffffffff, 0xffffffff, 0xffffffff, RGBA32F, 1, 1, 1)
    reject(huge, huge, None, RANGE)
    empty = View(None, 0, 0, 2, 0, RGBA8, 1, 1, 1)
    reject(empty, empty, None, INSUFFICIENT)
    reject(None, base, None, ARGUMENT)
    if fn(base, base, None, None) != ARGUMENT:
        raise AssertionError("null output")
    for policy in (Policy(4), Policy(EXACT, 0, 1), Policy(NUMERIC, 1), Policy(NUMERIC, 0, math.nan),
                   Policy(NUMERIC, 0, -1), Policy(NUMERIC, 0, 0, math.inf), Policy(VISUAL, 0, 256),
                   Policy(VISUAL, 0, 0, .5), Policy(NUMERIC, 0, 0, 0, 1), Policy(APPROXIMATE, 0, 0, 0, 4)):
        reject(base, base, policy, POLICY)
    scalar = image(R32F, 1, 1, 0, [0])
    reject(scalar, scalar, Policy(VISUAL), POLICY)

    for fmt in range(RGBA8, RGBA32F+1):
        for _ in range(rounds):
            width, height = rng.randint(2, 10), rng.randint(2, 6)
            words = width * height * (4 if fmt == RGBA32F else 1)
            xs = [rng.getrandbits(32) for _ in range(words)]
            ys = [x ^ rng.choice((0, 0, 1, 3, 0x100, 0x1000000, rng.getrandbits(32))) for x in xs]
            alpha = rng.randint(1, 3)
            policies = [None, Policy(NUMERIC, 2 if fmt >= R32F else 0, .01, .002),
                        Policy(APPROXIMATE, 1 if fmt >= R32F else 0, 1, .001, width)]
            if fmt in (RGBA8, BGRA8):
                policies.append(Policy(VISUAL, 0, 2))
            for policy in policies:
                compare(fmt, xs, ys, policy, width, alpha)
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--backends", nargs="+", choices=["c", "llvm"], default=["c", "llvm"])
    parser.add_argument("--rounds", type=int, default=12)
    args = parser.parse_args()
    args.work_dir = args.work_dir.resolve()
    args.work_dir.mkdir(parents=True, exist_ok=True)
    (args.work_dir / "abi.c").write_text(abi_source(), encoding="utf-8")
    checks = {backend: verify(build(args, backend), args.rounds) for backend in args.backends}
    report = dict(status="passed", checks=checks, seed=71299, abi=1, hashes={
        name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
        for name in ("stdlib/gfx_equiv.aeth", "stdlib/equivalence.aeth", "runtime/graphics/gfx_equiv.h")})
    (args.work_dir / "equiv.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n",
                                              encoding="utf-8")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
