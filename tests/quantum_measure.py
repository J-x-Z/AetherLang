"""Measurements shared by the differential runner and an isolated CUDA-Q child."""

import ctypes as ct
import json
import math
import struct
import subprocess
import sys
import time
from pathlib import Path
from statistics import median

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime/quantum"))
from portable import GATE, OPERATIONS
from quantum_plugins import bins, bound, state
from quantum_reference import circuit, gate


def pack_gates(c):
    return [
        (OPERATIONS.index(g["op"]), g["q"][-1], g["q"][0] if len(g["q"]) == 2 else 0, g.get("angle", 0))
        for g in c["gates"]
    ]


def sample_error(want, blob, shots, comparisons):
    counts = bins(blob)
    if len(counts) != len(want) or sum(counts) != shots:
        raise ValueError("invalid histogram")
    # Predeclared family, no per-engine majority rule.
    alpha = 1.0e-6
    bound = math.sqrt(math.log(2 * comparisons / alpha) / (2 * shots))
    probabilities = [abs(a) ** 2 for a in want]
    delta = [abs(k / shots - p) for k, p in zip(counts, probabilities)]
    j = max(range(len(delta)), key=delta.__getitem__)
    return dict(
        basis=j,
        maximum=delta[j],
        expected=probabilities[j],
        actual=counts[j] / shots,
        total_variation=sum(delta) / 2,
        shots=shots,
        family_bins=comparisons,
        alpha=alpha,
        tolerance=bound,
        counts=counts,
    )


def checked_extensions(tools, backend, workers):
    """Compare independent SDK and native implementations against formulas."""
    result = {}

    def native(name):
        exe = tools.out / f"native-{name}-{backend}"
        tools.build(f"tests/regressions/vqpu/{name}.aeth", exe, backend, link=False)
        return tools.run([exe]).splitlines()

    if "aer" in workers:
        native_data = {
            l.split()[0]: list(map(float, l.split()[1:]))
            for l in native("density")
            if l.startswith(("phase ", "amplitude "))
        }
        for channel, diag in [("phase", 0.5), ("amplitude", 0.625)]:
            info, m, data = workers["aer"].extend(
                "aer.density.v1",
                program=circuit(1, gate("h", 0)),
                channels=[dict(name=channel + "_damping", q=0, probability=0.25)],
            )
            if m["shape"] != [2, 2] or not info["executed"]:
                raise AssertionError(m)
            off = math.sqrt(0.75) / 2
            values = state(data)
            metrics = {}
            for label, expected in [
                ("native", native_data[channel]),
                ("analytic", [diag, off, off, 1 - diag]),
            ]:
                d = [y - x for x, y in zip(expected, values, strict=True)]
                # Both are Hermitian. Half the sum of absolute eigenvalues
                # remains correct when the traces differ slightly.
                half = (d[0].real + d[3].real) / 2
                spread = math.hypot((d[0].real - d[3].real) / 2, abs(d[1]))
                metrics[label] = dict(maximum=max(map(abs, d)), trace_distance=max(abs(half), spread))
                if not all(v < 1e-11 for v in metrics[label].values()):
                    raise AssertionError(metrics)
            result[channel] = metrics
    if "pennylane" in workers:
        rows = [l.split() for l in native("transform") if l.startswith("gradient ")]
        batch = [dict(p0=x, p1=y) for x, y in [(0.43, -0.85), (-0.32, 1.22), (0.0, 0.1)]]
        info, m, data = workers["pennylane"].extend(
            "pennylane.gradient.v1", program=bound, wire=0, batch=batch
        )
        if m["parameters"] != ["p0", "p1"] or m["shape"] != [3, 5] or len(rows) != 6 or not info["executed"]:
            raise AssertionError((m, rows))
        metrics = []
        for j, (x, row) in enumerate(zip(batch, struct.iter_unpack("<5d", data), strict=True)):
            for i in range(2):
                target = -math.sin(2 * x["p0"]) if i == 0 else 0
                prefix, slot, val, adj, shift, finite = rows[2 * j + i]
                if (
                    int(slot) != i
                    or not max(abs(row[0] - float(val)), abs(row[0] - math.cos(x["p0"]) ** 2)) < 1.0e-11
                ):
                    raise AssertionError((row, val))
                diffs = {}
                for name, value in [
                    ("native_adjoint", float(adj)),
                    ("native_shift", float(shift)),
                    ("native_central", float(finite)),
                    ("pennylane_shift", row[1 + i]),
                    ("pennylane_adjoint", row[3 + i]),
                ]:
                    err = abs(value - target)
                    if not err < (1.0e-7 if name == "native_central" else 1.0e-11):
                        raise AssertionError((j, i, name, value, target))
                    diffs[name] = dict(
                        value=value, absolute=err, relative=err / abs(target) if target else None
                    )
                metrics.append(dict(batch=j, slot=i, target=target, errors=diffs))
        result["gradient"] = metrics
    return result


def timings(meta, elapsed, sent, received):
    times = meta["warm_ns"]
    residual = (
        elapsed
        - meta.get("load_ns", 0)
        - meta["prepare_ns"]
        - meta["first_ns"]
        - sum(times)
        - meta.get("pack_ns", 0)
    )
    return dict(
        meta, wall_ns=elapsed, outer_ns=residual, median_ns=median(times), sent=sent, received=received
    )


def native_output(stdout, blob, elapsed, repeats, command):
    meta = {}
    times = []
    for line in stdout.splitlines():
        tag, *parts = line.split()
        if tag == "run":
            times.append(int(parts[0]))
            meta["charged_peak"] = int(parts[1])
        elif tag == "device":
            meta.update(
                dict(
                    zip(
                        ["backend", "submits", "passes", "syncs", "upload_bytes", "download_bytes"],
                        map(int, parts[:6]),
                        strict=True,
                    )
                )
            )
            meta["device"] = " ".join(parts[6:])
        elif tag == "prepare":
            meta["prepare_ns"] = int(parts[0])
        elif tag == "write":
            meta["pack_ns"] = int(parts[0])
            if int(parts[1]) != len(blob):
                raise AssertionError("truncated native output")
        elif tag == "rss":
            meta.update(maxrss=int(parts[0]), wait_ns=int(parts[1]))
    if len(times) != 1 + repeats or not meta.get("maxrss"):
        raise AssertionError(stdout)
    device = "backend" in meta
    if device and (meta["syncs"] != len(times) or meta["submits"] != len(times) or not meta["device"]):
        raise AssertionError((command, meta))
    meta.update(first_ns=times[0], warm_ns=times[1:])
    if repeats:
        meta = timings(meta, elapsed, Path(command[1]).stat().st_size, len(blob))
    fmt = "<ff" if device else "<dd"
    return [complex(*p) for p in struct.iter_unpack(fmt, blob)], meta


def benchmark_worker(p, c, repeats):
    info, meta, data = p.extend("aether.benchmark.v1", program=c, repeats=repeats)
    if not info["executed"] or len(meta["warm_ns"]) != repeats:
        raise AssertionError(info)
    return state(data), timings(meta, info["elapsed_ns"], info["sent"], info["received"])


def benchmark_bridge(p, c, repeats, env):
    # Compare cold AQP1 calls elsewhere. For per-call timing inside a loaded
    # bridge, keep the SDK and all C++ global state entirely in a test child.
    data = json.dumps(c).encode()
    start = time.perf_counter_ns()
    result = subprocess.run(
        [sys.executable, "-B", __file__, p.plugin, str(repeats)],
        input=data,
        capture_output=True,
        env=env,
        timeout=150,
        check=True,
    )
    elapsed = time.perf_counter_ns() - start
    header, blob = result.stdout.split(b"\n", 1)
    meta = json.loads(header)
    return state(blob), timings(meta, elapsed, len(data), len(result.stdout))


def bridge_child(lib, reps):
    import resource

    c = json.load(sys.stdin)
    n = c["qubits"]
    start = time.perf_counter_ns()
    entry = ct.CDLL(lib).aether_cudaq_state
    entry.argtypes = [
        ct.c_uint32,
        ct.c_void_p,
        ct.c_uint64,
        ct.c_void_p,
        ct.c_uint64,
        ct.c_char_p,
        ct.c_uint64,
        ct.POINTER(ct.c_int32),
    ]
    entry.restype = ct.c_int32
    loaded = time.perf_counter_ns()
    gates = pack_gates(c)
    raw = ct.create_string_buffer(b"".join(GATE.pack(op, a, b, 0, angle) for op, a, b, angle in gates))
    out = ct.create_string_buffer(16 * (1 << n))
    err = ct.create_string_buffer(512)
    gpu = ct.c_int32(-1)
    prepared = time.perf_counter_ns()
    times = []
    for _ in range(reps + 1):
        at = time.perf_counter_ns()
        status = entry(n, raw, len(gates), out, 1 << n, err, len(err), ct.byref(gpu))
        times.append(time.perf_counter_ns() - at)
        if status or gpu.value != 0:
            raise RuntimeError((status, err.value, gpu.value))
    pack = time.perf_counter_ns()
    data = out.raw
    packed = time.perf_counter_ns() - pack
    meta = dict(
        load_ns=loaded - start,
        prepare_ns=prepared - loaded,
        first_ns=times[0],
        warm_ns=times[1:],
        pack_ns=packed,
        maxrss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024),
    )
    sys.stdout.buffer.write(json.dumps(meta).encode() + b"\n" + data)


if __name__ == "__main__":
    bridge_child(sys.argv[1], int(sys.argv[2]))
