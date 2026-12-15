#!/usr/bin/env python3
"""Optional, isolated CUDA-Q tests. SDK tests require explicit plugin paths."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import struct
import subprocess
import time

root = Path(__file__).resolve().parents[1]
p = argparse.ArgumentParser(description=__doc__)
p.add_argument("--compiler", type=Path, required=True)
p.add_argument("--work-dir", type=Path, required=True)
p.add_argument("--backends", nargs="+", default=["c", "llvm"])
p.add_argument("--bridge", type=Path, action="append", default=[], help="actual v1 QPP or fp64 GPU plugin")
p.add_argument("--stim", type=Path, action="append", default=[])
p.add_argument("--custabilizer", type=Path, action="append", default=[])
args = p.parse_args()
work = args.work_dir.resolve()
work.mkdir(exist_ok=True, parents=True)
cc = os.environ.get("CC", "clang")
sdk = root / "runtime/cudaq"
mac = platform.system() == "Darwin"
ext = ".dylib" if mac else ".so"
env = {**os.environ, "TMPDIR": str(work)}
results = []


def run(cmd, expected=0, contains="", data=None):
    command = list(map(str, cmd))
    start = time.monotonic()
    r = subprocess.run(command, capture_output=True, input=data, timeout=90, cwd=work, env=env)
    elapsed = time.monotonic() - start
    output = r.stdout.decode(errors="replace") if data is None else r.stdout.hex()
    results.append(dict(command=command, status=r.returncode, stdout=output,
                        stderr=r.stderr.decode(errors="replace"), seconds=elapsed))
    (work / "results.json").write_text(json.dumps(results, indent=2))
    assert r.returncode == expected and contains in output, str(results[-1])[-1400:]
    return r.stdout


def executable(name, source, backend):
    path = work / f"{name}-{backend}"
    run([args.compiler.resolve(), "build", root / source, "--sysroot", root, "--backend", backend, "-O2", "-o", path])
    return path


broker = work / "aq-broker"
run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2", sdk / "broker.c", "-ldl", "-lm", "-o", broker])
doubles = []
for case in range(10):
    lib = work / f"mock-{case}{ext}"
    run([cc, "-std=c11", "-fPIC", "-dynamiclib" if mac else "-shared", "-I", sdk, f"-DCASE={case}",
         root / "tests/regressions/quantum/mock_provider.c", "-o", lib])
    doubles.append(lib)
# Direct hostile-wire cases must fail before loading any provider.
header = struct.pack("<8IQdQQ", 0x31505141, 1, 64, 1, 1, 0, 0, 0, 1, 0, 2, 41)
gate = struct.pack("<iIIId", 2, 0, 0, 0, 0.0)
missing = work / "absent"
for msg, status in [(header[:12], 43), (header, 43), (header + gate + b"!", 43),
                    (header + struct.pack("<iIIId", 8, 0, 0, 0, 0), 1),
                    (header + struct.pack("<iIIId", 2, 0, 0, 1, 0), 1),
                    (header + struct.pack("<iIIId", 2, 0, 0, 0, float("nan")), 1)]:
    r = run([broker, missing], data=msg)
    assert len(r) == 392 and struct.unpack_from("<iI", r, 12) == (status, 0)

for backend in args.backends:
    probe = executable("aqprobe", "tools/quantum/aqprobe.aeth", backend)
    client = executable("state", "tests/regressions/quantum/provider.aeth", backend)
    sampler = executable("clifford", "examples/quantum/clifford_sampling.aeth", backend)
    digest = hashlib.sha256(client.read_bytes()).hexdigest()
    run([client, missing, missing, "native"], contains="executed=0")
    run([client, broker, missing, "auto"], contains="fallback=40")
    run([client, broker, missing, "require"], 40, "executed=0")
    run([client, broker, missing, "gpu"], 40, "fallback=0")
    run([client, missing, missing, "auto"], 45, "fallback=0")
    run([probe, broker, doubles[0]], contains="legacy=1")
    run([client, broker, doubles[0], "require"], contains="placement=1")
    for case in (1, 2, 3, 4):
        run([client, broker, doubles[case], "require"], 41, "executed=0")
        run([client, broker, doubles[case], "auto"], contains="fallback=41")
    run([client, broker, doubles[5], "auto"], 42, "executed=1 fallback=0")
    run([client, broker, doubles[6], "timeout"], 46, "fallback=0")
    run([client, broker, doubles[7], "auto"], 44, "executed=1 fallback=0")
    run([client, broker, doubles[8], "compare"], 47, "executed=1")
    run([client, broker, doubles[9], "require"], 47, "executed=1")
    run([sampler, broker, doubles[0], "custabilizer"], 42, "status=42")
    for plugin in args.bridge:
        run([probe, broker, plugin.resolve()], contains="fp64_state=1")
        run([client, broker, plugin.resolve(), "compare"], contains="compared=1")
    for target, plugins in (("stim", args.stim), ("custabilizer", args.custabilizer)):
        other = "custabilizer" if target == "stim" else "stim"
        for plugin in plugins:
            plugin = plugin.resolve()
            run([probe, broker, plugin], contains=f"target={target}")
            run([sampler, broker, plugin, other], 42, "status=42")
            run([client, broker, plugin, "require"], 42, "executed=0")
            samples = run([sampler, broker, plugin, target], contains="flip_x=0.25")
            assert samples.count(b"shots=4096") == 3
            # Y0 X1 CX(0->1) X0. At p=1 both bare X gates cancel,
            # leaving Y0 CX(0->1). The controlled X must still execute.
            gates = b"".join(struct.pack("<iIIId", op, wire, 0, 0, 0.0)
                             for op, wire in ((3, 0), (2, 1), (8, 1), (2, 0)))
            for flip, expected in ((0, (256, 0, 0, 0)), (1, (0, 0, 0, 256))):
                request = struct.pack("<8IQdQQ", 0x31505141, 1, 64, 2, 2, 256,
                                      3 if target == "stim" else 4, 0, 4, flip, 4, 42)
                reply = run([broker, plugin], data=request + gates)
                assert struct.unpack_from("<iI", reply, 12) == (0, 1)
                assert struct.unpack("<4Q", reply[392:]) == expected
    run([client, broker, missing, "auto"], contains="fallback=40")
    assert hashlib.sha256(client.read_bytes()).hexdigest() == digest
print(f"{len(results)} provider checks, real state={len(args.bridge)} stim={len(args.stim)} custabilizer={len(args.custabilizer)}")
