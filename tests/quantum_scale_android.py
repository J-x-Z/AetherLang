#!/usr/bin/env python3
"""Create an Android shell runner and validate its log with the desktop scale oracle."""

import argparse
import hashlib
import json
from pathlib import Path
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


def validate(directory, log):
    if not __debug__:
        raise RuntimeError("scale checks require assertions")
    manifest = (directory / "SHA256SUMS").read_bytes()
    files = set()
    for line in manifest.decode("ascii").splitlines():
        digest, name = line.split("  ")
        assert Path(name).name == name and name not in files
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
