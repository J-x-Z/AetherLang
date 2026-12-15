"""Direct Stim. A measured bit maps to its record index, independent of wire."""

import stim
from portable import checked, fields, histogram, integer, number, require, shot_count, unitary


def probe():
    stim.TableauSimulator()


def circuit(c):
    prog = stim.Circuit()
    order = [0] * c["bits"]
    mapping = {"mz": "M", "sdg": "S_DAG", "reset": "R"}
    for g in c["gates"]:
        if g["op"] == "mz":
            order[g["bit"]] = prog.num_measurements
        prog.append(mapping.get(g["op"], g["op"].upper()), g["q"])
    return prog, order


def sample(c, shots, seed):
    prog, order = circuit(c)
    if not order:
        order = list(range(c["qubits"]))
        prog.append("M", order)
    values = prog.compile_sampler(seed=seed).sample(shots=shots)
    return histogram(values[:, order], len(order))


def extension(x, m):
    if x["extension"] == "stim.tableau.v1":
        fields(x, ["extension", "program"])
        c = checked(x["program"], m)
        unitary(c)
        sim = stim.TableauSimulator()
        sim.set_num_qubits(c["qubits"])
        sim.do_circuit(circuit(c)[0])
        return dict(kind="stabilizers", rows=[str(p) for p in sim.canonical_stabilizers()]), b""
    fields(x, ["extension", "shots", "probability"], ["seed", "wire"])
    p = number(x["probability"], "probability")
    require(0 <= p <= 1, "invalid noise")
    shots = shot_count(x["shots"], m)
    seed = integer(x.get("seed", 1), 0, 2**31 - 1, "seed")
    wire = integer(x.get("wire", 1), 0, 2, "wire")
    # Three repetition-code data qubits. Measure adjacent Z parities
    # twice. The two detectors report *changes* across the rounds.
    prog = stim.Circuit()
    prog.append("R", [0, 1, 2])
    prog.append("MZZ", [0, 1, 1, 2])
    prog.append("X_ERROR", [wire], p)
    prog.append("MZZ", [0, 1, 1, 2])
    for offset in (-2, -1):
        prog.append("DETECTOR", [stim.target_rec(offset - 2), stim.target_rec(offset)])
    flags = prog.compile_detector_sampler(seed=seed).sample(shots=shots)
    require(flags.shape == (shots, 2), "detector result shape", 44)
    return dict(kind="detectors", dtype="u1", shape=[shots, 2], records=prog.num_measurements), flags.astype(
        "u1"
    ).tobytes()
