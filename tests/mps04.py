#!/usr/bin/env python3
"""CPU-only MPS and open-system regression runner with independent FP64 oracles."""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import time

from quantum_reference import ALPHABET, BINARY, ROTATE, circuit, gate, simulate

ROOT = Path(__file__).resolve().parents[1]
TESTS = ["mps04/growth", "mps04/rollback", "mps04/routing", "mps04/tasks",
         "open04/dynamics", "open04/trajectory", "open04/lindblad"]
LEGACY = ["vqpu/" + name for name in ("mps", "density", "instrument", "products", "migration")]


def amplitudes(fields, length):
    assert len(fields) == length * 2
    result = [complex(float(a), float(b)) for a, b in zip(fields[::2], fields[1::2])]
    assert all(math.isfinite(abs(v)) for v in result)
    return result


def purity(state, layout, cut):
    """Tr(rho_A^2) from partial trace, independent of the Jacobi factorization."""
    a, b = layout[:cut], layout[cut:]
    if len(a) > len(b):
        a, b = b, a
    rows = [[0j] * (1 << len(b)) for _ in range(1 << len(a))]
    for index, z in enumerate(state):
        r = sum(((index >> q) & 1) << j for j, q in enumerate(a))
        c = sum(((index >> q) & 1) << j for j, q in enumerate(b))
        rows[r][c] = z
    return sum(abs(sum(u * v.conjugate() for u, v in zip(left, right))) ** 2
               for left in rows for right in rows)


def ising(state, layout):
    x = sum((z.conjugate() * state[i ^ (1 << q)]).real
            for q in layout for i, z in enumerate(state))
    zz = sum(abs(z) ** 2 * (-1 if ((i >> a) ^ (i >> b)) & 1 else 1)
             for a, b in zip(layout, layout[1:]) for i, z in enumerate(state))
    return 0.43 * x - 0.27 * zz


def check_routes(output):
    cases = []
    for line in output.splitlines():
        tag, *fields = line.split()
        if tag == "case":
            n, seed, cap = map(int, fields)
            gates, layout = [], list(range(n))
            initial = [1 + 0j] + [0j] * ((1 << n) - 1)
            reference = initial
            events = swaps = truncations = 0
            peak_l2 = peak_purity = peak_measurement_error = 0.0
        elif tag == "gate":
            kind, target, control = map(int, fields[:3])
            op = ALPHABET[kind - 1]
            pins = [control, target] if op in BINARY else [target]
            gates.append(gate(op, *pins, angle=float(fields[3]) if op in ROTATE else None))
            before, reference = reference, simulate(circuit(n, *gates))
            complete = False
        elif tag == "event":
            number, k, t, c, lt, lc, route, capacity, cut, bond = map(int, fields[:10])
            loss, measured = map(float, fields[10:12])
            scratch, staged, pool, rank = map(int, fields[12:16])
            sigma = list(map(float, fields[16:16 + rank]))
            bonds = list(map(int, fields[16 + rank:]))
            assert not complete and number == len(gates) - 1
            assert lt == layout[t] and lc == layout[c] and route in (0, 1)
            assert len(bonds) == n + 1 and bonds[0] == bonds[n] == 1
            assert 1 <= min(bonds) <= max(bonds) <= capacity and bonds[cut] == bond
            assert scratch == 160 * capacity**2 and pool >= staged >= scratch
            assert math.isfinite(measured) and measured >= 0 and 0 <= loss <= 1
            if route:
                assert k == 10 and abs(t - c) == 1
                layout[t], layout[c] = layout[c], layout[t]
                swaps += 1
            else:
                assert k == kind and lt == target and (op not in BINARY or lc == control)
                complete = True
            if k >= 8:
                assert abs(t - c) == 1 and cut == max(t, c)
                assert rank >= bond and sigma == sorted(sigma, reverse=True) and min(sigma) > 0
                total = sum(x*x for x in sigma)
                assert abs(total - 1) < 1e-11
                assert abs(sum(x*x for x in sigma[bond:]) / total - loss) < 1e-12
                truncations += int(rank > bond)
                # A route-only SWAP leaves the logical state unchanged.
                if not cap:
                    expected = purity(before if route else reference, layout, cut)
                    peak_purity = max(peak_purity, abs(expected - sum(x**4 for x in sigma)))
            else:
                assert cut == rank == loss == 0
            if not cap:
                assert measured < 1e-11 and loss == 0
            events += 1
        elif tag == "state":
            assert complete
            state = amplitudes(fields, 1 << n)
            assert abs(sum(abs(x)**2 for x in state) - 1) < 1e-11
            distance = math.sqrt(sum(abs(a - b)**2 for a, b in zip(state, reference)))
            peak_l2 = max(peak_l2, distance)
            peak_measurement_error = max(peak_measurement_error, abs(distance - measured))
            if rank:
                retained = sum(x*x for x in sigma[:bond])
                lhs = purity(state, layout, cut)
                rhs = sum(x**4 for x in sigma[:bond]) / retained**2
                peak_purity = max(peak_purity, abs(lhs - rhs))
        elif tag == "final":
            mpo, serial = map(float, fields[:2])
            assert list(map(int, fields[2:6])) == [48, events, swaps, truncations]
            assert len(gates) == 48 and swaps > 0 and list(map(int, fields[8:])) == layout
            assert peak_measurement_error < 1e-11 and peak_purity < 1e-11
            if cap:
                assert truncations > 0 and peak_l2 > 1e-3
            else:
                assert peak_l2 < 1e-11 and truncations == 0
            energy = ising(state, layout)
            assert abs(mpo - energy) < 1e-11 and abs(serial - energy) < 1e-11
            cases.append(dict(n=n, seed=seed, cap=cap, logical_gates=len(gates), events=events,
                              swaps=swaps, truncations=truncations, peak_l2=peak_l2,
                              measurement_error=peak_measurement_error, purity_error=peak_purity,
                              mpo_error=abs(mpo - energy)))
        else:
            raise ValueError(line)
    assert [(s["n"], s["cap"]) for s in cases] == [(4, 0), (5, 0), (7, 0), (8, 0), (8, 2)]
    return cases


# Independent two-qubit master-equation integration, using general complex
# matrix products rather than the closed-form element updates in Aether.
def product(a, b):
    return [sum(a[4*i+k] * b[4*k+j] for k in range(4)) for i in range(4) for j in range(4)]


def integrate(rho, duration, wire, omega, relax, phase, pair):
    def diagonal(entries):
        return [entries[i] if i == j else 0j for i in range(4) for j in range(4)]

    bit = 1 << wire
    z = [-1 if i & bit else 1 for i in range(4)]
    h = diagonal([omega * s / 2 for s in z])
    operators = [
        [math.sqrt(relax) if (j & bit and i == (j ^ bit)) else 0j
         for i in range(4) for j in range(4)],
        diagonal([math.sqrt(phase / 2) * s for s in z]),
        diagonal([math.sqrt(pair) * s for s in (1, -1, -1, 1)]),
    ]
    dissipators = []
    for op in operators:
        adj = [op[4*j+i].conjugate() for i in range(4) for j in range(4)]
        dissipators.append((op, adj, product(adj, op)))

    def derivative(x):
        dx = [-1j * (a-b) for a, b in zip(product(h, x), product(x, h))]
        for op, adj, gram in dissipators:
            jump = product(product(op, x), adj)
            dx = [a + b - (c+d)/2 for a, b, c, d in zip(dx, jump, product(gram, x), product(x, gram))]
        return dx

    def add(x, v, factor):
        return [a + b*factor for a, b in zip(x, v)]

    dt = duration / 128
    for _ in range(128):
        k1 = derivative(rho)
        k2 = derivative(add(rho, k1, dt/2))
        k3 = derivative(add(rho, k2, dt/2))
        k4 = derivative(add(rho, k3, dt))
        rho = [a + dt*(b + 2*c + 2*d + e)/6 for a, b, c, d, e in zip(rho, k1, k2, k3, k4)]
    return rho


def check_lindblad(output):
    v = simulate(circuit(2, gate("h", 0), gate("rx", 1, angle=0.63),
                         gate("cx", 0, 1), gate("rz", 1, angle=-0.21)))
    rho = [a*b.conjugate() for a in v for b in v]
    bins = [(0.3, 0, 1.3, 0.7, 0.5, 0.45), (0.5, 1, -0.8, 0.9, 0.3, 0.25),
            (0.2, 0, 0.6, 0.3, 0.1, 0.7)]
    lines = output.splitlines()
    assert len(lines) == len(bins)
    errors = []
    for i, params in enumerate(bins):
        tag, index, *values = lines[i].split()
        assert tag == "bin" and int(index) == i
        observed = amplitudes(values, 16)
        rho = integrate(rho, *params)
        error = max(abs(a-b) for a, b in zip(rho, observed))
        trace = abs(sum(observed[5*k] for k in range(4)) - 1)
        hermitian = max(abs(observed[4*a+b] - observed[4*b+a].conjugate())
                        for a in range(4) for b in range(4))
        assert error < 1e-11 and trace < 1e-12 and hermitian < 1e-12
        errors.append(dict(bin=i, rk4_error=error, trace_error=trace, hermitian_error=hermitian))
    return errors


def main():
    if not __debug__:
        raise SystemExit("Run without Python -O so differential checks are active")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--backends", choices=["llvm", "c"], nargs="+", default=["llvm", "c"])
    parser.add_argument("--legacy", action="store_true", help="also run five unchanged vQPU regressions")
    args = parser.parse_args()
    cc, work = args.compiler.resolve(), args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, TMPDIR=str(work))
    tests = TESTS + (LEGACY if args.legacy else [])
    records = []
    summary = dict(compiler=str(cc), compiler_sha256=hashlib.sha256(cc.read_bytes()).hexdigest(),
                   system=platform.platform(), machine=platform.machine(), records=records,
                   expected=len(tests) * len(args.backends), passed=0)
    report = work / "quantum04.json"
    for backend in args.backends:
        for name in tests:
            src = ROOT / "tests/regressions" / f"{name}.aeth"
            binary = work / f"{src.stem}-{backend}"
            cmd = list(map(str, [cc, "build", src, "--sysroot", ROOT, "--backend", backend,
                                 "-O2", "-o", binary]))
            record = dict(case=name, backend=backend, command=cmd, passed=False)
            records.append(record)
            try:
                for action, command in [("build", cmd), ("run", [str(binary)])]:
                    start = time.monotonic()
                    result = subprocess.run(command, cwd=work, env=env, timeout=180,
                                            text=True, capture_output=True)
                    log = work / f"{binary.name}.{action}.txt"
                    log.write_text(result.stdout + result.stderr)
                    record[action] = dict(seconds=time.monotonic()-start, exit=result.returncode,
                                          log=log.name, warnings=result.stderr.count("warning:"))
                    if result.returncode:
                        raise RuntimeError(f"{name}/{backend} {action} failed. See {log}")
                record["size"] = binary.stat().st_size
                if name == "mps04/routing":
                    record["independent"] = check_routes(result.stdout)
                elif name == "open04/lindblad":
                    record["independent"] = check_lindblad(result.stdout)
                else:
                    record["output"] = result.stdout.strip().splitlines()
                record["passed"] = True
                summary["passed"] += 1
                print(f"PASS {backend} {name}", flush=True)
            finally:
                report.write_text(json.dumps(summary, indent=2) + "\n")
    print(f"{summary['passed']}/{summary['expected']} passed. {report}")


if __name__ == "__main__":
    main()
