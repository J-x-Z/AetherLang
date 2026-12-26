"""Focused CPU replay of QISA routing, interchange, debugging and memory experiments."""
import argparse
import cmath
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time

import qec04

ROOT = Path(__file__).resolve().parents[1]
REG = Path("tests/regressions/qisa04")
EX = Path("examples/quantum")
THETA = "1.5707963267948966"
SEED = 731


def require(ok, info):
    if not ok:
        raise AssertionError(info)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def scalar_reference(gates):
    # Independent column expansion. Qubit 0 is the low bit.
    state = [1 + 0j] + [0j] * 63
    for kind, target, control, angle in gates:
        t, c = 1 << target, 1 << control
        new = [0j] * 64
        for i, z in enumerate(state):
            sign = -1 if i & t else 1
            if kind == 1:
                new[i & ~t] += z / math.sqrt(2)
                new[i | t] += sign * z / math.sqrt(2)
            elif kind == 2:
                new[i ^ t] += z
            elif kind == 3:
                new[i ^ t] += sign * 1j * z
            elif kind == 4:
                new[i] += sign * z
            elif kind in (5, 6):
                new[i] += math.cos(angle / 2) * z
                new[i ^ t] += (-1j if kind == 5 else sign) * math.sin(angle / 2) * z
            elif kind == 7:
                new[i] += cmath.exp(-0.5j * sign * angle) * z
            elif kind == 8:
                new[i ^ t if i & c else i] += z
            elif kind == 9:
                new[i] += (sign if i & c else 1) * z
            else:
                require(kind == 10, kind)
                new[i ^ t ^ c if bool(i & t) != bool(i & c) else i] += z
        state = new
    return state


def routes(text):
    rows, worst, fidelities = [], 0, []
    gates, amps = [], []
    for line in text.splitlines():
        words = line.split()
        if words[0] == "R":
            seed, count, cx, swaps, depth, ticks = map(int, words[1:])
            rows.append(dict(seed=seed, topology="grid" if seed & 1 else "line", gates=count,
                             cx=cx, swaps=swaps, depth=depth, ticks=ticks))
        elif words[0] == "G":
            gates.append((*map(int, words[1:4]), float(words[4])))
        elif words[0] == "A":
            amps.append(complex(*map(float, words[1:])))
            if len(amps) == 64:
                require(len(gates) == 32, len(gates))
                before = scalar_reference(gates)
                error = max(abs(a - b) for a, b in zip(before, amps))
                fidelity = abs(sum(x.conjugate() * y for x, y in zip(before, amps))) ** 2
                require(error < 1e-12 and abs(fidelity - 1) < 1e-12, (error, fidelity))
                worst = max(worst, error)
                fidelities.append(fidelity)
                gates, amps = [], []
    require(len(rows) == 32 and len(fidelities) == 8 and not gates and not amps, "incomplete route trace")
    return dict(cases=rows, scalar_max_error=worst, scalar_fidelities=fidelities,
                feedback_shots=64, native=text.splitlines()[-1])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--backends", choices=("llvm", "c"), nargs="+", default=["llvm"])
    parser.add_argument("--opt", choices=["0", "2"], default="2")
    parser.add_argument("--env", type=Path, help="existing SDK plugin directory, no installation")
    parser.add_argument("--plugins", nargs="+", choices=("stim", "aer", "qdk"))
    parser.add_argument("--clang", type=Path, help="link and run both native QIR examples on a scalar C fixture")
    parser.add_argument("--bench", type=int, default=0, help="additional timed local memory experiments")
    args = parser.parse_args()
    if args.plugins and not args.env:
        parser.error("--plugins requires --env")
    if not 0 <= args.bench <= 100:
        parser.error("expected --bench 0..100")
    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    compiler = args.compiler.resolve()
    env = {**os.environ, "TMPDIR": str(work), "PYTHONDONTWRITEBYTECODE": "1",
           "RAYON_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1",
           "VECLIB_MAXIMUM_THREADS": "1", "QISKIT_PARALLEL": "FALSE"}
    git = shutil.which("git")
    head = subprocess.run([git, "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True) if git else None
    report = dict(status="running", commit=head.stdout.strip() if head and not head.returncode else None,
                  machine=platform.machine(), platform=platform.platform(), compiler=str(compiler),
                  compiler_sha256=digest(compiler), opt=args.opt, seed=SEED, threads=1,
                  backends={}, commands=[], optional={}, sources={})
    for pattern in ("stdlib/q*.aeth", "stdlib/vqpu.aeth", "tests/qisa04*.py", "tests/qec04*.py",
                    "tests/regressions/qisa04/*", "examples/quantum/qasm*", "examples/quantum/route*",
                    "examples/quantum/debug*", "examples/quantum/qec*", "examples/vqpu/teleport.aeth",
                    "src_aether/core/qisac.aeth", "src_aether/core/qisa_lower.aeth"):
        for path in sorted(ROOT.glob(pattern)):
            if path.is_file():
                report["sources"][str(path.relative_to(ROOT))] = digest(path)

    def run(*args_, expected=0, timing=False, binary=False):
        command = list(map(str, args_))
        prefix = []
        if timing and Path("/usr/bin/time").exists():
            if sys.platform == "darwin":
                prefix = ["/usr/bin/time", "-l"]
            elif sys.platform == "linux":
                prefix = ["/usr/bin/time", "-f", "maxrss_kib=%M"]
        started = time.perf_counter_ns()
        p = subprocess.run(prefix + command, cwd=ROOT, env=env, capture_output=True, timeout=180)
        elapsed = time.perf_counter_ns() - started
        err = p.stderr.decode(errors="replace")
        rss = re.search(r"(\d+)\s+maximum resident set size", err)
        kib = re.search(r"maxrss_kib=(\d+)", err)
        peak = int(rss[1]) if rss else int(kib[1]) * 1024 if kib else None
        text = "" if binary else p.stdout.decode()
        detail = dict(command=command, status=p.returncode, elapsed_ns=elapsed, peak_rss_bytes=peak,
                      bytes=len(p.stdout), stdout_sha256=hashlib.sha256(p.stdout).hexdigest(),
                      warnings=err.count("warning:"), stderr=err[:1600], stdout=text[:500])
        report["commands"].append(detail)
        require(p.returncode == expected, (command, expected, p.returncode, text[-300:], err[-1300:]))
        if expected:
            require(not p.stdout, (command, "partial output on rejection"))
        return p.stdout if binary else text

    def build(src, folder, backend):
        exe = folder / src.stem
        run(compiler, "build", src, "--sysroot", ROOT, "--backend", backend, "-O" + args.opt,
            "-o", exe, timing=True)
        report["commands"][-1]["artifact_bytes"] = exe.stat().st_size
        return exe

    def interchange(tool, folder):
        feedback = EX / "qasm_feedback.qasm"
        static = EX / "qasm_base.qasm"
        symbolic = run(tool, "qasm", feedback, THETA)
        bound = run(tool, "bound", feedback, THETA)
        base = run(tool, "base", static)
        adaptive = run(tool, "adaptive", feedback, THETA)
        require("input float[64] p0;" in symbolic and "ry(-p0)" in symbolic and "p0" not in bound, symbolic)
        require('base_profile' in base and "read_result" not in base and "measurements:" in base, base)
        require('adaptive_profile' in adaptive and adaptive.count("br i1 ") == 2, adaptive)
        for name, data in (("symbolic.qasm", symbolic), ("bound.qasm", bound), ("base.ll", base),
                           ("adaptive.ll", adaptive)):
            (folder / name).write_text(data)
        require(run(tool, "qasm", folder / "symbolic.qasm", THETA) == symbolic, "unstable symbolic round trip")
        require(run(tool, "qasm", folder / "bound.qasm") == bound, "unstable bound round trip")
        require(run(tool, "adaptive", folder / "bound.qasm") == adaptive, "slot binding altered semantics")
        sim = run(tool, "run", feedback, THETA)
        require(sim == run(tool, "run", folder / "bound.qasm"), "feedback trace differs")
        image = run(tool, "image", feedback, THETA, binary=True)
        require(image[:4] == b"AQI1", "image magic")
        (folder / "feedback.aqi").write_bytes(image)
        run(tool, "base", feedback, THETA, expected=25)
        run(tool, "qasm", feedback, expected=11)
        run(tool, "qasm", feedback, THETA, THETA, expected=11)
        run(tool, "qasm", feedback, "NaN", expected=11)
        header = b'OPENQASM 3.0;\ninclude "stdgates.inc";\nqubit[2] q;\nbit[1] c;\n'
        invalid = [
            ("unknown", b"hbad q[0];", 25), ("loop", b"while (true) {x q[0];}", 25),
            ("duration", b"delay[1ns] q[1];", 25), ("alias", b"cx q[1],q[1];", 11),
            ("bad-index", b"x q[2];", 11), ("undeclared-slot", b"rx(p0) q[0];", 11),
            ("undefined", b"if (c[0]) {x q[1];}", 13),
            ("unterminated", b"h q[0]", 10), ("unterminated-if", b"if(c[0]) { x q[1];", 10),
            ("zero-divisor", b"rx(pi/0) q[0];", 11), ("infinite", b"rz(1e999) q[0];", 11),
            ("underflow", b"ry(1e-999) q[1];", 11), ("embedded-nul", b"//\x00\n", 10),
            ("host-include", b'include "extra.inc";', 25),
            ("excess-depth", b"if (c[0]) {" * 33 + b"x q[0];" + b"}" * 33, 3),
        ]
        for name, body, code in invalid:
            source = folder / f"deny-{name}.qasm"
            source.write_bytes(header + body)
            run(tool, "qasm", source, expected=code)
            if name == "embedded-nul":
                require(":5:3 OpenQASM rejected" in report["commands"][-1]["stderr"], name)
        additional = (("include", header.replace(b"stdgates.inc", b"unknown.inc"), "qasm", 10),
                      ("version", header.replace(b"3.0", b"2.0"), "qasm", 10),
                      ("missing-output", header + b"h q[0];", "adaptive", 13),
                      ("reuse-qubit", header + b"c[0]=measure q[0]; x q[0];", "base", 25))
        for name, content, mode, code in additional:
            source = folder / f"deny-{name}.qasm"
            source.write_bytes(content)
            run(tool, mode, source, expected=code)
        require("q[0]" in run(tool, "qasm", static), "no base output")
        # Exact basis-state checks for the remaining native QIS instructions,
        # inverted control, CRLF locations and asymmetric swap operands.
        for profile in ("base", "adaptive"):
            body = ['OPENQASM 3.0;', 'include "stdgates.inc";', 'qubit[3] q;', 'bit[3] c;',
                    'y q[0];', 'h q[1];', 'cz q[0],q[1];', 'h q[1];',
                    'h q[2];', 'z q[2];', 'h q[2];', 'rx(-pi) q[2];',
                    'swap q[0],q[2];', 'c[0]=measure q[0];']
            if profile == "adaptive":
                body += ['if (!c[0]) { reset q[1]; }']
            body += ['c[1]=measure q[1];', 'c[2]=measure q[2];']
            extra = folder / f"gates-{profile}.qasm"
            extra.write_bytes("\r\n".join(body).encode())
            (folder / f"gates-{profile}.ll").write_text(run(tool, profile, extra))
            output = run(tool, "run", extra)
            require(output.startswith("bits=4 " if profile == "adaptive" else "bits=6 "), output)
        return dict(negative_cases=len(invalid) + len(additional) + 4,
                    feedback=sim.strip(), qir=["Base 2.0", "Adaptive 2.0"])

    def native(backend, folder):
        folder.mkdir(parents=True, exist_ok=True)
        result = report["backends"][backend] = {}
        for sample in ("verify", "transform", "optimizer"):
            exe = build(Path(f"tests/regressions/vqpu/{sample}.aeth"), folder, backend)
            result[sample] = run(exe).splitlines()[-1]
        result["fold"] = run(build(Path("tests/regressions/math/fold_cases.aeth"), folder, backend)).strip()
        result["controls"] = run(build(REG / "controls.aeth", folder, backend), timing=True).strip()
        routed = run(build(REG / "route.aeth", folder, backend), timing=True)
        (folder / "route.txt").write_text(routed)
        result["routing"] = routes(routed)
        result["layout"] = run(build(EX / "route_line.aeth", folder, backend), timing=True).strip()
        tool = build(EX / "qasm_tool.aeth", folder, backend)
        result["interchange"] = interchange(tool, folder)
        result["pipeline"] = run(build(REG / "interop.aeth", folder, backend), EX / "qasm_feedback.qasm",
                                 timing=True).strip()
        qisac = build(Path("src_aether/core/qisac.aeth"), folder, backend)
        run(qisac, "build", "examples/vqpu/teleport.aeth", folder / "teleport.aqi", 1.325, -0.812)
        require("BRANCH" in run(qisac, "dump", folder / "feedback.aqi"), "QASM image not deserializable")
        result["debug"] = run(build(REG / "debug.aeth", folder, backend), folder / "teleport.aqi",
                              timing=True).strip()
        result["bell"] = run(build(EX / "debug_bell.aeth", folder, backend)).strip()
        memory = run(build(REG / "memory.aeth", folder, backend), timing=True)
        (folder / "memory.txt").write_text(memory)
        result["decode"] = qec04.check_records(memory)
        demo = build(EX / "qec_memory.aeth", folder, backend)
        counts = run(demo, timing=True)
        require(counts.count("shots=2048") == 3 and "retained=0" in counts, counts)
        result["memory"] = counts.strip()
        result["memory_samples_ns"] = []
        for _ in range(args.bench):
            require(run(demo, timing=True) == counts, "noisy replay changed")
            result["memory_samples_ns"].append(report["commands"][-1]["elapsed_ns"])
        return result

    def optional(folder):
        extra = report["optional"]
        if args.clang:
            extra["clang"] = run(args.clang, "--version").splitlines()[0]
            for name, records in {
                "base": ["bits=0 reads=0 resets=0 rotations=0", "bits=3 reads=0 resets=0 rotations=0"],
                "adaptive": ["bits=0 reads=1 resets=1 rotations=1", "bits=1 reads=2 resets=1 rotations=3"],
                "gates-base": ["bits=6 reads=0 resets=0 rotations=1"] * 2,
                "gates-adaptive": ["bits=4 reads=1 resets=1 rotations=1"] * 2,
            }.items():
                exe = folder / f"{name}-qir"
                run(args.clang, "-std=c11", "-O2", folder / f"{name}.ll", REG / "qir_reference.c",
                    "-lm", "-o", exe, timing=True)
                result = run(exe, 3 if name.startswith("gates-") else 2, timing=True).splitlines()
                require(result == records, (name, result))
                extra[f"scalar_qir_{name}"] = result
        if not args.plugins:
            return
        sys.path.insert(0, str(ROOT / "runtime/quantum"))
        from client import installed

        for plugin in args.plugins:
            provider = installed(args.env, plugin)
            python = args.env.resolve() / plugin / "bin" / "python"
            if plugin == "stim":
                extra["stim_worker"] = qec04.check_adapter((folder / "memory.txt").read_text(), provider)
                extra["stim"] = json.loads(run(python, "-I", "-B", "tests/qec04_stim.py", folder / "memory.txt",
                                               timing=True))
            else:
                extra[plugin] = json.loads(run(python, "-I", "-B", "tests/qisa04_sdk.py", plugin, folder,
                                               timing=True))
                if plugin == "qdk":
                    info, meta, ir = provider.extend("qdk.qir.v1", profile="base", program={
                        "qubits": 2, "gates": [{"op": "h", "q": [0]}, {"op": "cx", "q": [0, 1]}]})
                    require(info["executed"] and meta["verified"] and meta["version"] == [1, 0], meta)
                    (folder / "sdk-base.ll").write_bytes(ir)
                    extra["qdk_worker"] = dict(sdk=info["sdk"], version=meta["version"], verified=True)
                if plugin == "aer":
                    info, _, content = provider.extend("aer.qasm3.v1", text=(ROOT / EX / "qasm_base.qasm").read_text())
                    source = folder / "sdk-base.qasm"
                    source.write_bytes(content)
                    back = run(folder / "qasm_tool", "qasm", source)
                    require(back == (ROOT / EX / "qasm_base.qasm").read_text(), back)
                    extra["aer_worker"] = dict(sdk=info["sdk"], roundtrip=True)

    try:
        report["compiler_version"] = run(compiler, "--version").strip()
        first = None
        for backend in args.backends:
            observed = native(backend, work / backend)
            if first is None:
                first = observed
            else:
                for key, value in observed.items():
                    if key != "memory_samples_ns":
                        require(first[key] == value, f"backend mismatch: {key}")
        optional(work / args.backends[0])
        report["status"] = "passed"
    except Exception as error:
        report.update(status="failed", error=str(error))
        raise
    finally:
        target = work / "qisa04.json"
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(report["status"], target, flush=True)


if __name__ == "__main__":
    main()
