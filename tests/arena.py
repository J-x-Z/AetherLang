#!/usr/bin/env python3
"""Check frame allocations, slot lifetimes and end-to-end 3D event dispatch."""
import argparse
import json
import os
from pathlib import Path
import subprocess

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--compiler", type=Path, required=True)
parser.add_argument("--work-dir", type=Path, required=True)
parser.add_argument("--backends", nargs="+", choices=["c", "llvm"], default=["c", "llvm"])
args = parser.parse_args()
root = Path(__file__).resolve().parents[1]
fixtures = root / "tests/regressions/arena"
work = args.work_dir.resolve()
work.mkdir(parents=True, exist_ok=True)
env = {**os.environ, "TMPDIR": str(work)}
compiler = args.compiler.resolve()
records = []


def run(command, expected=0):
    result = subprocess.run(list(map(str, command)), cwd=work, env=env, capture_output=True,
                            text=True, timeout=60)
    records.append(dict(command=result.args, status=result.returncode,
                        stdout=result.stdout, stderr=result.stderr))
    (work / "results.json").write_text(json.dumps(records, indent=2) + "\n")
    assert result.returncode == expected, records[-1]
    return result


allocator = work / "allocator.o"
run([os.environ.get("CC", "clang"), "-std=c11", "-O0", "-fno-builtin", "-c",
     fixtures.parent / "legacy_runtime/failure_allocator.c", "-o", allocator])
reject = run([compiler, "check", fixtures / "moved.aeth", "-I", root / "stdlib"], expected=1)
assert "moved" in reject.stderr.split(".aeth:")[-1], reject.stderr
programs = (
    ("arena", fixtures / "frame.aeth", ["--link-object", allocator]),
    ("slots", fixtures.parent / "slots/lifecycle.aeth", ["--link-object", allocator]),
    ("panels", root / "examples/upgrade/panel_events.aeth", []),
)
for backend in args.backends:
    for opt in (0, 2):
        for name, source, link in programs:
            exe = work / f"{name}-{backend}-O{opt}"
            run([compiler, "build", source, "-I", root / "stdlib",
                 "--backend", backend, f"-O{opt}", *link, "-o", exe])
            run([exe])
        print(f"{backend} O{opt}: 240 frames, slot reuse and panel event dispatch passed")
