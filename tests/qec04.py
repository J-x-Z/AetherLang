"""Independent detector-space decoder and tests for qec.aeth. No SDK required."""
from collections import deque
from functools import lru_cache
import struct


def support(code):
    # Each group contains the row-major data indices of a parity check.
    if code == 1:
        return [(0, 1), (1, 2)], (2,)
    if code == 2:
        return [(0, 1, 3, 4), (2, 5), (3, 6), (4, 5, 7, 8)], (0, 1, 2)
    if code == 3:
        return [(0, 1), (1, 2, 4, 5), (3, 4, 6, 7), (7, 8)], (0, 3, 6)
    raise AssertionError("invalid experiment")


def parity(data, wires):
    return sum((data >> wire) & 1 for wire in wires) % 2


@lru_cache(maxsize=3)
def distances(code):
    # Independent exhaustive shortest paths in detector space for three
    # rounds. Each edge toggles the spacetime checks caused by a single
    # data or report fault and, for some data faults, the logical bit.
    groups, logical = support(code)
    width = len(groups)
    flag = 1 << (4 * width)
    columns = set()
    for r in range(3):
        for q in range(3 if code == 1 else 9):
            affected = sum(1 << (r * width + i) for i, group in enumerate(groups) if q in group)
            columns.add(affected | (flag if q in logical else 0))
        for i in range(width):
            columns.add((1 | (1 << width)) << (r * width + i))
    dist = bytearray([255]) * (flag * 2)
    dist[0] = 0
    queue = deque([0])
    while queue:
        node = queue.popleft()
        for col in columns:
            other = node ^ col
            if dist[other] == 255:
                dist[other] = dist[node] + 1
                queue.append(other)
    return dist, flag


def check_records(text):
    counts = [0, 0, 0]
    for line in text.splitlines():
        row = list(map(int, line.split()))
        code, _, _, _, _ = row[:5]
        syndromes = row[5:8]
        events = row[8:12]
        data, observed, flip, weight, tied = row[12:]
        groups, logical = support(code)
        width = len(groups)
        shift = 4 if code == 3 else 0
        mask = ((1 << width) - 1) << shift
        terminal = sum(parity(data, group) << (i + shift) for i, group in enumerate(groups))
        s, t, u = syndromes
        if events != [s & mask, s ^ t, t ^ u, (u & mask) ^ terminal] or observed != parity(data, logical):
            raise AssertionError(("record", row))
        key = sum(((e & mask) >> shift) << (r * width) for r, e in enumerate(events))
        dist, flag = distances(code)
        a, b = dist[key], dist[key | flag]
        if (flip, weight, tied) != (int(b < a), min(a, b), int(a == b)):
            raise AssertionError(("decode", row, a, b))
        counts[code - 1] += 1
    if counts != [42, 114, 114]:
        raise AssertionError(counts)
    return dict(cases=counts, decoder="exhaustive unit-cost detector graph",
                states=[len(distances(code)[0]) for code in (1, 2, 3)])


def check_adapter(text, provider):
    # Keep the existing 16-output-bit AQP1 limit. Project every stabilizer
    # through a reused ancilla and only retain known-basis checks plus L.
    rows = [list(map(int, line.split())) for line in text.splitlines()]
    results = []
    for code in (1, 2, 3):
        groups, logical = support(code)
        x_basis = code == 3
        anc = 3 if code == 1 else 9
        error_q = 1 if code == 1 else 4
        gates = []

        def add(op, *wires, **kw):
            gates.append(dict(op=op, q=list(wires), **kw))

        def check(wires, x, dest):
            if x:
                add("h", anc)
            for q in wires:
                add("cx", anc, q) if x else add("cx", q, anc)
            if x:
                add("h", anc)
            if dest is not None:
                add("mz", anc, bit=dest)
            add("reset", anc)

        if x_basis:
            for q in range(anc):
                add("h", q)
        bit = 0
        for r in range(3):
            if r == 1:
                add("z" if x_basis else "x", error_q)
            for kind in ([1] if code == 1 else [2, 3]):
                for group in support(kind)[0]:
                    check(group, kind == 3, bit if code == kind else None)
                    if code == kind:
                        bit += 1
        check(logical, x_basis, bit)
        info, _, payload = provider.extend("aether.measure.v1",
            program=dict(qubits=anc + 1, bits=bit + 1, gates=gates), shots=128, seed=731)
        bins = [v for v, in struct.iter_unpack("<Q", payload)]
        fault = [0, 0, 0]
        fault[int(x_basis)] = 1 << error_q
        record, = [row for row in rows if row[:5] == [code, 1, *fault]]
        width = len(groups)
        expected = sum(((s >> (4 if x_basis else 0)) & ((1 << width) - 1)) << (r * width)
                       for r, s in enumerate(record[5:8])) | (record[13] << bit)
        if not info["executed"] or sum(bins) != 128 or bins[expected] != 128:
            raise AssertionError((code, expected, info))
        results.append(dict(code=code, shots=128, bits=bit + 1, record=expected, sdk=info["sdk"]))
    return results
