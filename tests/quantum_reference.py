"""Independent, small FP64 oracle and canonical source generator for differential tests."""

import cmath
import math
import random

BINARY = ("cx", "cz", "swap")
ROTATE = ("rx", "ry", "rz")
SINGLE = ("h", "x", "y", "z")
ALPHABET = (*SINGLE, *ROTATE, *BINARY)
ROOT_HALF = math.sqrt(0.5)


def gate(op, *q, angle=None):
    data = dict(op=op, q=list(q))
    if angle is not None:
        data["angle"] = angle
    return data


def circuit(n, *gates):
    return dict(qubits=n, gates=list(gates))


def render(c):
    """Only permit canonical data in replays. Never evaluate a recorded command."""
    n = c["qubits"]
    if type(n) is not int or not 1 <= n <= 8 or len(c["gates"]) > 2048:
        raise ValueError("invalid replay dimensions")
    lines = ["fn kernel() {", f"    let q:QReg=qreg({n});", "    init(q);"]
    for g in c["gates"]:
        op, wires = g["op"], g["q"]
        if op not in ALPHABET or len(wires) != 1 + (op in BINARY):
            raise ValueError("invalid gate")
        if any(type(q) is not int or not 0 <= q < n for q in wires) or len(set(wires)) != len(wires):
            raise ValueError("invalid wires")
        args = [f"q[{q}]" for q in wires]
        if op in ROTATE:
            angle = g["angle"]
            if type(angle) not in (float, int) or not math.isfinite(angle) or abs(angle) > 100:
                raise ValueError("invalid angle")
            args.append(f"{angle:.20f}")
        lines.append(f"    {op}({','.join(args)});")
    return "\n".join([*lines, "    suspend();", "    reset(q);", "    qfree(q);", "}", ""])


def simulate(c):
    """Propagate each nonzero input column. Wire zero is the least significant bit."""
    width = 2 ** c["qubits"]
    state = [1 + 0j] + [0j] * (width - 1)
    for g in c["gates"]:
        op = g["op"]
        a = 1 << g["q"][0]
        b = 1 << g["q"][-1]
        half = g.get("angle", 0) / 2
        out = [0j] * width
        for i, value in enumerate(state):
            if not value:
                continue
            sign = -1 if i & a else 1
            if op == "cx":
                out[i ^ b if i & a else i] += value
            elif op == "cz":
                out[i] += -value if i & a and i & b else value
            elif op == "swap":
                out[i ^ a ^ b if bool(i & a) != bool(i & b) else i] += value
            elif op == "x":
                out[i ^ a] += value
            elif op == "y":
                out[i ^ a] += 1j * sign * value
            elif op == "z":
                out[i] += sign * value
            elif op == "h":
                out[i ^ a] += ROOT_HALF * value
                out[i] += ROOT_HALF * sign * value
            elif op == "rz":
                out[i] += cmath.exp(-1j * sign * half) * value
            elif op in ("rx", "ry"):
                out[i] += math.cos(half) * value
                out[i ^ a] += (-1j if op == "rx" else sign) * math.sin(half) * value
            else:
                raise ValueError(op)
        state = out
    if abs(sum(abs(z) ** 2 for z in state) - 1) > 1e-11:
        raise ArithmeticError("reference norm")
    return state


def phase_error(expected, observed):
    if len(observed) != len(expected) or not all(map(cmath.isfinite, observed)):
        raise ValueError("invalid complex array")
    overlap = sum(z.conjugate() * w for z, w in zip(expected, observed))
    phase = overlap / abs(overlap) if abs(overlap) > 1e-15 else 1
    delta = [abs(z * phase - w) for z, w in zip(expected, observed)]
    k = max(range(len(delta)), key=delta.__getitem__)
    return dict(
        maximum=delta[k],
        l2=math.hypot(*delta),
        norm_error=abs(sum(abs(w) ** 2 for w in observed) - 1),
        basis=k,
        expected=pair(expected[k] * phase),
        actual=pair(observed[k]),
        phase=pair(phase),
    )


def density_error(expected, observed):
    n = len(expected)
    if len(observed) != n * n or not all(map(cmath.isfinite, observed)):
        raise ValueError("invalid density matrix")
    rho = [a * b.conjugate() for a in expected for b in expected]
    delta = [abs(x - y) for x, y in zip(rho, observed)]
    k = max(range(n * n), key=delta.__getitem__)
    # Trace distance for two pure states. The Hilbert-Schmidt residual avoids
    # subtracting the fidelity from one near equality. Also assert trace and
    # purity, so that this identity is used only for the unitary workload.
    trace = sum(observed[i * (n + 1)] for i in range(n))
    return dict(
        maximum=delta[k],
        basis=divmod(k, n),
        expected=pair(rho[k]),
        actual=pair(observed[k]),
        pure_distance=math.hypot(*delta) * ROOT_HALF,
        trace_error=abs(trace - 1),
        purity_error=abs(sum(abs(z) ** 2 for z in observed) - 1),
        hermiticity=max(
            abs(observed[i * n + j] - observed[j * n + i].conjugate()) for i in range(n) for j in range(n)
        ),
    )


def pair(x):
    return [x.real, x.imag]


def random_circuit(rng, n, depth, clifford=False, adjacent=False):
    ops = (*SINGLE, *(() if clifford else ROTATE), *(BINARY if n > 1 else ()))
    gates = []
    for _ in range(depth):
        op = rng.choice(ops)
        a = rng.randrange(n)
        if op in BINARY:
            choices = [i for i in range(n) if i != a and (not adjacent or abs(i - a) == 1)]
            gates.append(gate(op, a, rng.choice(choices)))
        elif op in ROTATE:
            gates.append(gate(op, a, angle=round(rng.uniform(-math.tau, math.tau), 12)))
        else:
            gates.append(gate(op, a))
    return circuit(n, *gates)


def fixtures(seed, cases, depth, width):
    yield (
        "order",
        circuit(3, gate("x", 0), gate("h", 1), gate("cx", 1, 2), gate("cz", 0, 2)),
        {1: ROOT_HALF, 7: -ROOT_HALF},
    )
    yield "bell", circuit(2, gate("h", 0), gate("cx", 0, 1)), {0: ROOT_HALF, 3: ROOT_HALF}
    yield (
        "ghz",
        circuit(6, gate("h", 5), *(gate("cx", i, i - 1) for i in range(5, 0, -1))),
        {0: ROOT_HALF, 63: ROOT_HALF},
    )
    # CP(theta) up to global phase, on a superposition with four occupied basis states.
    t = 1.123
    yield (
        "controlled_phase",
        circuit(
            2,
            gate("h", 0),
            gate("h", 1),
            gate("rz", 0, angle=t / 2),
            gate("rz", 1, angle=t / 2),
            gate("cx", 0, 1),
            gate("rz", 1, angle=-t / 2),
            gate("cx", 0, 1),
        ),
        {0: 0.5, 1: 0.5, 2: 0.5, 3: 0.5 * cmath.exp(1j * t)},
    )
    yield (
        "interference",
        circuit(1, gate("h", 0), gate("rz", 0, angle=1.0e-11), gate("h", 0)),
        {0: 1, 1: -5e-12j},
    )
    yield (
        "phase_y",
        circuit(3, gate("y", 1), gate("h", 0), gate("cz", 1, 0), gate("swap", 2, 1)),
        {4: 1j * ROOT_HALF, 5: -1j * ROOT_HALF},
    )
    rng = random.Random(seed)
    for i in range(cases):
        yield f"random-{i}", random_circuit(rng, rng.randint(1, width), depth, i % 3 == 0, i % 2 == 0), None


def minimize(c, fails):
    """Delta debug while preserving the same engine and failure category."""

    def cut(c):
        ops = c["gates"]
        size = len(ops)
        while size:
            for i in range(0, len(ops), size):
                candidate = circuit(c["qubits"], *ops[:i], *ops[i + size :])
                if fails(candidate):
                    ops = candidate["gates"]
                    size = min(size, len(ops))
                    break
            else:
                size //= 2
        return circuit(c["qubits"], *ops)

    c = cut(c)
    for i, g in enumerate(c["gates"]):
        if "angle" in g:
            for a in [0, 1, -1]:
                if a == g["angle"]:
                    break
                trial = c["gates"].copy()
                trial[i] = dict(g, angle=a)
                candidate = circuit(c["qubits"], *trial)
                if fails(candidate):
                    c = candidate
                    break
    used = sorted({q for g in c["gates"] for q in g["q"]})
    if len(used) < c["qubits"]:
        candidate = circuit(
            max(1, len(used)), *(dict(g, q=[used.index(q) for q in g["q"]]) for g in c["gates"])
        )
        if fails(candidate):
            c = candidate
    return cut(c)
