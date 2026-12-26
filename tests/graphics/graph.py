"""Validate the frame graph ABI and compare plans against a byte-level oracle."""
import argparse
import ctypes as ct
import json
import os
from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from device_support import ROOT, Runner, options

READ, WRITE, PARTIAL = 1, 2, 4
RAW, WAR, WAW, EXPLICIT, QUEUE, EFFECT, SERIAL = 1, 2, 4, 8, 16, 32, 64
NO_ALIAS, MEMORY, POWER, LATENCY = 2, 4, 8, 16
UNUSED, NO_OFFSET = 2**32-1, 2**64-1


def load(path):
    lib = ct.CDLL(str(path))
    ptr, u, b, status = ct.c_void_p, ct.c_uint32, ct.c_uint64, ct.c_int32
    for name, result, args in (
        ("graph_new", ptr, [u, u, u]), ("graph_resource", status, [ptr, u, u, b, u]),
        ("graph_view", status, [ptr, u, b, b, u]), ("graph_pass", status, [ptr, u, u, u, b]),
        ("graph_use", status, [ptr, u, u, u]), ("graph_edge", status, [ptr, u, u]),
        ("graph_compile", ptr, [ptr, u, b]), ("graph_error", status, [ptr]),
        ("graph_drop", None, [ptr]), ("plan_drop", None, [ptr]),
        ("plan_count", u, [ptr]), ("plan_bytes", b, [ptr]),
        ("plan_dependency", u, [ptr, u, u]), ("plan_wait", u, [ptr, u, u]),
        ("plan_offset", b, [ptr, u]), ("plan_pass", u, [ptr, u]),
        ("plan_wave", u, [ptr, u]), ("plan_first", u, [ptr, u]), ("plan_last", u, [ptr, u]),
    ):
        fn = getattr(lib, "ag_" + name)
        fn.argtypes, fn.restype = args, result
    return lib


def generate(lib, g, rng):
    """Roots, overlapping views, dead stores, readers and explicit dependencies."""
    roots, views, passes, explicit = {}, {}, {}, set()
    for index in range(rng.randrange(4, 10)):
        size, align = 8*rng.randrange(1, 8), 1 << rng.randrange(6)
        flags = [1, 4, 2, 0][index] if index < 4 else rng.choice([0, 0, 0, 8, 1])
        r = lib.ag_graph_resource(g, 1, flags, size, align)
        assert r > 0
        roots[r] = (size, align, flags)
        views[r] = (r, 0, size)
        for _ in range(rng.randrange(1, 4)):
            start = rng.randrange(size)
            end = rng.randrange(start+1, size+1)
            v = lib.ag_graph_view(g, r, start, end-start, 0)
            assert v > 0
            views[v] = (r, start, end)

    def add(uses, effect=False):
        queue = rng.randrange(4)
        p = lib.ag_graph_pass(g, rng.choice([1, 2, 3, 4]), queue, 2*effect, len(passes))
        assert p > 0
        modes = {}
        for v, mode in uses:
            assert lib.ag_graph_use(g, p, v, mode) == 0
            r, start, end = views[v]
            for byte in range(start, end):
                key = r, byte
                modes[key] = modes.get(key, 0) | mode
        passes[p] = queue, effect, modes

    for r, (_, _, flags) in roots.items():
        if not (flags & 5):
            add([(r, WRITE)])
    for _ in range(rng.randrange(6, 23)):
        uses = [(rng.choice(list(views)), READ) for _ in range(rng.randrange(4))]
        uses.append((rng.choice(list(views)), rng.choice([WRITE, WRITE, READ | WRITE, WRITE | PARTIAL])))
        add(uses, rng.random() < .12)
    for _ in range(rng.randrange(6)):
        a, b = sorted(rng.sample(list(passes), 2))
        assert lib.ag_graph_edge(g, a, b) == 0
        explicit.add((a, b))
    return roots, passes, explicit


def reuse_graph(lib, g, rng):
    """Short buffer chains share a queue or cross a real dependency edge."""
    roots, passes, explicit = {}, {}, set()
    for i in range(7):
        size, align = rng.choice([32, 64, 128]), 1 << rng.randrange(7)
        resource = lib.ag_graph_resource(g, 1, 0, size, align)
        out = lib.ag_graph_resource(g, 1, 2, size, align)
        assert resource > 0 and out > 0
        roots[resource], roots[out] = (size, align, 0), (size, align, 2)
        q = rng.randrange(3)
        a = lib.ag_graph_pass(g, 2, q, 0, i)
        b = lib.ag_graph_pass(g, 2, q, 0, i)
        assert a > 0 and b > 0
        assert lib.ag_graph_use(g, a, resource, WRITE) == 0
        assert lib.ag_graph_use(g, b, resource, READ) == 0
        assert lib.ag_graph_use(g, b, out, WRITE) == 0
        passes[a] = q, False, {(resource, x): WRITE for x in range(size)}
        modes = {(resource, x): READ for x in range(size)}
        modes.update({(out, x): WRITE for x in range(size)})
        passes[b] = q, False, modes
        if i and rng.random() < .45:
            assert lib.ag_graph_edge(g, a-1, a) == 0
            explicit.add((a-1, a))
    return roots, passes, explicit


def hazards(passes, explicit, active):
    """Independent oracle on individual bytes, in declaration order."""
    edges = {(a, b): EXPLICIT for a, b in explicit if a in active and b in active}
    writers, readers = {}, {}

    def add(a, b, reason):
        edges[a, b] = edges.get((a, b), 0) | reason

    for p, (_, _, modes) in passes.items():
        if p not in active:
            continue
        for key, mode in modes.items():
            if key in writers:
                if mode & (READ | PARTIAL):
                    add(writers[key], p, RAW)
                if mode & WRITE:
                    add(writers[key], p, WAW)
            if mode & WRITE:
                writers[key] = p
                for reader in readers.pop(key, ()):
                    add(reader, p, WAR)
            elif mode & READ:
                readers.setdefault(key, set()).add(p)
    return edges, writers


def live_set(roots, passes, explicit):
    edges, writers = hazards(passes, explicit, passes)
    live = {p for p, (_, effect, _) in passes.items() if effect}
    live |= {p for (r, _), p in writers.items() if roots[r][2] & 7}
    while True:
        more = {a for (a, b), flags in edges.items() if b in live and flags & (RAW | EXPLICIT)}
        if more <= live:
            return live
        live |= more


def verify_order(lib, plan, passes, explicit, live, policy):
    order = [lib.ag_plan_pass(plan, i) for i in range(lib.ag_plan_count(plan))]
    assert set(order) == live and len(order) == len(live)
    edges, _ = hazards(passes, explicit, live)
    for a in live:
        for b in live:
            if a < b and (passes[a][1] or passes[b][1]):
                edges[a, b] = edges.get((a, b), 0) | EFFECT
    previous = {}
    for i, p in enumerate(order):
        q = passes[p][0]
        if q in previous:
            a = previous[q]
            edges[a, p] = edges.get((a, p), 0) | QUEUE
        if i and policy & (MEMORY | POWER):
            edges[order[i-1], p] = edges.get((order[i-1], p), 0) | SERIAL
        previous[q] = p
    wave = {p: lib.ag_plan_wave(plan, i) for i, p in enumerate(order)}
    for a in passes:
        for b in passes:
            flags = lib.ag_plan_dependency(plan, a, b)
            assert flags == edges.get((a, b), 0), (a, b, flags, edges.get((a, b)))
            if flags:
                assert order.index(a) < order.index(b) and wave[a] < wave[b]
                assert lib.ag_plan_wait(plan, a, b) == (1 if passes[a][0] == passes[b][0] else 3)
    ancestors = {p: set() for p in order}
    for p in order:
        for a, b in edges:
            if b == p:
                ancestors[b].update(ancestors[a] | {a})
    return order, ancestors


def execute(roots, passes, order, offsets, size):
    """Run a deterministic operation directly over the chosen physical offsets."""
    scratch = memoryview(bytearray([0xac])*size)
    memory = {}
    for r, (n, _, _) in roots.items():
        if r in offsets:
            memory[r] = scratch[offsets[r]:offsets[r]+n]
        else:
            memory[r] = bytearray((r*19+i) % 256 for i in range(n))
    for p in order:
        modes = passes[p][2]
        value = p*17 + sum(memory[r][x] for (r, x), m in modes.items() if m & (READ | PARTIAL))
        for (r, x), mode in modes.items():
            if mode & WRITE:
                memory[r][x] = (value + 3*r + 7*x) % 256
    return {r: bytes(memory[r]) for r, (_, _, flags) in roots.items() if flags & 7}


def verify_memory(lib, plan, roots, passes, order, ancestors, policy):
    size = lib.ag_plan_bytes(plan)
    offsets, uses = {}, {}
    overlaps = 0
    for r, (n, align, flags) in roots.items():
        users = [p for p in order if any(root == r for root, _ in passes[p][2])]
        assert lib.ag_plan_first(plan, r) == (order.index(users[0]) if users else UNUSED)
        assert lib.ag_plan_last(plan, r) == (order.index(users[-1]) if users else UNUSED)
        base = lib.ag_plan_offset(plan, r)
        if not users or flags & 7:
            assert base == NO_OFFSET
            continue
        assert base % align == 0 and base+n <= size
        for other, old in offsets.items():
            if base+n > old and old+roots[other][0] > base:
                overlaps += 1
                assert not policy & NO_ALIAS and flags == roots[other][2] == 0
                # Every touch on one resource must precede every touch on the other.
                assert (all(a in ancestors[b] for a in users for b in uses[other]) or
                        all(b in ancestors[a] for a in users for b in uses[other]))
        offsets[r], uses[r] = base, users
    assert execute(roots, passes, passes, {}, 0) == execute(roots, passes, order, offsets, size)
    return overlaps


def randomized(lib):
    stats = dict(cases=0, passes=0, live=0, aliases=0)
    for seed in range(160):
        rng = random.Random(seed)
        g = lib.ag_graph_new(48, 48, 128)
        assert g
        plan = None
        try:
            make = generate if seed < 120 else reuse_graph
            roots, passes, explicit = make(lib, g, rng)
            policy = [0, NO_ALIAS, MEMORY, POWER, LATENCY][seed % 5]
            plan = lib.ag_graph_compile(g, policy, 0)
            assert plan, lib.ag_graph_error(g)
            live = live_set(roots, passes, explicit)
            order, ancestors = verify_order(lib, plan, passes, explicit, live, policy)
            stats["aliases"] += verify_memory(lib, plan, roots, passes, order, ancestors, policy)
            stats["cases"] += 1
            stats["passes"] += len(passes)
            stats["live"] += len(order)
        except Exception as error:
            raise AssertionError(f"seed {seed} failed: {error}") from error
        finally:
            lib.ag_plan_drop(plan)
            lib.ag_graph_drop(g)
    assert stats["aliases"] and stats["live"] < stats["passes"]
    return stats


def main():
    p = argparse.ArgumentParser(description=__doc__)
    options(p)
    args = p.parse_args()
    t = Runner(args)
    cc = os.getenv("CC", "clang")
    reports = {}
    for backend in args.backends:
        obj = t.out / f"graph-{backend}.o"
        dll = t.out / f"graph-{backend}.so"
        example = t.out / f"windows-{backend}"
        abi = t.out / f"abi-{backend}"
        common = ["--sysroot", ROOT, "--backend", backend, "-O2"]
        t.run([args.compiler, "build", "stdlib/gfx_graph.aeth", *common, "--emit-obj", "-o", obj])
        t.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", "runtime/graphics",
               "tests/graphics/graph.c", obj, "-o", abi])
        t.run([abi], needle="passed")
        t.run([args.compiler, "build", "examples/graphics/graph.aeth", *common, "-o", example])
        text = t.run([example], needle="live=3 groups=3 bytes=16384")
        assert text.count("wave=1") == text.count("wait=3") == 2
        t.run([cc, "-shared", obj, "-o", dll])
        reports[backend] = randomized(load(dll))
        print(backend, reports[backend])
    assert all(v == next(iter(reports.values())) for v in reports.values())
    (t.out / "graph.json").write_text(json.dumps(reports, indent=2) + "\n")


if __name__ == "__main__":
    main()
