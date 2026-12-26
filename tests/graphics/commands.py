"""Independent AGC1 producer and CPU differential replay on C and LLVM."""
import argparse
import ctypes as ct
import json
import os
from pathlib import Path
import random
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from device_support import ROOT, Runner, options

(BIND, DESCRIPTOR, STATE, BARRIER, DISPATCH, SUBMIT, CLEAR, COPY,
 BEGIN, END, DRAW, QUERY, ATOMIC, EXTERNAL) = range(1, 15)
LOCAL, OPAQUE, PARAM = 1, 2, 4
MASK = 2**32-1
Word = ct.c_uint32
Record = Word*8


def load(path):
    lib = ct.CDLL(str(path))
    ptr = ct.c_void_p
    for name, returns, args in (
        ("replay", ct.c_int32, [ct.c_char_p, ct.c_uint64, Word, ct.POINTER(ptr)]),
        ("count", Word, [ptr]), ("submits", Word, [ptr]), ("drop", None, [ptr]),
        ("expand", ct.c_int32, [ptr, ptr, Word, ptr, Word]),
        ("origin", Word, [ptr, Word]), ("reason", Word, [ptr, Word]),
    ):
        fn = getattr(lib, "ag_cmd_" + name)
        fn.argtypes, fn.restype = args, returns
    return lib


def cmd(op, flags=0, a=0, b=0, c=0, d=0, e=0, f=0):
    return op, flags, a, b, c, d, e, f


def capture(records, params):
    return (struct.pack("<4s5I", b"AGC1", 24, 32, len(records), len(params), 0)
            + b"".join(struct.pack("<8I", *r) for r in records)
            + struct.pack(f"<{len(params)}I", *params))


def resolve(c, params):
    op, flags, a, b, x, d, e, f = c
    if flags == PARAM and op == STATE:
        return cmd(op, 0, a, params[b])
    if flags == PARAM and op == DISPATCH:
        return cmd(op, 0, params[a], b, x, d, e)
    return c


def random_stream(seed):
    rng = random.Random(seed)
    args = [rng.getrandbits(32) for _ in range(8)]
    index = lambda: rng.randrange(8)
    records = []
    for _ in range(3):
        records.extend([cmd(BIND, 0, 7)] * rng.randint(1, 4))
        records.append(cmd(DISPATCH, PARAM, index(), 0, 1, 2, 8))
        records.extend([cmd(BARRIER)] * rng.randrange(4))
        records.append(cmd(SUBMIT, LOCAL, 0))
    for _ in range(2):
        records.extend([cmd(BEGIN, LOCAL, 2, 8), cmd(BIND, 0, 3),
                        cmd(DRAW, 0, rng.randint(1, 9), 1), cmd(END, LOCAL, 2, 8)])
    records.append(cmd(SUBMIT, 0, 1))
    for _ in range(65):
        op = rng.choice([BIND, DESCRIPTOR, STATE, BARRIER, DISPATCH, CLEAR, COPY,
                         CLEAR, COPY, QUERY, ATOMIC, EXTERNAL, 0x800003FF])
        if op == BIND:
            record = cmd(op, 0, index())
        elif op in (STATE, DESCRIPTOR):
            record = cmd(op, rng.choice([0, PARAM]) if op == STATE else 0, index(), index())
        elif op == BARRIER:
            record = cmd(op, rng.choice([0, 0, OPAQUE]))
        elif op == DISPATCH:
            record = cmd(op, rng.choice([0, PARAM]), index(), index(), index(), index(), 8)
        elif op in (CLEAR, COPY):
            a, b = rng.sample(range(8), 2)
            record = cmd(op, rng.choice([0, LOCAL, LOCAL, OPAQUE]), a, b)
        else:
            record = cmd(op, rng.choice([0, OPAQUE, PARAM]), index(), index(), f=rng.getrandbits(32))
        records.extend([record] * rng.choice([1, 1, 2, 3]))
    return records + [cmd(SUBMIT, 0, 0)], args


def execute(records):
    """The observable state includes full query results and the external event log."""
    buffers = [[17*r+x for x in range(8)] for r in range(8)]
    events, state, descriptors = [], {}, {}
    pipeline = target = 0
    for record in records:
        op, flags, a, b, c, d, e, _ = record
        if flags & OPAQUE or op >= QUERY:
            events.append((record, tuple(buffers[a]), pipeline, dict(state), dict(descriptors)))
            # The external handler can perturb both hidden state and memory.
            buffers[a][b] ^= sum(record) & MASK
            pipeline = (pipeline + 19) & MASK
            state[a] = b
            descriptors[b] = a
        elif op == BIND:
            pipeline = a
        elif op == DESCRIPTOR:
            descriptors[a] = b
        elif op == STATE:
            state[a] = b
        elif op == CLEAR:
            buffers[a] = [b]*8
        elif op == COPY:
            buffers[b] = buffers[a][:]
        elif op == DISPATCH:
            bias = a + 17*pipeline + sum(state.values()) + sum(descriptors.values())
            buffers[d] = [(buffers[b][x] + 3*buffers[c][x] + bias) & MASK for x in range(e)]
        elif op == DRAW:
            buffers[target] = [(v + 5*pipeline + a*b) & MASK for v in buffers[target]]
        elif op in (SUBMIT, BEGIN, END):
            pipeline = 0
            state.clear()
            descriptors.clear()
            if op == BEGIN:
                target = a
            if not flags & LOCAL:
                events.append((record, tuple(map(tuple, buffers))))
        else:
            assert op == BARRIER
    return buffers, events


def replay(lib, raw, records, optimized):
    p = ct.c_void_p()
    status = lib.ag_cmd_replay(raw, len(raw), optimized, ct.byref(p))
    assert status == 0 and p.value, status
    try:
        size = lib.ag_cmd_count(p)
        dst = (Record*size)()
        assert lib.ag_cmd_expand(p, None, 0, dst, size) == 0
        output = list(map(tuple, dst))
        assert lib.ag_cmd_submits(p) == sum(c[0] == SUBMIT for c in output)
        origins = [lib.ag_cmd_origin(p, i) for i in range(size)]
        assert origins == sorted(set(origins)) and origins[-1] < len(records)
        for i, src in enumerate(records):
            if src[0] >= QUERY or src[1] & OPAQUE:
                assert output[origins.index(i)] == src
                if optimized:
                    assert lib.ag_cmd_reason(p, i) == 10
        return output
    finally:
        lib.ag_cmd_drop(p)


def run(lib, directory):
    stats = {"streams": 0, "commands": 0, "retained": 0, "events": 0, "submits": [0, 0]}
    for seed in range(128):
        records, params = random_stream(seed)
        raw = capture(records, params)
        if seed == 0:
            (directory / "scene.agc").write_bytes(raw)
            for offset in (0, 4, 8, 12, 16, 20):
                broken = raw[:offset] + b"\xff"*4 + raw[offset+4:]
                p = ct.c_void_p()
                assert lib.ag_cmd_replay(broken, len(raw), 1, ct.byref(p)) == -5 and not p.value
        expected = [resolve(c, params) for c in records]
        before = replay(lib, raw, records, 0)
        after = replay(lib, raw, records, 1)
        assert before == expected, seed
        reference = execute(expected)
        assert execute(after) == reference, seed
        stats["streams"] += 1
        stats["commands"] += len(before)
        stats["retained"] += len(after)
        stats["events"] += len(reference[1])
        for j, stream in enumerate((before, after)):
            stats["submits"][j] += sum(c[0] == SUBMIT for c in stream)
    assert stats["retained"] < stats["commands"] and stats["submits"][1] < stats["submits"][0]
    return stats


def main():
    p = argparse.ArgumentParser(description=__doc__)
    options(p)
    args = p.parse_args()
    t = Runner(args)
    cc = os.getenv("CC", "clang")
    reports = {}
    for backend in args.backends:
        obj = t.out / f"commands-{backend}.o"
        lib = t.out / f"commands-{backend}.so"
        abi = t.out / f"abi-{backend}"
        t.run([args.compiler, "build", "stdlib/gfx_commands.aeth", "--sysroot", ROOT, "--backend",
               backend, "-O2", "--emit-obj", "-o", obj])
        t.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", "runtime/graphics",
               "tests/graphics/commands.c", obj, "-o", abi])
        t.run([abi], needle="passed")
        demo = t.out / f"commands-example-{backend}"
        t.run([args.compiler, "build", "examples/graphics/commands.aeth", "--sysroot", ROOT,
               "--backend", backend, "-O2", "-o", demo])
        t.run([demo], needle="input=7 output=6 submits=1 block=17")
        t.run([cc, "-shared", obj, "-o", lib])
        reports[backend] = run(load(lib), t.out)
        print(backend, reports[backend])
    assert all(v == next(iter(reports.values())) for v in reports.values())
    (t.out / "commands.json").write_text(json.dumps(reports, indent=2)+"\n")


if __name__ == "__main__":
    main()
