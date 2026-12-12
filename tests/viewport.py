#!/usr/bin/env python3
"""Verify display hit tests and damage via an independently linked C frame host."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--compiler", type=Path, required=True)
parser.add_argument("--work-dir", type=Path, required=True)
parser.add_argument("--backends", nargs="+", choices=["c", "llvm"], default=["c", "llvm"])
args = parser.parse_args()
root = Path(__file__).resolve().parents[1]
work = args.work_dir.resolve()
work.mkdir(parents=True, exist_ok=True)
env = {**os.environ, "TMPDIR": str(work)}
compiler = args.compiler.resolve()
cc = os.environ.get("CC", "clang")
nm = shutil.which("nm")
sources = root / "examples/upgrade"
records = []


def run(command):
    result = subprocess.run(list(map(str, command)), env=env, capture_output=True, text=True, timeout=60)
    records.append(dict(command=result.args, status=result.returncode,
                        stdout=result.stdout, stderr=result.stderr))
    (work / "results.json").write_text(json.dumps(records, indent=2))
    assert result.returncode == 0, records[-1]
    return result.stdout


for backend in args.backends:
    for opt in [0, 2]:
        name = f"{backend}-O{opt}"
        options = ["-I", root / "stdlib", "--backend", backend, f"-O{opt}"]
        for case in ["boundaries", "damage_region"]:
            exe = work / f"{case}-{name}"
            run([compiler, "build", root / f"tests/regressions/viewport/{case}.aeth", *options, "-o", exe])
            run([exe])
        simulation = work / f"fixed-step-{name}"
        run([compiler, "build", sources / "fixed_step.aeth", *options, "-o", simulation])
        run([simulation])
        obj = work / f"frame-{name}.o"
        host = work / f"host-{name}"
        run([compiler, "build", sources / "viewport_frame.aeth", *options, "--emit-obj", "-o", obj])
        if nm:
            symbols = run([nm, "-u", obj])
            assert not re.search(r"\b_?(malloc|realloc|calloc|free)\b", symbols), symbols
        run([cc, "-std=c11", "-O2", sources / "viewport_host.c", obj, "-lm", "-o", host])
        assert run([host]) == "frames=240 hits=120\n", records[-1]
        print(f"{name}: simulation, boundary cases and 240 frames passed")
