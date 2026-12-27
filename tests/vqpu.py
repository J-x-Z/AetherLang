#!/usr/bin/env python3
"""SDK-free QISA checks. All protocol and simulation assertions run in Core."""
import argparse
import json
import os
from pathlib import Path
import subprocess

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--compiler", type=Path, required=True)
parser.add_argument("--selfhost", type=Path)
parser.add_argument("--work-dir", type=Path, required=True)
parser.add_argument("--backends", choices=["llvm", "c"], nargs="+", default=["c", "llvm"])
parser.add_argument("--no-sanitize", action="store_true")
parser.add_argument("--only", nargs="+")
args = parser.parse_args()
work = args.work_dir.resolve()
work.mkdir(parents=True, exist_ok=True)
env = {**os.environ, "TMPDIR": str(work), "UBSAN_OPTIONS": "halt_on_error=1"}
for key in list(env):
    if key.startswith(("AETHER_CUDAQ", "CUDAQ_", "CUDA_", "PYTHONPATH", "DYLD_LIBRARY_PATH", "LD_LIBRARY_PATH")):
        del env[key]
records = []


def run(command, status=0):
    cmd = list(map(str, command))
    result = subprocess.run(cmd, cwd=work, text=True, capture_output=True, env=env, timeout=120)
    records.append(dict(command=cmd, exit=result.returncode, stdout=result.stdout, stderr=result.stderr))
    (work / "results.json").write_text(json.dumps(records, indent=2))
    if result.returncode != status:
        raise AssertionError(f"{cmd} returned {result.returncode}\n{result.stdout[-512:]}\n{result.stderr[-1200:]}")
    return result.stdout


def build(compiler, source, target, backend, opt=2, *extra):
    run([compiler, "build", source, "--sysroot", root, "--backend", backend, f"-O{opt}", *extra, "-o", target])


compilers = [("seed", args.compiler.resolve())]
if args.selfhost:
    compilers.append(("selfhost", args.selfhost.resolve()))
def compile_images():
    # Every target compiler is built from the same Aether frontend and IR.
    fixtures = [("feedback", []), ("bell_service", []), ("router", [])]
    fixtures.extend(("teleport", [theta, phi]) for theta, phi in [
        ("0", "0"), ("3.141592653589793", "0"), ("1.5707963267948966", "0"),
        ("1.5707963267948966", "1.5707963267948966"), ("1.325", "-0.812")])
    images = []
    for role, compiler in compilers:
        for backend in args.backends:
            qc = work / f"qisac-{role}-{backend}"
            build(compiler, root / "src_aether/core/qisac.aeth", qc, backend)
            for i, (name, params) in enumerate(fixtures):
                source = root / f"examples/vqpu/{name}.aeth"
                out = work / f"{name}-{i}-{role}-{backend}.aqi"
                listing = run([qc, "build", source, out, *params])
                assert listing == run([qc, "dump", out])
                if len(images) == i:
                    images.append(out)
                    out.with_suffix(".txt").write_text(listing)
                else:
                    assert out.read_bytes() == images[i].read_bytes(), (qc, name, params)
                if name == "feedback":
                    assert "BRANCH  0 0 10  @11:5" in listing
            rejected_sources(qc)
    cli = work / "vqrun"
    build(args.compiler.resolve(), root / "tools/quantum/vqrun.aeth", cli, args.backends[0])
    assert "bits=12 " in run([cli, images[2], 1, 1, 1, 0, 0])
    assert "channel 12" in run([cli, images[2]], status=2)
    assert "unused event" in run([cli, images[0], 1, 1], status=2)
    bad = work / "bad-version.aqi"
    buf = bytearray(images[0].read_bytes())
    buf[4] = 99
    bad.write_bytes(buf)
    assert "invalid image" in run([qc, "dump", bad], status=1)
    assert "invalid image" in run([cli, bad], status=1)
    return [images[0], images[1], *images[3:]]


def rejected_sources(qc):
    src = work / "bad.aeth"
    dst = work / "not-built.aqi"
    cases = [
        ("let wide: QReg = qreg(31);", "1..31 wires"),
        ("let b: Qubit = a;", "cannot be copied"),
        ("let b: Qubit = take(a); x(a);", "moved"),
        ("qfree(a); let b: Qubit = take(a);", "lifetime"),
        ("cx(a, a);", "aliased"),
        ("init(a);", "lifetime"),
        ("x(a); qfree(a);", "reset first"),
        ("qfree(a); x(a);", "lifetime"),
        ("let b: Bit = mz(a); if b { reset(a); qfree(a); } reset(a); qfree(a);", "lifetime"),
        ("if a { x(a); }", "classical Bit"),
        ("let p: QReg = qreg(2); init(p); x(p[2]);", "range"),
        ("let p: QReg = qreg(2); init(p); let b: Bit = mz(a); cx(p[0],p[b]);", "aliased"),
        ("let b: Bit = mz(a); x(b);", "expected a Qubit"),
        ("rx(a, 1.0e999);", "finite"),
        ("let b: Bit = wait(0);", "reserved"),
        ("suspend(1);", "operand count"),
        ("free(a);", "unknown effect"),
        ("let b: Bit = mz(a); if b { let t: Bit = false; } if t { h(a); }", "out-of-scope"),
    ]
    signed = work / "signed.aeth"
    signed.write_text("fn kernel(theta:f64) { let q:Qubit=qalloc(); init(q); ry(q,theta); ry(q,-theta); reset(q); qfree(q); }\n")
    listing = run([qc, "build", signed, work / "signed.aqi", "0.123"])
    assert "constants=1" in listing and "-k0" in listing
    wide = work / "wide.aeth"
    wide.write_text("fn kernel() { let q:QReg=qreg(31); init(q); h(q[30]); cx(q[30],q[0]); reset(q); qfree(q); }\n")
    out = work / "wide.aqi"
    assert run([qc, "build", wide, out]) == run([qc, "dump", out])
    assert int.from_bytes(out.read_bytes()[12:16], "little") == 31
    for body, reason in cases:
        src.write_text("fn kernel() {\n let a: Qubit = qalloc(); init(a);\n " + body + "\n}\n")
        output = run([qc, "build", src, dst], status=1)
        assert reason in output and f"{src}:3:" in output and not dst.exists(), (body, output)
    for params in [[], ["1e500", "0"], ["0", "2oops"], ["0", "0", "0"]]:
        run([qc, "build", root / "examples/vqpu/teleport.aeth", dst, *params], status=1)
        assert not dst.exists()


suites = ["verify", "machine", "kernels", "compact", "pack", "adaptive", "migration", "products", "density", "instrument", "mps", "transform", "optimizer", "synthesis", "snapshot", "frames", "pairs"]
# The 96 MiB projection transaction belongs to the scale suite. Keep
# default embedded/CI checks small while allowing the full toolchain matrix.
if args.only:
    suites.append("joint22")
if args.only and not set(args.only) <= set(suites):
    parser.error(f"--only requires names from {suites}")
for name in args.only or suites:
    source = root / f"tests/regressions/vqpu/{name}.aeth"
    inputs = compile_images() if name == "kernels" else []
    outputs = []
    for role, compiler in compilers:
        for backend in args.backends:
            for opt in (0, 2):
                binary = work / f"{name}-{role}-{backend}-O{opt}"
                build(compiler, source, binary, backend, opt)
                outputs.append(run([binary, *inputs]))
    if not args.no_sanitize:
        cfile = work / f"{name}.c"
        sanitized = work / f"{name}-asan"
        run([args.compiler.resolve(), source, "--sysroot", root, "--emit-c", "-o", cfile])
        run([os.environ.get("CC", "clang"), "-std=c11", "-O1", "-g", "-fsanitize=address,undefined",
             cfile, "-lm", "-o", sanitized])
        outputs.append(run([sanitized, *inputs]))
    assert len(set(outputs)) == 1, (name, outputs)
    print(name, outputs[0].strip())
print(f"{len(records)} vQPU checks passed")
