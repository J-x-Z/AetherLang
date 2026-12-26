"""Check Aether detector records against Stim-generated circuits, using all ancillas."""
import json
import sys
from pathlib import Path

import stim


def fault_cases(code):
    family = {1: "repetition_code:memory", 2: "surface_code:rotated_memory_z",
              3: "surface_code:rotated_memory_x"}[code]
    generated = stim.Circuit.generated(family, distance=3, rounds=3).flattened()
    # Convert physical lattice coordinates to compact data and check indices.
    coords = generated.get_final_qubit_coordinates()
    if code == 1:
        data = [0, 2, 4]
        checks = [1, 3]
        detectors = [(int(t), (int(x) - 1) // 2) for x, t in generated.get_detector_coordinates().values()]
    else:
        by_pos = {tuple(xy): q for q, xy in coords.items()}
        data = [by_pos[(x, y)] for y in (1, 3, 5) for x in (1, 3, 5)]
        check_order = [(2, 2), (6, 2), (0, 4), (4, 4), (2, 0), (4, 2), (2, 4), (4, 6)]
        checks = [by_pos[k] for k in check_order]
        detectors = [(int(t), check_order.index((x, y))) for x, y, t in generated.get_detector_coordinates().values()]

    def trial(at, x, z, m):
        # Pauli errors have probability 1. Unlike bare X/Z gates, they are
        # excluded from the detector sampler's noiseless reference sample.
        program = stim.Circuit()
        r = 0
        first = True
        for op in generated:
            if op.name == "TICK" and first:
                first = False
                if r == at:
                    for i, q in enumerate(data):
                        if (x >> i) & 1:
                            program.append("X_ERROR", [q], 1.0)
                        if (z >> i) & 1:
                            program.append("Z_ERROR", [q], 1.0)
            if op.name == "MR":
                if r == at:
                    for i, ancilla in enumerate(checks):
                        if (m >> i) & 1:
                            program.append("X_ERROR", [ancilla], 1.0)
                first = True
                r += 1
            program.append(op)
        if r != 3:
            raise AssertionError(f"Unexpected Stim schedule for {family}")
        rows = program.compile_detector_sampler(seed=11).sample(shots=4, append_observables=True)
        if not (rows == rows[0]).all() or len(rows[0]) != len(detectors) + 1:
            raise AssertionError(f"Nondeterministic detectors for {family}")
        events = [0] * 4
        for value, (time, check) in zip(rows[0], detectors):
            events[time] |= int(value) << check
        return events, int(rows[0][-1])

    return trial


def main(path):
    compare = {code: fault_cases(code) for code in (1, 2, 3)}
    counts = [0, 0, 0]
    for line in Path(path).read_text().splitlines():
        row = list(map(int, line.split()))
        code, r, x, z, m = row[:5]
        actual = compare[code](r, x, z, m)
        expected = row[8:12], row[13]
        if actual != expected:
            raise AssertionError((row[:5], actual, expected))
        counts[code - 1] += 1
    if counts != [42, 114, 114]:
        raise AssertionError(counts)
    print(json.dumps(dict(stim=stim.__version__, detector_cases=counts, shots_per_case=4,
                          distance=3, rounds=3, logical_observables="matched")))


if __name__ == "__main__":
    main(sys.argv[1])
