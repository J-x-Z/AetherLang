"""Cirq reference. Preserve operation order with one explicit moment per gate."""

import cirq
import numpy as np
import sympy
from portable import ROTATION, angle, checked, fields, histogram, pure, require, unitary


def probe():
    cirq.Simulator(dtype=np.complex128)


def circuit(c):
    q = list(cirq.LineQubit.range(c["qubits"]))
    simple = dict(
        h=cirq.H,
        x=cirq.X,
        y=cirq.Y,
        z=cirq.Z,
        s=cirq.S,
        sdg=cirq.S**-1,
        cx=cirq.CNOT,
        cz=cirq.CZ,
        swap=cirq.SWAP,
        reset=cirq.reset,
    )
    rotations = dict(rx=cirq.rx, ry=cirq.ry, rz=cirq.rz)
    moments = []
    for g in c["gates"]:
        op = g["op"]
        wires = [q[i] for i in g["q"]]
        if op in ROTATION:
            arg = sympy.Symbol(g["angle"]) if type(g["angle"]) is str else angle(g, c)
            operation = rotations[op](arg)(*wires)
        elif op == "mz":
            operation = cirq.measure(*wires, key=f"b{g['bit']}")
        else:
            operation = simple[op](*wires)
        moments.append(cirq.Moment([operation]))
    return cirq.Circuit(moments), q, cirq.ParamResolver(c["parameters"])


def prepare(c):
    unitary(c)
    prog, q, params = circuit(c)
    sim = cirq.Simulator(dtype=np.complex128)
    return lambda: sim.simulate(prog, param_resolver=params, qubit_order=q[::-1]).final_state_vector


def sample(c, shots, seed):
    prog, q, params = circuit(c)
    if not c["bits"]:
        prog.append(cirq.measure(*q, key="terminal"))
    result = cirq.Simulator(dtype=np.complex128, seed=seed).run(
        prog, param_resolver=params, repetitions=shots
    )
    width = c["bits"] or len(q)
    rows = (
        np.column_stack([result.measurements[f"b{i}"][:, 0] for i in range(width)])
        if c["bits"]
        else result.measurements["terminal"]
    )
    return histogram(rows, width)


def extension(x, m):
    fields(x, ["extension", "program"])
    c = checked(x["program"], m)
    unitary(c)
    prog, q, params = circuit(c)
    sim = cirq.Simulator(dtype=np.complex128)
    if x["extension"] == "cirq.stim.v1":
        import stimcirq

        require(all(g["op"] not in ROTATION for g in c["gates"]), "requires Clifford gates", 42)
        stim = stimcirq.cirq_circuit_to_stim_circuit(
            prog, qubit_to_index_dict={v: i for i, v in enumerate(q)}
        )
        replay = stimcirq.stim_circuit_to_cirq_circuit(stim)
        before = sim.simulate(prog, qubit_order=q[::-1]).final_state_vector
        after = sim.simulate(replay, qubit_order=q[::-1]).final_state_vector
        require(
            cirq.linalg.allclose_up_to_global_phase(before, after, atol=1e-12, rtol=0),
            "Cirq to Stim mismatch",
            47,
        )
        return dict(kind="clifford-roundtrip", stim=str(stim)), pure(after, len(q))
    require(len(prog) > 0 and (len(prog) << len(q)) <= 524288, "moment trace size", 3)
    states = bytearray()
    for step in sim.simulate_moment_steps(prog, param_resolver=params, qubit_order=q[::-1]):
        states.extend(pure(step.state_vector(), len(q)))
    require(len(states) == len(prog) * (16 << len(q)), "moment count mismatch", 44)
    return dict(kind="steps", dtype="<c16", shape=[len(prog), 1 << len(q)]), bytes(states)
