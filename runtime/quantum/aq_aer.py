"""Qiskit + Aer CPU. Bit registers and matrix basis indices use q[0] as LSB."""

import re

import numpy as np
from qiskit import QuantumCircuit, qasm3
from qiskit_aer import AerSimulator
from qiskit_aer.noise import amplitude_damping_error, phase_damping_error
from portable import Failure, ROTATION, angle, checked, fields, integer, number, require, unitary


def engine(method):
    return AerSimulator(
        method=method,
        device="CPU",
        precision="double",
        max_parallel_threads=1,
        max_parallel_experiments=1,
        max_parallel_shots=1,
        max_memory_mb=256,
    )


def probe():
    require("CPU" in engine("statevector").available_devices(), "Aer CPU absent", 42)


def circuit(c):
    qc = QuantumCircuit(c["qubits"], c["bits"])

    def gate(g):
        op = g["op"]
        if op == "mz":
            qc.measure(g["q"][0], g["bit"])
        elif op in ROTATION:
            getattr(qc, op)(angle(g, c), *g["q"])
        else:
            getattr(qc, op)(*g["q"])

    for g in c["gates"]:
        if "when" in g:
            bit, value = g["when"]
            with qc.if_test((qc.clbits[bit], value)):
                gate(g)
        else:
            gate(g)
    return qc


def checked_run(backend, qc, shots=1, seed=1):
    result = backend.run(qc, shots=shots, seed_simulator=seed).result()
    require(
        result.success and result.results[0].metadata["device"] == "CPU", "Aer did not execute on CPU", 47
    )
    return result


def prepare(c):
    unitary(c)
    qc = circuit(c)
    qc.save_statevector()
    sim = engine("statevector")
    return lambda: np.asarray(checked_run(sim, qc).data(0)["statevector"])


def sample(c, shots, seed):
    qc = circuit(c)
    if not c["bits"]:
        qc.measure_all()
    bins = [0] * (1 << (c["bits"] or c["qubits"]))
    for key, value in checked_run(engine("statevector"), qc, shots, seed).get_counts().items():
        bins[int(key, 2)] += value
    return bins


def density(x, m):
    fields(x, ["extension", "program"], ["channels"])
    c = checked(x["program"], m)
    unitary(c)
    n = integer(c["qubits"], 1, 8, "density qubits")
    qc = circuit(c)
    channels = x.get("channels", [])
    require(type(channels) is list and len(channels) <= 128, "channel count")
    for item in channels:
        fields(item, ["name", "q", "probability"])
        p = number(item["probability"], "noise probability")
        require(0 <= p <= 1, "probability outside [0,1]")
        q = integer(item["q"], 0, n - 1, "channel wire")
        make = {"amplitude_damping": amplitude_damping_error, "phase_damping": phase_damping_error}
        require(item["name"] in make, "unsupported channel", 42)
        qc.append(make[item["name"]](p).to_instruction(), [q])
    qc.save_density_matrix()
    matrix = np.asarray(checked_run(engine("density_matrix"), qc).data(0)["density_matrix"], dtype="<c16")
    require(
        matrix.shape == (1 << n, 1 << n)
        and abs(np.trace(matrix) - 1) < 1e-9
        and np.max(np.abs(matrix - matrix.conj().T)) < 1e-9,
        "invalid density matrix",
        44,
    )
    return dict(kind="density", dtype="<c16", shape=list(matrix.shape)), matrix.tobytes(order="C")


# Validate a finite portable grammar before invoking the SDK importer.
# In particular, arbitrary includes, declarations, loops, expressions and
# composite operations are never passed through to the OpenQASM parser.
INDEX = r"(?:0|[1-9]\d{0,2})"
WIRE = rf"q\[{INDEX}\]"
REAL = r"-?\d{1,20}(?:\.\d{1,24})?(?:[eE][+-]?\d{1,3})?"
GATE = rf"(?:(?:h|x|y|z|s|sdg) {WIRE}|(?:rx|ry|rz)\({REAL}\) {WIRE}|(?:cx|cz|swap) {WIRE}, ?{WIRE});"


def parse(text, m):
    require(type(text) is str and text.isascii() and len(text) < 65536, "QASM size", 3)
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    require(
        lines[:2] == ["OPENQASM 3.0;", 'include "stdgates.inc";'] and len(lines) > 2,
        "expected OpenQASM 3.0 and stdgates.inc",
        42,
    )
    i = 2
    bitdecl = re.fullmatch(r"bit\[(\d{1,2})\] c;", lines[i])
    if bitdecl:
        integer(int(bitdecl[1]), 1, 16, "classical bits")
        i += 1
    decl = i < len(lines) and re.fullmatch(r"qubit\[(\d{1,2})\] q;", lines[i])
    require(decl, "one q register required", 42)
    integer(int(decl[1]), 1, m["max_qubits"], "qubits")
    i += 1
    while i < len(lines):
        l = lines[i]
        if re.fullmatch(rf"if \(!?c\[{INDEX}\]\) \{{", l):
            require(
                i + 2 < len(lines) and re.fullmatch(GATE, lines[i + 1]) and lines[i + 2] == "}",
                "conditional must contain a single gate",
                42,
            )
            i += 3
        else:
            require(
                re.fullmatch(GATE, l)
                or re.fullmatch(rf"reset {WIRE};", l)
                or re.fullmatch(rf"c\[{INDEX}\] = measure {WIRE};", l),
                f"unsupported OpenQASM statement {i + 1}",
                42,
            )
            i += 1
    try:
        qc = qasm3.loads(text)
    except Exception as error:
        raise Failure(1, f"OpenQASM import: {error}") from error
    gates = []
    for item in qc.data:
        op = item.operation
        wires = [qc.find_bit(w).index for w in item.qubits]
        g = {}
        if op.name == "if_else":
            test, value = op.condition
            g["when"] = [qc.find_bit(test).index, int(value)]
            rule = op.blocks[0]
            require(len(rule.data) == 1 and len(op.blocks) == 1, "unexpected nested blocks", 42)
            inner = rule.data[0]
            wires = [wires[rule.find_bit(w).index] for w in inner.qubits]
            op = inner.operation
        g.update(op="mz" if op.name == "measure" else op.name, q=wires)
        if op.name == "measure":
            g["bit"] = qc.find_bit(item.clbits[0]).index
        if op.name in ROTATION:
            g["angle"] = float(op.params[0])
        gates.append(g)
    return checked(dict(qubits=qc.num_qubits, bits=qc.num_clbits, gates=gates), m)


def extension(x, m):
    if x["extension"] == "aer.density.v1":
        return density(x, m)
    if "text" in x:
        fields(x, ["extension", "text"])
        c = parse(x["text"], m)
    else:
        fields(x, ["extension", "program"])
        c = checked(x["program"], m)
    require(not c["parameters"], "bind names explicitly before OpenQASM export", 42)
    text = qasm3.dumps(circuit(c), disable_constants=True)
    recovered = parse(text, m)
    require(recovered == c, "lossy OpenQASM round trip", 47)
    return dict(kind="qasm3", program=recovered), text.encode()
