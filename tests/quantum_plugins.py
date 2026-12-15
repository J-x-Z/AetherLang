"""Real offline worker contract tests. Never install packages in a test."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import threading
import traceback

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime/quantum"))
from client import NAMES, installed, Provider
from portable import Failure, MAGIC, REPLY


def deny(status, func, *args, **kwargs):
    try:
        func(*args, **kwargs)
    except Failure as e:
        assert e.status == status, (e.status, str(e), status)
    else:
        raise AssertionError("request should have been rejected")


def state(blob):
    return [complex(*pair) for pair in struct.iter_unpack("<dd", blob)]


def bins(blob):
    return [v for (v,) in struct.iter_unpack("<Q", blob)]


def residual(got, want):
    assert len(got) == len(want)
    phase = sum(x * y.conjugate() for x, y in zip(got, want))
    assert abs(phase) > 0.99999999
    phase /= abs(phase)
    err = max(abs(x - phase * y) for x, y in zip(got, want))
    assert err < 1e-11, err
    return err


def fair(hist, allowed, shots):
    assert sum(hist) == shots and all(not x or i in allowed for i, x in enumerate(hist))
    # Two-sided Hoeffding bound. Across at most 64 bins, FWER <= 1e-6.
    for i in allowed:
        assert abs(hist[i] / shots - 1 / len(allowed)) <= math.sqrt(math.log(128e6) / (2 * shots)), hist


def g(op, *wires, **kw):
    return dict(op=op, q=list(wires), **kw)


def program(n, *gates, **kw):
    return dict(qubits=n, gates=list(gates), **kw)


bell = program(3, g("x", 0), g("h", 1), g("cx", 1, 2), g("cz", 0, 2))
bound = program(
    2,
    g("ry", 0, angle="p0"),
    g("rx", 1, angle="p1"),
    g("cx", 0, 1),
    g("ry", 0, angle="p0"),
    parameters={"p0": 0.43, "p1": -0.85},
)
feedback = program(
    2,
    g("h", 0),
    g("mz", 0, bit=1),
    g("reset", 0),
    g("x", 1, when=[1, 0]),
    g("mz", 1, bit=0),
    g("mz", 0, bit=2),
    bits=3,
)
readout = program(2, g("x", 0), g("mz", 0, bit=1), g("reset", 0), g("mz", 0, bit=0), bits=2)
sqrt = math.sqrt(0.5)
answer = [0, sqrt, 0, 0, 0, 0, 0, -sqrt]
gates = [(2, 0, 0, 0), (1, 1, 0, 0), (8, 2, 1, 0), (9, 2, 0, 0)]
shots = 4096


def check(name, p, work):
    info, _ = p.call()
    assert info["loaded"] and not info["executed"] and info["target"] == p.target
    assert "gpu" not in info["features"] and "import_state" not in info["features"]
    rec = {"probe": info}
    if name != "stim":
        status, data = p.call(op=1, n=3, gates=gates)
        assert status["placement"] == 1
        rec["pure_error"] = residual(state(data), answer)
    else:
        deny(42, p.call, op=1, n=3, gates=gates)
    rec["shots"] = bins(p.call(op=2, n=3, gates=gates, shots=shots, serial=501)[1])
    fair(rec["shots"], [1, 7], shots)
    deny(42, replace(p, target=2).call, op=1, n=1)
    deny(42, p.extend, "unknown.operation.v1")
    if name != "pennylane":
        result = bins(p.extend("aether.measure.v1", program=readout, shots=128)[2])
        assert result == [0, 0, 128, 0], result
    if name in ("aer", "qdk"):
        result = bins(p.extend("aether.measure.v1", program=feedback, shots=shots, seed=29)[2])
        fair(result, [1, 2], shots)
        rec["feedback"] = result
    if name == "aer":
        for i, c in enumerate(
            [feedback, program(3, g("ry", 1, angle=-0.1234), g("cx", 1, 2), g("swap", 2, 0))]
        ):
            _, meta, text = p.extend("aer.qasm3.v1", program=c)
            (work / f"roundtrip-{i}.qasm").write_bytes(text)
            _, back, _ = p.extend("aer.qasm3.v1", text=text.decode())
            assert back == meta and back["program"]["gates"] == c["gates"]
        deny(42, p.extend, "aer.qasm3.v1", text='OPENQASM 3.0;\ninclude "custom.inc";\nqubit[2] q;')
        deny(42, p.extend, "aer.qasm3.v1", program=bound)
        for channel, diagonal, off in [
            ("amplitude_damping", 0.625, math.sqrt(0.75) / 2),
            ("phase_damping", 0.5, math.sqrt(0.75) / 2),
        ]:
            _, meta, data = p.extend(
                "aer.density.v1",
                program=program(1, g("h", 0)),
                channels=[dict(name=channel, q=0, probability=0.25)],
            )
            assert meta["kind"] == "density" and meta["shape"] == [2, 2]
            diff = [x - y for x, y in zip(state(data), [diagonal, off, off, 1 - diagonal])]
            # Trace distance of two Hermitian trace-one 2x2 matrices.
            distance = math.hypot(abs(diff[0]), abs(diff[1]))
            rec[channel] = dict(maximum=max(map(abs, diff)), trace_distance=distance)
            assert distance < 1e-12 and max(map(abs, diff)) < 1e-12
    elif name == "cirq":
        c = program(
            3, g("x", 0), g("ry", 1, angle="p0"), g("cx", 1, 2), g("cz", 0, 2), parameters={"p0": 0.7}
        )
        _, m, data = p.extend("cirq.steps.v1", program=c)
        assert m["shape"] == [4, 8]
        a, b = math.cos(0.35), math.sin(0.35)
        for i, values in enumerate([{1: 1}, {1: a, 3: b}, {1: a, 7: b}, {1: a, 7: -b}]):
            residual(state(data)[i * 8 : i * 8 + 8], [values.get(j, 0) for j in range(8)])
        _, meta, data = p.extend("cirq.stim.v1", program=bell)
        rec["translation"] = meta["stim"]
        residual(state(data), answer)
        deny(42, p.extend, "cirq.stim.v1", program=bound)
        deny(42, p.extend, "cirq.steps.v1", program=feedback)
    elif name == "stim":
        deny(42, p.call, op=2, n=2, gates=[(7, 0, 0, math.pi / 4)], shots=10)
        deny(42, p.extend, "stim.tableau.v1", program=program(1, g("t", 0)))
        _, m, _ = p.extend("stim.tableau.v1", program=bell)
        assert set(m["rows"]) == {"-Z__", "-_XX", "+_ZZ"}
        _, m, data = p.extend("stim.detectors.v1", shots=shots, probability=0.25, wire=1, seed=42)
        assert m["records"] == 4 and len(data) == 2 * shots and data[::2] == data[1::2]
        assert abs(sum(data[::2]) / shots - 0.25) < math.sqrt(math.log(128e6) / (2 * shots))
        rec["syndrome"] = sum(data[::2])
    elif name == "qdk":
        _, m, data = p.extend("qdk.qir.v1", program=bound)
        assert m["verified"] and m["version"][0] == 1 and b"__quantum__qis__cx__body" in data
        (work / "base.ll").write_bytes(data)
        (work / "base.qs").write_text(m["qsharp"])
        deny(42, p.extend, "qdk.qir.v1", program=feedback)
        deny(42, p.extend, "qdk.functor.v1", program=readout, adjoint=True, controlled=True)
        # Rz then Ry in the body. Its adjoint applies Ry(-a) then Rz(-b).
        # The phase on the controlled half is observable.
        _, m, data = p.extend(
            "qdk.functor.v1",
            program=program(1, g("rz", 0, angle=0.6), g("ry", 0, angle=0.8)),
            adjoint=True,
            controlled=True,
        )
        a = complex(math.cos(0.3), math.sin(0.3))
        rec["controlled_error"] = residual(
            state(data), [sqrt, 0, sqrt * math.cos(0.4) * a, -sqrt * math.sin(0.4) * a.conjugate()]
        )
    elif name == "pennylane":
        deny(42, p.extend, "pennylane.gradient.v1", program=feedback, wire=0)
        batch = [dict(p0=t, p1=u) for t, u in [(0.43, -0.85), (-0.32, 1.22), (0.0, 0.1)]]
        _, m, b = p.extend("pennylane.gradient.v1", program=bound, wire=0, batch=batch)
        assert m["shape"] == [3, 5] and m["parameters"] == ["p0", "p1"]
        rows = list(struct.iter_unpack("<5d", b))
        # The RX-prepared target has zero X expectation, so Z on the
        # control after its second Ry is cos(theta)^2.
        for row, params in zip(rows, batch):
            t = params["p0"]
            assert (
                max(
                    abs(x - y)
                    for x, y in zip(row, [math.cos(t) ** 2, -math.sin(2 * t), 0, -math.sin(2 * t), 0])
                )
                < 1e-11
            )
        rec["gradient"] = rows
    return rec


def malformed_replies(work, run, probe, cross, image, sample, detectors):
    # A local fixture supplies complete, correctly sized AQP1 success
    # headers. Both readers must reject the payload before handing it on.
    frame = work / "bad-response.aqp"
    cat = Path("/bin/cat")
    host = Provider(cat, frame, 0)
    total = 0

    def reject(status, op, payload=b"", target=1, cap=1, placement=0, qubits=3, max_shots=4096, seq=1):
        nonlocal total
        client = host
        params = {}
        if op == 0:
            cli = [probe, cat, frame]
        elif op == 1:
            cli = [cross, cat, frame, image]
            params = dict(n=3, gates=gates)
        elif op == 2:
            cli = [sample, cat, frame, "stim"]
            client = replace(host, target=3)
            params = dict(n=3, gates=gates, shots=4096)
        else:
            cli = [detectors, cat, frame]
            client = replace(host, target=7)
            params = dict(extension={"extension": "stim.detectors.v1"})
        num = len(payload) // (1, 16, 8, 1)[op]
        frame.write_bytes(
            REPLY.pack(
                MAGIC,
                1,
                REPLY.size,
                0,
                int(op != 0),
                placement,
                num,
                seq,
                1,
                96,
                target,
                cap,
                0x7FE,
                qubits,
                max_shots,
                0,
                b"test",
                b"fixture",
                b"",
            )
            + payload
        )
        deny(status, client.call, op=op, **params)
        assert f"status={status} " in run(*cli, status=1 if op == 0 else status)
        total += 1

    for fault in (dict(placement=1), dict(qubits=0), dict(qubits=25), dict(target=0), dict(seq=2)):
        reject(43, 0, **fault)
    for amplitude in (0.0, 2.0, float("nan"), float("inf")):
        reject(44, 1, struct.pack("<d", amplitude) + bytes(120), placement=1)
    reject(47, 1, struct.pack("<d", 1.0) + bytes(120), placement=2)
    reject(43, 1, bytes(128), placement=1, qubits=2)
    bins = struct.pack("<Q", 4096) + bytes(56)
    for fault in (dict(placement=2), dict(max_shots=10)):
        reject(43, 2, bins, target=3, cap=8, **fault)
    reject(43, 2, bins, target=3, cap=1)
    reject(43, 2, bins, target=4, cap=8 | 32)
    for n in (4095, 4097, (1 << 64) - 1):
        reject(44, 2, struct.pack("<Q", n) + bytes(56), target=3, cap=8)
    for payload in (bytes(16), struct.pack("<4sIII", b"AQX1", 1, 2, 3) + b"{}"):
        reject(43, 3, payload, target=7, cap=1 << 15)
    deny(43, host.exchange, b"truncated")
    deny(43, host.call, op=9)
    deny(3, host.call, op=1, n=21)
    return total


def transport(p, work):
    query = p.message()
    for case in [query[:32], query + b"!", query[:4] + struct.pack("<I", 2) + query[8:]]:
        # Read the status directly, as the intentional truncation is too
        # short for a client to recover the correct request id.
        res = subprocess.run([p.broker, p.plugin], input=case, capture_output=True, timeout=20, check=True)
        assert len(res.stdout) == 392 and struct.unpack_from("<i", res.stdout, 12)[0] == 43
    bad = work / "bad.json"
    bad.write_text('{"abi":2,"name":"stim"}')
    deny(41, replace(p, plugin=bad).call)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(p.call, op=2, n=1, gates=[(2, 0, 0, 0)] * i, shots=64, serial=i + 1) for i in range(2)
        ]
        assert [bins(f.result()[1]) for f in futures] == [[64, 0], [0, 64]]
    script = work / "transport-failure"

    def inject(line):
        script.write_text("#!/bin/sh\n" + line + "\n")
        script.chmod(0o755)
        return replace(p, broker=script, timeout=5)

    deny(45, inject("exit 11").call)
    deny(43, inject("printf garbage").call)
    hung = replace(inject("exec sleep 5"), timeout=0.15)
    deny(46, hung.call)
    event = threading.Event()
    event.set()
    deny(48, hung.exchange, query, event)
    assert p.call()[0]["loaded"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--env", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--cudaq", type=Path, action="append", default=[])
    parser.add_argument("--only", choices=list(NAMES) + ["cudaq"], nargs="+")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--backend", choices=["llvm", "c"], default="llvm")
    args = parser.parse_args()
    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    report = dict(passed={}, skipped={}, failed={}, commands=[])

    def save():
        (work / "plugins.json").write_text(json.dumps(report, indent=2))

    def run(*cmd, status=0):
        r = subprocess.run(
            list(map(str, cmd)),
            cwd=ROOT,
            env={**os.environ, "TMPDIR": str(work)},
            capture_output=True,
            text=True,
            timeout=120,
        )
        report["commands"].append(dict(cmd=list(map(str, cmd)), stdout=r.stdout, status=r.returncode))
        assert r.returncode == status, (cmd, r.stdout, r.stderr[-550:])
        return r.stdout

    def build(source, name):
        dest = work / name
        run(
            args.compiler.resolve(),
            "build",
            source,
            "--backend",
            args.backend,
            "--sysroot",
            ROOT,
            "-O2",
            "-o",
            dest,
        )
        return dest

    qisac = build("src_aether/core/qisac.aeth", "qisac")
    cross = build("examples/quantum/crosscheck.aeth", "qcross")
    detectors = build("examples/quantum/detectors.aeth", "detectors")
    probe = build("tools/quantum/aqprobe.aeth", "aqprobe")
    broker = work / "broker"
    run(os.environ.get("CC", "cc"), "-std=c11", "-O2", "runtime/cudaq/broker.c", "-ldl", "-lm", "-o", broker)
    image = work / "portable.aqi"
    run(qisac, "build", "examples/vqpu/parameterized.aeth", image, "0.43", "-0.85")
    run(qisac, "build", "examples/vqpu/dispatch.aeth", work / "dynamic.aqi", "0.7")
    sampler = build("examples/quantum/clifford_sampling.aeth", "clifford")
    report["rejected_replies"] = malformed_replies(work, run, probe, cross, image, sampler, detectors)
    digest = hashlib.sha256(cross.read_bytes()).hexdigest()
    report["core_sha256"] = digest
    names = args.only or [*NAMES, "cudaq"]
    for name in names:
        try:
            providers = (
                [Provider(broker, file.resolve(), 0) for file in args.cudaq]
                if name == "cudaq"
                else [installed(args.env, name)]
            )
            if not providers or any(not (p.broker.exists() and p.plugin.exists()) for p in providers):
                report["skipped"][name] = "worker or library not provisioned"
                continue
            details = []
            for p in providers:
                info = check(name, p, work) if name != "cudaq" else dict(probe=p.call()[0])
                assert "loaded=1 executed=0" in run(probe, p.broker, p.plugin)
                if name != "stim":
                    info["prefix"] = run(cross, p.broker, p.plugin, image)
                    assert "executed=1" in info["prefix"]
                else:
                    transport(p, work)
                    assert "inconsistent=0" in run(detectors, p.broker, p.plugin)
                    assert "unsupported pc=" in run(
                        cross, p.broker, p.plugin, work / "dynamic.aqi", status=15
                    )
                    assert "status=42" in run(cross, p.broker, p.plugin, image, status=42)
                assert digest == hashlib.sha256(cross.read_bytes()).hexdigest()
                details.append(info)
            report["passed"][name] = details
            print("PASS", name, flush=True)
        except Exception:
            report["failed"][name] = traceback.format_exc()
            print(report["failed"][name], file=sys.stderr, flush=True)
        finally:
            save()
    print("plugins", len(report["passed"]), "failed", len(report["failed"]), "skipped", report["skipped"])
    return int(bool(report["failed"] or (report["skipped"] and (args.strict or args.only))))


if __name__ == "__main__":
    sys.exit(main())
