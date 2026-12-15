#!/usr/bin/env python3
"""Compare Aether kernels, resident devices and optional providers with a small independent oracle."""

import argparse
import hashlib
import json
import os
import platform
import random
import shlex
import struct
import subprocess
import sys
import time
import traceback
from collections import Counter
from pathlib import Path

from device_support import ROOT, Tools, options
from quantum_measure import (
    benchmark_bridge,
    benchmark_worker,
    checked_extensions,
    native_output,
    pack_gates,
    sample_error,
)
from quantum_plugins import NAMES, Provider, installed, state
from quantum_reference import (
    ROTATE,
    circuit,
    density_error,
    fixtures,
    gate,
    minimize,
    phase_error,
    random_circuit,
    render,
    simulate,
)

NATIVE = ("vector", "blocks", "tableau", "sparse", "mps", "density", "resident")
PLUGINS = (*NAMES, "cudaq")


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def run(cmd, env, expect=0, timeout=90):
    start = time.perf_counter_ns()
    p = subprocess.run(
        list(map(str, cmd)), cwd=ROOT, text=True, capture_output=True, env=env, timeout=timeout
    )
    elapsed = time.perf_counter_ns() - start
    if p.returncode != expect:
        raise RuntimeError(
            f"{cmd} status {p.returncode} expected {expect}\n{p.stdout[-900:]}\n{p.stderr[-900:]}"
        )
    return p.stdout, elapsed


def providers(a, t, report):
    requested = set(PLUGINS if (a.strict or a.all_installed) else a.plugins or [])
    if a.cudaq:
        requested.add("cudaq")
    if a.replaying:
        requested = {a.replaying.split("-")[0]} & set(PLUGINS)
    found = {}
    for name in sorted(requested):
        if name == "cudaq":
            broker = t.out / "aq-broker"
            t.run([t.cc, "-std=c11", "-O2", ROOT / "runtime/cudaq/broker.c", "-ldl", "-lm", "-o", broker])
            candidates = {f"cudaq-{i}": Provider(broker, lib.resolve(), 0) for i, lib in enumerate(a.cudaq)}
        else:
            candidates = {name: installed(a.env, name)} if a.env else {}
        if not candidates:
            report["missing"][name] = (
                "supply --cudaq library" if name == "cudaq" else "supply --env directory"
            )
        for key, p in candidates.items():
            if not p.plugin.is_file() or not p.broker.is_file():
                report["missing"][key] = f"missing {p.plugin if not p.plugin.is_file() else p.broker}"
                continue
            try:
                info, _ = p.call()
                if info["executed"] or not ({"fp64_state", "shots"} & set(info["features"])):
                    raise AssertionError(info)
                report["providers"][key] = dict(info, sha256=sha(p.plugin), lineage=info["engine"])
                found[key] = p
            except Exception:
                report["failures"].append(dict(probe=key, detail=traceback.format_exc()))
    return found


def supports(name, c, probe):
    if probe:
        if c["qubits"] > probe["max_qubits"]:
            return "provider width"
        if any(not (probe["gates"] & (1 << g[0])) for g in pack_gates(c)):
            return "provider gate mask"
    elif name == "tableau" and any(g["op"] in ROTATE for g in c["gates"]):
        return "Clifford only"
    elif name == "mps" and any(len(g["q"]) == 2 and abs(g["q"][0] - g["q"][1]) != 1 for g in c["gates"]):
        return "nearest neighbours only"
    return None


def corrupt(src, dst):
    """Test-only mutation after successful compilation. Preserve instruction shape."""
    buf = bytearray(src.read_bytes())
    for pc in range(struct.unpack_from("<I", buf, 20)[0]):
        at = 32 + 16 * pc
        op, target, control = struct.unpack_from("<III", buf, at)
        if op == 8:
            struct.pack_into("<II", buf, at + 4, control, target)
            break
    dst.write_bytes(buf)


def negative(qc, t, c):
    text = render(c)
    n = c["qubits"]
    cases = [
        ("x(q[%d]);" % n, "range"),
        ("cx(q[0],q[0]);", "aliased"),
        ("qfree(q); x(q[0]);", "lifetime"),
        ("let alias:QReg=q;", "copied"),
    ]
    src = t.out / "bad-source.aeth"
    dst = t.out / "unbuilt.aqi"
    for code, reason in cases:
        src.write_text(text.replace("    init(q);", "    init(q);\n    " + code))
        out, _ = run([qc, "build", src, dst], t.env, 1)
        if reason not in out or ":4:" not in out or dst.exists():
            raise AssertionError((code, reason, out))
    bad = t.out / "bad.aqi"
    raw = (t.out / "case.aqi").read_bytes()
    for buf in [raw[:-1], raw[:4] + struct.pack("<I", 1234) + raw[8:], raw[:32] + b"\xff" * 4 + raw[36:]]:
        bad.write_bytes(buf)
        out, _ = run([qc, "dump", bad], t.env, 1)
        if "invalid image" not in out:
            raise AssertionError(out)
    return len(cases) + 3


class Runner:
    def __init__(self, a, t, report):
        self.a, self.t, self.r = a, t, report
        self.out = t.out
        self.qc = self.out / "qisac"
        self.source = self.out / "case.aeth"
        self.image = self.out / "case.aqi"
        self.executables = {}
        self.engines = {}
        self.workers = providers(a, t, report)
        self.setup()
        self.comparisons = (a.cases + 8) * 256 * max(1, len(self.workers))
        self.reported = set()

    def setup(self):
        t, a = self.t, self.a
        self.r["compiler"] = dict(version=t.run([t.compiler, "--version"]).strip(), sha256=sha(t.compiler))
        t.build("src_aether/core/qisac.aeth", self.qc, a.backends[0], link=False)
        t.run(
            [
                t.cc,
                "-std=c11",
                "-O2",
                "-c",
                ROOT / "tests/regressions/compute/device_timing.c",
                "-o",
                self.out / "timing.o",
            ]
        )
        t.link[1] = self.out / "timing.o"
        if t.device:
            self.device, self.info = t.kernel("runtime/device/vqpu.aeth")
            self.r["device_image"] = dict(self.info, sha256=sha(self.device))
        for backend in a.backends:
            exe = self.out / f"inspect-{backend}"
            t.build("tests/regressions/vqpu/inspect.aeth", exe, backend)
            self.executables[backend] = exe
            self.r["binaries"][backend] = sha(exe)
            for mode, kind in enumerate(NATIVE):
                if mode == 6 and not a.device:
                    continue
                self.engines[f"{backend}-{kind}"] = (kind, mode, exe)
        for key, p in self.workers.items():
            probe = self.r["providers"][key]
            if "fp64_state" in probe["features"]:
                self.engines[key] = ("worker", 1, p)
            if "shots" in probe["features"]:
                self.engines[key + "-shots"] = ("worker", 2, p)
        if a.replaying:
            self.engines = {a.replaying: self.engines[a.replaying]}

    def compile(self, c):
        self.source.write_text(render(c))
        self.listing, ns = run([self.qc, "build", self.source, self.image], self.t.env)
        return ns

    def execute(self, key, c, want, bench=0):
        name, mode, exe = self.engines[key]
        if name == "worker":
            if bench:
                method = benchmark_bridge if key.startswith("cudaq-") else benchmark_worker
                values, meta = method(exe, c, bench, *([self.t.env] if method == benchmark_bridge else []))
            else:
                shots = self.a.shots if mode == 2 else 0
                meta, blob = exe.call(op=mode, n=c["qubits"], gates=pack_gates(c), shots=shots)
                expected_probe = self.r["providers"][key.removesuffix("-shots")]
                if not meta["executed"] or any(
                    meta[k] != expected_probe[k] for k in ("target", "engine", "sdk", "features")
                ):
                    raise AssertionError(meta)
                if shots:
                    d = sample_error(want, blob, shots, self.comparisons)
                    return d, meta, d["maximum"] <= d["tolerance"]
                values = state(blob)
        else:
            image = self.image
            if mode == 1 and self.a.inject_control:
                image = self.out / "mutated.aqi"
                corrupt(self.image, image)
            path = self.out / "state.bin"
            cmd = [exe, image, path, mode, bench]
            if mode == 6:
                cmd.extend([self.t.device, self.t.provider, self.device])
            stdout, elapsed = run(cmd, self.t.env)
            values, meta = native_output(stdout, path.read_bytes(), elapsed, bench, cmd)
            if mode == 6:
                if meta["backend"] != {"metal": 2, "vulkan": 3}[self.t.device]:
                    raise AssertionError(meta)
                self.r["device_name"] = meta["device"]
        if name == "density":
            d = density_error(want, values)
            good = (
                max(d[k] for k in ["maximum", "pure_distance", "purity_error", "trace_error", "hermiticity"])
                <= 1e-10
            )
        else:
            d = phase_error(want, values)
            limit = 2.0e-5 if name == "resident" else 1.0e-10
            d["tolerance"] = limit
            good = max(d["maximum"], d["l2"], d["norm_error"]) <= limit
        return d, meta, good

    def repro(self, key, original, case, detail, signature):
        a = self.a
        attempts = 0

        def test(c):
            nonlocal attempts
            attempts += 1
            try:
                if supports(self.engines[key][0], c, self.r["providers"].get(key.removesuffix("-shots"))):
                    return False, None
                self.compile(c)
                metrics, info, good = self.execute(key, c, simulate(c))
                return (not good and signature == "numeric"), dict(metrics=metrics, execution=info)
            except Exception as e:
                return (type(e).__name__ == signature), dict(error=repr(e))

        # A stochastic count discrepancy is recorded without repeatedly
        # testing prefixes against the same significance budget.
        counts = key.endswith("-shots") and signature == "numeric"
        reduced = original if counts else minimize(original, lambda p: test(p)[0])
        first = None
        if not counts:
            for i in range(len(reduced["gates"]) + 1):
                trial = circuit(reduced["qubits"], *reduced["gates"][:i])
                different, info = test(trial)
                if different:
                    first = dict(
                        prefix=i, source_line=3 + i, qisa_pc=2 * reduced["qubits"] + i - 1, detail=info
                    )
                    break
        self.compile(reduced)
        failure = self.out / f"failure-{key}"
        failure.mkdir(exist_ok=True)
        (failure / "kernel.aeth").write_text(render(reduced))
        (failure / "listing.txt").write_text(self.listing)
        (failure / "kernel.aqi").write_bytes(self.image.read_bytes())
        if a.inject_control:
            corrupt(self.image, failure / "mutated.aqi")
        file = failure / "failure.json"
        cmd = [
            sys.executable,
            "-B",
            str(Path(__file__).resolve()),
            "--compiler",
            self.t.compiler,
            "--work-dir",
            failure / "replayed",
            "--backends",
            *a.backends,
            "--replay",
            file,
            "--shots",
            a.shots,
        ]
        if key.endswith("-resident"):
            cmd += ["--device", a.device, "--provider", self.t.provider]
        if key.startswith("cudaq-"):
            for lib in a.cudaq:
                cmd += ["--cudaq", lib.resolve()]
        elif self.engines[key][0] == "worker":
            cmd += ["--env", a.env.resolve()]
        if a.inject_control:
            cmd += ["--inject-control"]
        repro = dict(
            seed=a.seed,
            case=case,
            engine=key,
            signature=signature,
            host=self.r["host"],
            compiler=self.r["compiler"],
            provider=self.r["providers"].get(key.removesuffix("-shots")),
            device=self.r.get("device_name"),
            original=original,
            observed=detail,
            minimal=reduced,
            first_divergence=first,
            attempts=attempts,
            injected=a.inject_control,
            command=shlex.join(list(map(str, cmd))),
        )
        save(file, repro)
        print(
            "FAIL", key, case, len(original["gates"]), "->", len(reduced["gates"]), "replay", file, flush=True
        )
        self.r["failures"].append(dict(case=case, engine=key, details=str(file)))
        self.reported.add(key)
        self.compile(original)

    def evaluate(self, label, c, known=None, bench=0):
        ref = simulate(c)
        ns = self.compile(c)
        if known is not None:
            check = phase_error([known.get(i, 0) for i in range(len(ref))], ref)
            if check["maximum"] > 1e-13:
                raise AssertionError((label, check))
            self.r["analytic"][label] = check
        entry = dict(case=label, image=sha(self.image), compile_ns=ns, program=c, results={})
        self.r["cases"].append(entry)
        for key, (kind, mode, _) in self.engines.items():
            if key in self.reported:
                continue
            probe = self.r["providers"].get(key.removesuffix("-shots"))
            why = supports(kind, c, probe)
            if bench and key.endswith("-shots"):
                why = "pure-state benchmark"
            if not (bench or self.a.replaying):
                if probe and label.startswith("random-") and int(label.split("-")[1]) >= self.a.plugin_cases:
                    why = "plugin case budget"
                elif (
                    probe and mode == 2 and label not in ("order", "controlled_phase", "random-0", "random-1")
                ):
                    why = "sampling case budget"
            if why:
                self.r["skipped"][key + " / " + why] += 1
                continue
            try:
                d, meta, passed = self.execute(key, c, ref, bench)
                detail = dict(metrics=d, execution=meta)
                signature = "numeric"
            except Exception as e:
                signature = type(e).__name__
                detail = dict(error=traceback.format_exc())
                passed = False
            entry["results"][key] = detail
            if not passed:
                if bench:
                    self.r["failures"].append(dict(case=label, engine=key, details=detail))
                    print("FAIL benchmark", key, detail, flush=True)
                else:
                    self.repro(key, c, label, detail, signature)
            else:
                self.r["coverage"][key] += 1
        if label == "order":
            self.r["illegal"] = negative(self.qc, self.t, c)
        print(label, "ran", len(entry["results"]), "failures", len(self.r["failures"]), flush=True)
        if self.a.replaying and not entry["results"]:
            raise AssertionError("replay selected no eligible implementation")


def arguments():
    p = argparse.ArgumentParser(description=__doc__)
    options(p)
    p.set_defaults(backends=["llvm"])
    p.add_argument("--mode", choices=["quick", "full"], default="quick")
    p.add_argument("--seed", type=int, default=308119)
    p.add_argument("--cases", type=int)
    p.add_argument("--depth", type=int, default=32)
    p.add_argument("--width", type=int, default=6)
    p.add_argument("--plugin-cases", type=int, default=3)
    p.add_argument("--shots", type=int, default=4096)
    p.add_argument("--bench", type=int, help="warm runs after the first execution")
    p.add_argument("--selfhost", type=Path, help="compare stage compiler in full mode")
    p.add_argument("--env", type=Path, default=os.environ.get("AETHER_QENV"))
    p.add_argument("--plugins", nargs="+", choices=PLUGINS)
    p.add_argument("--all-installed", action="store_true")
    p.add_argument("--strict", action="store_true", help="all six provider families required")
    p.add_argument("--cudaq", type=Path, action="append", default=[])
    p.add_argument(
        "--inject-control", action="store_true", help="expect nonzero exit with minimized test case"
    )
    p.add_argument("--replay", type=Path)
    a = p.parse_args()
    full = a.mode == "full"
    if a.cases is None:
        a.cases = 32 if full else 4
    if a.bench is None:
        a.bench = 11 if full else 0
    if not (
        0 <= a.cases <= 10000
        and 1 <= a.depth <= 2048
        and 1 <= a.width <= 8
        and 0 <= a.plugin_cases <= 10000
        and 2 <= a.shots <= 8192
        and 0 <= a.bench <= 100
    ):
        p.error("check case count 0..10000, width 1..8, depth 1..2048, shots 2..8192, bench 0..100")
    if not __debug__:
        p.error("do not run tests with Python assertions disabled")
    a.replaying = None
    if a.replay:
        data = json.loads(a.replay.read_bytes())
        a.replaying = data["engine"]
        a.program = data["minimal"]
        a.seed = data["seed"]
        render(a.program)
        if data["injected"] != a.inject_control:
            p.error("injection must be explicitly selected for an injected replay")
    return a


def contracts(runner):
    """Exercise dynamic lifetimes and negative tests outside the pure-state oracle."""
    a, t, r = runner.a, runner.t, runner.r
    r["contracts"] = {}
    compiler = ["--compiler", t.compiler]
    target = ["--backends", *a.backends]
    device = ["--devicec", t.devicec]
    if a.device:
        device += ["--device", a.device, "--provider", t.provider]
    if a.spirv:
        device += ["--spirv"]
    env = dict(t.env)
    for name in ["AETHER_CUDAQ_BRIDGE", "CUDAQ_DEFAULT_SIMULATOR", "CUDAQ_TARGET"]:
        env.pop(name, None)

    def check(label, script, opts, code=0, readback=None):
        path = t.out / label
        cmd = [sys.executable, "-B", ROOT / "tests" / (script + ".py"), *compiler, "--work-dir", path, *opts]
        record = dict(command=list(map(str, cmd)), expected=code, passed=False)
        try:
            log, elapsed = run(cmd, env, expect=code, timeout=1200)
            (t.out / (label + ".log")).write_text(log)
            record["duration_ns"] = elapsed
            if readback:
                readback(path)
            record["passed"] = True
            print("PASS", label, log.splitlines()[-1][:100] if log else "", flush=True)
        except Exception:
            r["failures"].append(dict(contract=label, error=traceback.format_exc()))
            print("FAIL", label, r["failures"][-1]["error"][-700:], flush=True)
        r["contracts"][label] = record
        save(t.out / "diff.json", r)

    native = ["--selfhost", a.selfhost.resolve()] if a.selfhost else []
    check("trajectories", "vqpu", [*target, *native])
    check("workgroups", "device_programs", [*target, *device])
    check("feedback", "vqpu_device", [*target, *device, "--qisac", runner.qc])
    check("scheduler", "device_service", [*target, *device])
    check("sampling", "quantum_sample", [*target, *device])
    names = sorted({key.split("-")[0] for key in runner.workers})
    if names:
        opts = [
            "--env",
            a.env.resolve() if a.env else t.out / "empty",
            "--backend",
            a.backends[0],
            "--only",
            *names,
        ]
        for key, p in runner.workers.items():
            if key.startswith("cudaq-"):
                opts += ["--cudaq", p.plugin]
        check("transport", "quantum_plugins", opts)

    def proof(base):
        proof = json.loads((base / proof_name).read_bytes())
        if (
            proof["signature"] != "numeric"
            or proof["minimal"] != circuit(2, gate("x", 0), gate("cx", 0, 1))
            or proof["first_divergence"]["prefix"] != 2
        ):
            raise AssertionError(proof)

    fault = ["--inject-control", "--devicec", t.devicec, "--backends", a.backends[0]]
    proof_name = f"failure-{a.backends[0]}-blocks/failure.json"
    check("mutation", "quantum_diff", fault, 1, proof)
    check("replay", "quantum_diff", [*fault, "--replay", t.out / "mutation" / proof_name], 1, proof)


def main():
    a = arguments()
    out = a.work_dir.resolve()
    out.mkdir(exist_ok=True, parents=True)
    report = dict(
        host=platform.platform(),
        seed=a.seed,
        coverage=Counter(),
        skipped=Counter(),
        binaries={},
        providers={},
        missing={},
        cases=[],
        analytic={},
        illegal=0,
        failures=[],
        extensions={},
        command=shlex.join(sys.argv),
        injected=a.inject_control,
        lineage="Aether vector/blocks share gate algebra. C and LLVM share sources. CUDA-Q QPP releases share QPP. Stim via Cirq, CUDA-Q and direct use share Stim. Metal and Vulkan may share a physical device.",
    )
    runner = None
    try:
        t = Tools(a)
        runner = Runner(a, t, report)
        if a.replay:
            runner.evaluate("replay", a.program)
        elif a.inject_control:
            test = circuit(
                5,
                gate("h", 4),
                gate("h", 4),
                gate("x", 1),
                gate("rz", 0, angle=0.25),
                gate("cx", 1, 3),
                gate("h", 2),
                gate("z", 4),
                gate("h", 2),
            )
            runner.evaluate("deliberate", test)
            if not report["failures"]:
                raise AssertionError("mutation was not detected")
        else:
            for name, c, known in fixtures(a.seed, a.cases, a.depth, a.width):
                runner.evaluate(name, c, known)
                if len(report["cases"]) <= 10 or len(report["cases"]) % 100 == 0:
                    save(out / "diff.json", report)
            if a.bench:
                bench = random_circuit(random.Random(92471), 8, 48, adjacent=True)
                runner.evaluate("benchmark", bench, bench=a.bench)
            if runner.workers:
                report["extensions"] = checked_extensions(t, a.backends[0], runner.workers)
        for key in runner.workers:
            if not any(engine in report["coverage"] for engine in [key, key + "-shots"]):
                report["failures"].append(dict(engine=key, reason="no successful comparison"))
    except Exception:
        report["failures"].append(dict(runner=traceback.format_exc()))
        traceback.print_exc()
    if a.mode == "full" and not a.inject_control and not a.replay and runner is not None:
        contracts(runner)
    count = sum(report["coverage"].values())
    save(out / "diff.json", report)
    print(
        "comparisons",
        count,
        "illegal",
        report["illegal"],
        "analytical",
        len(report["analytic"]),
        "failed",
        len(report["failures"]),
        "missing",
        report["missing"],
        "skipped",
        dict(report["skipped"]),
    )
    print("evidence", out / "diff.json")
    required = set(a.plugins or [])
    if a.cudaq:
        required.add("cudaq")
    absent = {k.split("-")[0] for k in report["missing"]}
    return int(bool(not count or report["failures"] or required & absent or (a.strict and absent)))


if __name__ == "__main__":
    sys.exit(main())
