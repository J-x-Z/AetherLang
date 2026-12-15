#!/usr/bin/env python3
"""Create an Android shell runner and validate its log with the desktop scale oracle."""

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import shutil

from quantum_scale import CPU_DEPTH, MIB, PRESSURE, ROOT, allowance, cases, denial, estimate, parse, verify

GROUPS = ("core", "dense", "tasks", "pressure")


def matrix(group):
    if group not in (*GROUPS, "acceptance", "stress"):
        raise ValueError("unknown scale group")
    return cases(
        argparse.Namespace(
            only=[group] if group in GROUPS else None,
            device="vulkan",
            mode="stress" if group in ("stress", "pressure") else "acceptance",
            pressure_qubits=PRESSURE,
        )
    )


def add_runner(directory):
    lines = []
    for group in GROUPS:
        for kind, q, n in matrix(group):
            plan = estimate(kind, q, n)
            depth = CPU_DEPTH[q] if kind == "cpu-depth" else 0
            fields = [group, kind, q, n, depth, plan["combined"], plan["queue"], plan["largest"]]
            lines.append(" ".join(map(str, fields)))
    (directory / "matrix.txt").write_bytes(("\n".join(lines) + "\n").encode("ascii"))
    shutil.copyfile(ROOT / "tests/regressions/compute/scale_android.sh", directory / "run.sh")


def features(directory, lines, report, files):
    from quantum_observe import verify as verify_observe
    from quantum_sample import branching_expected, uniform

    backend, caps = report["backend"], report["caps"]
    needed = {"two_spin.aqi", "two_spin.json", "bell_service.aqi", "four_banks.aqi",
              "joint-22.aqi", "noisy_clifford.aqi", "conditional.aqi"}
    needed.update(f"{n}-{backend}" for n in ("observe", "vqobserve", "vqsample", "transfer", "watch"))
    needed.update(f"runtime/device/{n}-vulkan.adk" for n in ("vqpu", "pauli", "sample", "parity", "born", "branch"))
    needed.add("runtime/device/vulkan.so")
    assert needed <= files, needed - files
    names = ("energy", "wide", "bell", "branch", "four_ref", "four", "joint", "noisy", "transfer", "watch")
    rows = {}
    marker = next(lines)
    for name in names:
        tag, label, total, free, budget, ok = marker.split()
        assert (tag, label, ok) == ("@feature", name, "1")
        assert 0 < int(free) <= int(total)
        assert allowance(int(total), int(free), 1024 * MIB) == int(budget) >= 832 * MIB
        assert caps["max_buffer"] >= 32 * MIB and caps["heap"] >= 128 * MIB
        assert not caps["available"] or caps["available"] >= 128 * MIB
        body = []
        for marker in lines:
            if marker.startswith("@"):
                break
            body.append(marker)
        data = "\n".join(body).strip()
        rows[name] = data if name in ("wide", "transfer", "watch") else json.loads(data)
        report["cases"].append(dict(name=name, available=int(free), budget=int(budget), output=rows[name]))
    assert marker == "@end 0" and not list(lines)
    bindings = json.loads((directory / "two_spin.json").read_bytes())["bindings"]
    verify_observe(rows["energy"], bindings, [0.1, 0.3, 0.125], True, "vulkan", 2)
    assert rows["energy"]["device"] == caps["name"]
    assert "observe q=22 terms=8 submits=1 passes=2 read=36" in rows["wide"]
    assert "replay q=22 runs=11 submits=22 read=108 matrices=10" in rows["wide"]
    assert "retained=0" in rows["wide"]
    for name, mode, shots, size in [
        ("bell", "vulkan", 4096, 4), ("four_ref", "blocks", 1021, 256),
        ("four", "vulkan-shared", 1021, 256), ("joint", "vulkan-shared", 1 << 20, 4),
        ("branch", "vulkan-branch", 33, 16), ("noisy", "vulkan-parity", 257, 8),
    ]:
        r = rows[name]
        assert r["backend"] == mode and r["device"] == ("CPU" if name == "four_ref" else caps["name"])
        assert not r["retained"] and r["shots"] == shots == sum(r["counts"])
        assert len(r["counts"]) == size and all(type(n) is int and n >= 0 for n in r["counts"])
        if mode != "blocks":
            assert r["submits"] > 0 and r["passes"] > 0
    for name, shots in (("bell", 4096), ("joint", 1 << 20)):
        ones = sum(uniform(731+i, 0) >= .5 for i in range(shots))
        assert rows[name]["counts"] == [shots-ones, 0, 0, ones]
    branch = rows["branch"]
    assert branch["counts"] == branching_expected(33, 0xfffffff0)
    assert (branch["forks"], branch["components"], branch["downloaded"]) == (5, 3, 84)
    assert rows["four"]["counts"] == rows["four_ref"]["counts"]
    assert (rows["four"]["widest"], rows["four"]["components"]) == (8, 4)
    assert (rows["joint"]["widest"], rows["joint"]["components"]) == (22, 1)
    assert rows["noisy"]["events"] > 0
    transfer = rows["transfer"]
    assert "logical=31 widest=3 components=2 state_bytes=96" in transfer and "rollback=ok" in transfer
    assert "grid=22 gates=65 amplitudes=4194304" in transfer and "transfer remaining=0" in transfer
    errors = [float(x) for x in re.findall(r"\berr=(\S+)", transfer)]
    assert len(errors) == 2 and all(math.isfinite(x) and 0 <= x < 1e-5 for x in errors)
    soak = rows["watch"]
    assert "cycles=32 trajectories=256 feedback=14336 restores=32 cancels=32" in soak
    assert "peak=" in soak and "retained=0" in soak.splitlines()[0]
    assert soak.count("isolation nth=") == 4 and "isolation nth=2 code=7 retained=0" in soak
    report["passed"] = len(rows)
    return report


def validate(directory, log):
    if not __debug__:
        raise RuntimeError("scale checks require assertions")
    manifest = (directory / "SHA256SUMS").read_bytes()
    files = set()
    for line in manifest.decode("ascii").splitlines():
        digest, name = line.split("  ")
        path = Path(name)
        assert name not in files and path.as_posix() == name and path.name not in ("", "..")
        assert path.parent in (Path("."), Path("runtime/device"))
        assert (directory / name).resolve().is_relative_to(directory.resolve())
        assert hashlib.sha256((directory / name).read_bytes()).hexdigest() == digest
        files.add(name)
    lines = iter(log.splitlines())
    marker, backend, group, sha = next(lines).split()
    assert marker == "@start" and backend in ("llvm", "c") and sha == hashlib.sha256(manifest).hexdigest()
    expected = {
        "run.sh",
        "matrix.txt",
        "vulkan.so",
        "vqpu-vulkan.adk",
        "pair-vulkan.adk",
        "last_lane-vulkan.adk",
    }
    expected.update(f"{name}-{backend}" for name in ("scale", "scale_compact", "joint22", "dispatch"))
    expected.update(f"feedback-{q}.aqi" for _, q, _ in matrix("tasks"))
    assert expected <= files, expected - files
    limits = parse(next(lines))[0]
    assert limits["type"] == "limits" and limits["words32"] == "ok"
    assert limits["live28"] == 8 << 28 and limits["wide30"] == 8 << 30
    caps = {}
    if group != "core":
        caps = parse(next(lines))[0]
        assert caps["type"] == "device" and caps["backend"] == 3 and caps["id"] and caps["name"]
        assert caps["max_buffer"] > 0 and caps["heap"] > 0 and caps["available"] >= 0
        if group in ("dense", "acceptance", "stress"):
            for _ in ("pair", "last_lane"):
                assert next(lines) == "Y|0> = i|1>"
                assert next(lines) == "device bounds fault quarantined retained=0"
    report = dict(
        backend=backend, group=group, manifest=sha, caps=caps, passed=0, skipped=0, blocked=0, cases=[]
    )
    if group == "features":
        return features(directory, lines, report, files)
    for kind, q, count in matrix(group):
        fields = next(lines).split()
        assert fields[:4] == ["@case", kind, str(q), str(count)], fields
        total, available, budget, ok = map(int, fields[4:])
        assert 0 < available <= total and allowance(total, available, 1024 * MIB) == budget
        plan = estimate(kind, q, count)
        reason = denial(plan, budget, caps)
        assert ok == int(not reason)
        record = dict(
            kind=kind,
            q=q,
            count=count,
            plan=plan,
            memory=dict(total=total, available=available, budget=budget, reason=reason),
        )
        report["cases"].append(record)
        if reason:
            status = "skipped" if kind == "analytic" else "blocked"
            record["status"] = status
            report[status] += 1
            continue
        body = []
        for line in lines:
            if line.startswith("@result "):
                break
            assert not line.startswith("@"), line
            body.append(line)
        else:
            raise ValueError(f"truncated case {kind} {q} {count}")
        _, code, start, end = line.split()
        assert code == "0" and int(end) >= int(start), (line, body[-2:])
        raw = "\n".join(body)
        rows = parse(raw) if kind != "joint" else [{"type": "joint", "raw": raw}]
        verify(rows, kind, q, count, caps, plan)
        if q:
            assert rows[-1]["q"] == q
        record.update(status="passed", elapsed_ns=int(end) - int(start), rows=rows)
        report["passed"] += 1
    assert next(lines) == f"@end {int(bool(report['blocked']))}" and not list(lines)
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kit", type=Path, required=True)
    p.add_argument("--log", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    result = validate(args.kit, args.log.read_text())
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print({k: v for k, v in result.items() if k not in ("cases", "manifest")})
    raise SystemExit(int(result["blocked"] != 0))
