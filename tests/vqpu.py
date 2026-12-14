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
suites = ["verify", "machine"]
if args.only and not set(args.only) <= set(suites):
    parser.error(f"--only requires names from {suites}")
for name in args.only or suites:
    source = root / f"tests/regressions/vqpu/{name}.aeth"
    outputs = []
    for role, compiler in compilers:
        for backend in args.backends:
            for opt in (0, 2):
                binary = work / f"{name}-{role}-{backend}-O{opt}"
                build(compiler, source, binary, backend, opt)
                outputs.append(run([binary]))
    if not args.no_sanitize:
        cfile = work / f"{name}.c"
        sanitized = work / f"{name}-asan"
        run([args.compiler.resolve(), source, "--sysroot", root, "--emit-c", "-o", cfile])
        run([os.environ.get("CC", "clang"), "-std=c11", "-O1", "-g", "-fsanitize=address,undefined",
             cfile, "-lm", "-o", sanitized])
        outputs.append(run([sanitized]))
    assert len(set(outputs)) == 1, (name, outputs)
    print(name, outputs[0].strip())
print(f"{len(records)} vQPU checks passed")
