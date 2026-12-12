#!/usr/bin/env python3
"""Right-handed rigid transforms, panel ray projection and numeric edge cases."""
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
source = root / "tests/regressions/spatial/rigid.aeth"
compiler = args.compiler.resolve()
nm = shutil.which("nm")
records = []


def run(command):
    result = subprocess.run(list(map(str, command)), env=env, capture_output=True,
                            text=True, timeout=60)
    records.append(dict(command=result.args, status=result.returncode,
                        stdout=result.stdout, stderr=result.stderr))
    (work / "results.json").write_text(json.dumps(records, indent=2))
    assert result.returncode == 0, records[-1]
    return result.stdout


for backend in args.backends:
    for opt in [0, 2]:
        name = f"rigid-{backend}-O{opt}"
        obj = work / f"{name}.o"
        exe = work / name
        run([compiler, "build", source, "-I", root / "stdlib", "--backend", backend,
             f"-O{opt}", "--emit-obj", "-o", obj])
        if nm:
            symbols = run([nm, "-u", obj])
            assert not re.search(r"\b_?(malloc|realloc|calloc|free)\b", symbols), symbols
        run([os.environ.get("CC", "clang"), obj, "-lm", "-o", exe])
        run([exe])
        print(f"{name}: rotation, composition, inverse, ray and edge cases passed")
