"""One explicitly selected, version-locked local engine. No SDK in the parent."""

import importlib
import importlib.metadata
import math
import os
from pathlib import Path
import resource
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from portable import (
    HERE,
    REQUEST,
    REPLY,
    MAGIC,
    MAX_INPUT,
    MAX_OUTPUT,
    GATE,
    checked,
    strict_json,
    as_frame,
    features,
    gate_mask,
    require,
    integer,
    fields,
    decode_gates,
    pure,
    counts,
    shot_count,
    program_n,
    unitary,
)


def load(path, target):
    # The manifest selects a bundled adapter, never a module supplied in a request.
    require(path.is_absolute() and path.is_file(), "worker manifest absent", 40)
    m = strict_json(path.read_bytes())
    require(
        m.get("abi") == 1 and m["name"] in ("aer", "cirq", "stim", "qdk", "pennylane"),
        "unknown adapter version",
        41,
    )
    require(
        m == strict_json((HERE / "plugins" / (m["name"] + ".json")).read_bytes()),
        "manifest differs from installed worker",
        41,
    )
    require(target in (0, m["id"]), "requested engine or device unavailable", 42)
    for line in (HERE / "locks" / (m["name"] + ".lock")).read_text().splitlines():
        name, version = line.split("==")
        actual = importlib.metadata.version(name)
        require(actual == version, f"{name} {actual}, expected {version}", 41)
    mod = importlib.import_module("aq_" + m["name"])
    mod.probe()
    return m, mod


def run_extension(x, m, mod, loaded_ns):
    name = x.get("extension") if isinstance(x, dict) else None
    require(isinstance(name, str), "namespaced extension required")
    if name == "aether.benchmark.v1":
        fields(x, ["extension", "program", "repeats"])
        require("fp64_state" in m["features"], "no pure state benchmark", 42)
        reps = integer(x["repeats"], 1, 100, "repeats")
        c = checked(x["program"], m)
        unitary(c)
        require((1 << c["qubits"]) * max(1, len(c["gates"])) * reps <= 250_000_000, "benchmark work limit", 3)
        start = time.perf_counter_ns()
        run = mod.prepare(c)
        built = time.perf_counter_ns() - start
        samples = []
        for _ in range(reps + 1):
            start = time.perf_counter_ns()
            values = run()
            samples.append(time.perf_counter_ns() - start)
        start = time.perf_counter_ns()
        data = pure(values, c["qubits"])
        copy = time.perf_counter_ns() - start
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return as_frame(
            dict(
                kind="pure",
                dtype="<c16",
                shape=[1 << c["qubits"]],
                load_ns=loaded_ns,
                prepare_ns=built,
                first_ns=samples[0],
                warm_ns=samples[1:],
                pack_ns=copy,
                maxrss=peak * (1 if sys.platform == "darwin" else 1024),
            ),
            data,
        )
    require(name in m["extensions"], f"unsupported extension {name}", 42)
    if name == "aether.measure.v1":
        fields(x, ["extension", "program", "shots"], ["seed"])
        program = checked(x["program"], m)
        n = program["bits"] or program["qubits"]
        shots = shot_count(x["shots"], m)
        seed = integer(x.get("seed", 1), 0, (1 << 31) - 1, "seed")
        bins = mod.sample(program, shots, seed)
        return as_frame(dict(kind="counts", dtype="<u8", shape=[1 << n], shots=shots), counts(bins, n, shots))
    info, payload = mod.extension(x, m)
    return as_frame(info, payload)


def main():
    # Vendor imports and diagnostics cannot corrupt the output stream.
    sink = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    os.environ["QISKIT_PARALLEL"] = "FALSE"
    os.environ["OMP_NUM_THREADS"] = os.environ["OPENBLAS_NUM_THREADS"] = "1"
    os.environ["RAYON_NUM_THREADS"] = "1"
    status = executed = placement = entries = serial = 0
    info = (0,) * 8 + (b"", b"")
    diagnostic = payload = b""
    try:
        data = sys.stdin.buffer.read(REQUEST.size)
        require(len(data) == REQUEST.size, "truncated request", 43)
        magic, version, size, op, n, shots, target, reserved, num, noise, limit, serial = REQUEST.unpack(data)
        require(
            (magic, version, size) == (MAGIC, 1, 64) and not reserved and serial and op <= 3,
            "invalid provider header",
            43,
        )
        require(math.isfinite(noise) and noise == 0, "use a typed channel extension", 42)
        if op == 0:
            require(n == shots == num == limit == 0, "invalid query", 43)
        elif op in (1, 2):
            require(
                1 <= n <= 16 and num <= 65536 and limit == 1 << n and (op == 1) == (shots == 0),
                "invalid circuit length or shots",
                43,
            )
        else:
            require(
                n == shots == 0 and 2 <= num <= MAX_INPUT and 16 <= limit <= MAX_OUTPUT,
                "invalid extension size",
                43,
            )
        size = num if op == 3 else GATE.size * num
        data = sys.stdin.buffer.read(size + 1)
        require(len(data) == size, "unexpected message length", 43)
        start = time.perf_counter_ns()
        m, mod = load(Path(sys.argv[1]), target)
        elapsed = time.perf_counter_ns() - start
        info = (
            1,
            96,
            m["id"],
            features(m),
            gate_mask(m),
            m["max_qubits"],
            m["max_shots"],
            0,
            m["sdk"].encode(),
            m["engine"].encode(),
        )
        if op in (1, 2):
            program_n(n, m)
            c = decode_gates(data, n, m)
            if op == 1:
                require("fp64_state" in m["features"], "state unavailable", 42)
                executed = 1
                payload = pure(mod.prepare(c)(), n)
                placement = 1
            else:
                require("shots" in m["features"], "shots unavailable", 42)
                shot_count(shots, m)
                executed = 1
                payload = counts(mod.sample(c, shots, serial & 0x7FFFFFFF), n, shots)
            entries = limit
        elif op == 3:
            x = strict_json(data)
            payload = run_extension(x, m, mod, elapsed)
            require(len(payload) <= limit, "extension response exceeds budget", 3)
            entries = len(payload)
            executed = 1
    except Exception as exc:
        status = getattr(exc, "status", 40 if isinstance(exc, ImportError) else 45)
        diagnostic = f"{type(exc).__name__}: {exc}".encode("utf8", "replace")[:255]
        entries, payload = 0, b""
    sink.write(
        REPLY.pack(MAGIC, 1, REPLY.size, status, executed, placement, entries, serial, *info, diagnostic)
    )
    sink.write(payload)
    sink.close()


if __name__ == "__main__":
    main()
