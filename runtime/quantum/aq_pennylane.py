"""PennyLane default.qubit. The QNode parameter vector is shared across gates."""

import numpy as np
import pennylane as qml
from pennylane import numpy as pnp
from portable import ROTATION, checked, fields, histogram, integer, number, require, unitary


def probe():
    qml.device("default.qubit", wires=1)


def node(c, mode, seed=1, shots=0, method=None, wire=0):
    n = c["qubits"]
    device = qml.device("default.qubit", wires=list(reversed(range(n))), seed=seed)
    names = sorted(c["parameters"])
    operations = dict(
        h=qml.Hadamard,
        x=qml.PauliX,
        y=qml.PauliY,
        z=qml.PauliZ,
        s=qml.S,
        sdg=qml.adjoint(qml.S),
        rx=qml.RX,
        ry=qml.RY,
        rz=qml.RZ,
        cx=qml.CNOT,
        cz=qml.CZ,
        swap=qml.SWAP,
    )

    @qml.qnode(device, interface="autograd", diff_method=method)
    def run(parameters):
        for g in c["gates"]:
            op = g["op"]
            if op in ROTATION:
                a = g["angle"]
                operations[op](parameters[names.index(a)] if type(a) is str else a, wires=g["q"])
            else:
                operations[op](wires=g["q"])
        if mode == "sample":
            return qml.sample(wires=list(range(n)))
        if mode == "expect":
            return qml.expval(qml.PauliZ(wire))
        return qml.state()

    return qml.set_shots(run, shots=shots) if shots else run


def values(c):
    return pnp.array([c["parameters"][key] for key in sorted(c["parameters"])], requires_grad=False)


def prepare(c):
    unitary(c)
    run = node(c, "state")
    p = values(c)
    return lambda: run(p)


def sample(c, shots, seed):
    rows = node(c, "sample", seed, shots)(values(c))
    return histogram(np.asarray(rows).reshape(shots, c["qubits"]), c["qubits"])


def extension(x, m):
    fields(x, ["extension", "program", "wire"], ["batch"])
    c = checked(x["program"], m)
    unitary(c)
    names = sorted(c["parameters"])
    require(1 <= len(names) <= 32, "expected 1-32 named parameters")
    batch = x.get("batch", [c["parameters"]])
    require(isinstance(batch, list) and 1 <= len(batch) <= 64, "batch size")
    require(len(c["gates"]) * len(batch) * (1 << c["qubits"]) <= 4_000_000, "gradient work limit", 3)
    wire = integer(x["wire"], 0, c["qubits"] - 1, "observable")
    shift = node(c, "expect", method="parameter-shift", wire=wire)
    adj = node(c, "expect", method="adjoint", wire=wire)
    rows = []
    for item in batch:
        fields(item, names)
        params = pnp.array([number(item[k]) for k in names], requires_grad=True)
        s = qml.grad(shift)(params)
        a = qml.grad(adj)(params)
        rows.append([float(shift(params)), *s, *a])
    out = np.asarray(rows, dtype="<f8")
    require(out.shape == (len(batch), 1 + 2 * len(names)) and np.isfinite(out).all(), "invalid gradient", 44)
    return dict(
        kind="gradient",
        dtype="<f8",
        parameters=names,
        shape=list(out.shape),
        columns=["expectation", "parameter-shift", "adjoint"],
    ), out.tobytes()
