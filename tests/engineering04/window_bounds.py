"""Check inferred difference bounds against small concrete machine-integer domains."""
from collections import Counter
from itertools import product
from operator import add, le, lt, sub
from random import Random


def compare():
    # verify.py puts the repository checker on sys.path.
    from kernel import Kernel, Zone, limits
    rng = Random(7011)
    counts = Counter()
    for t in (2, 3, 4, 5, 6, 7, 8, 9):
        lo, hi = limits(t)
        edges = [lo, lo+1, hi-1, hi, 0, 1, 4, 7, 8]
        if lo < 0:
            edges += [-1, -4, -8]
        for trial in range(160):
            kernel, zone = Kernel({}), Zone()
            atoms, domains = [], []
            for _ in range(3):
                x = rng.choice(edges)
                a, b = max(lo, x-rng.randrange(4)), min(hi, x+rng.randrange(4))
                atoms.append(zone.fresh({"t": t}, a, b))
                domains.append(range(a, b+1))
            rows = [list(row) for row in product(*domains)]

            def require(a, op, b):
                cmp = {60: lt, 259: le}[op]
                rows[:] = [r for r in rows if cmp(r[a], r[b])]
                possible = zone.refine(atoms[a], op, atoms[b])
                assert possible or not rows

            def calc(a, op, b):
                node = {"id": len(atoms), "t": t, "op": op}
                atoms.append(kernel.arithmetic(node, zone, atoms[a], atoms[b]))
                exact = kernel.checked and kernel.checked[-1]["id"] == node["id"]
                for r in rows:
                    value = {45: sub, 43: add}[op](r[a], r[b])
                    if exact:
                        lower, upper = kernel.checked[-1]["bounds"]
                        assert lo <= lower <= value <= upper <= hi
                        counts["nowrap"] += 1
                    r.append(lo + (value-lo) % (hi-lo+1))
                    for u, v in product(range(len(r)), repeat=2):
                        assert r[u]-r[v] <= zone.upper(atoms[u], atoms[v]), (t, trial, r, u, v)
                    for diff, end, start in zone.differences:
                        assert r[atoms.index(diff)] == r[atoms.index(end)] - r[atoms.index(start)]
                counts["transitions"] += len(rows)

            if trial % 2 == 0:
                require(0, 259, 1)
            if not rows:
                continue
            calc(1, 45, 0)
            if trial % 3 < 2:
                require(2, 60 if trial % 3 == 0 else 259, 3)
            if trial % 4 == 1:
                require(0, 259, 1)  # order becomes known after subtraction
            if not rows:
                continue
            calc(0, 43, 2)
            calc(2, 43, 0)
            calc(0, 43, 3)
            calc(4, 45, 3)
            calc(3, 43, 7)
            for _ in range(2):
                a, b = rng.choices(range(len(atoms)), k=2)
                calc(a, rng.choice([43, 45]), b)
            counts["feasible_chains"] += 1
    return dict(counts)
