#!/usr/bin/env python3
"""Two identical builds per cell, synthetic phase readout and optional offline
FileVeil negative controls. Run with Python 3.10+, --kit DIR --work-dir DIR.
--fileveil must be the public binary pinned by tests/fileveil/reference.sh.
No signing keys, issuance, user data, or external study files are used.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
GROVER = ROOT / "examples/vqpu/grover.aeth"
READOUT = HERE / "mark.aeth"
CAPACITY = HERE.parent / "fileveil/capacity.aeth"
REFERENCE = CAPACITY.with_name("reference.sh")
TOOLS = ("aethc", "aethc-native")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def run(work, *cmd, env=None, ok=(0,)):
    p = subprocess.run(cmd, cwd=work, env=env, capture_output=True,
                       stdin=subprocess.DEVNULL, timeout=90)
    if p.returncode not in ok:
        raise RuntimeError((Path(cmd[0]).name, p.returncode, p.stderr[:900]))
    return p


def fixture():
    # Use every Walsh row as a positive. Keep all background draws, including
    # repeats and incidental matches. This models a single 16-bit readout only.
    rows = [sum(((x & k).bit_count() % 2) << x for x in range(16)) for k in range(16)]
    background = [int.from_bytes(hashlib.sha256(f"aether-041-control-{i}".encode()).digest()[:2],
                                 "little") for i in range(256)]
    inputs = rows + background
    data = b"".join(x.to_bytes(2, "little") for x in inputs)
    # Integer dot products provide a reference independent of gate simulation.
    expected = [[1 - (x ^ y).bit_count() / 8 for y in rows] for x in inputs]
    return data, expected, len(set(background))


def check_readout(stdout, expected):
    lines = stdout.splitlines()
    assert len(lines) == len(expected)
    counts = dict(correct_id=0, wrong_id=0, missed=0, false_positive=0, true_negative=0)
    error = 0.0
    for index, (line, amplitudes) in enumerate(zip(lines, expected)):
        parts = line.split()
        assert len(parts) == 17
        for got, target in zip(parts, amplitudes):
            delta = abs(float(got) - target)
            assert math.isfinite(delta) and delta <= 1e-12, (index, got, target)
            error = max(error, delta)
        observed = int(parts[-1])
        matches = [i for i, x in enumerate(amplitudes) if x > 0.6875]
        assert len(matches) <= 1 and observed == (matches or [-1])[0]
        if index < 16:
            result = "correct_id" if observed == index else "missed" if observed < 0 else "wrong_id"
        else:
            result = "false_positive" if observed >= 0 else "true_negative"
        counts[result] += 1
    assert counts["correct_id"] == 16
    return dict(counts=counts, max_abs_error=error)


def detect(cli, home, image):
    # Keyless structure-only check from tests/fileveil/controls.sh. Never pass
    # caller credentials or permission to execute the inspected binary.
    env = {k: str(home) for k in ("HOME", "TMPDIR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME")}
    env["PATH"] = "/usr/bin:/bin"
    before = sha(image.read_bytes())
    p = run(home, cli, "--json", "software", "detect", image, env=env, ok=(0, 4))
    r = json.loads(p.stdout)
    s = r["advanced"]["software"]
    assert r["result"] in ("partially_verified", "verified_within_scope")
    assert r["input_sha256"] == before == sha(image.read_bytes())
    assert s["action"] == "detect" and s["mode"] == "structure"
    assert s["network_used"] is False and s["execution_authorized"] is False
    b = s["binary"]
    return dict(exit=p.returncode, version=r["version"], result=r["result"], input_sha256=before,
                known=b["known_watermark"], packets=len(b["packets"]),
                network_used=s["network_used"], execution_authorized=s["execution_authorized"])


def build_pair(work, tool, root, backend, opt, strip, source, expected, cli):
    name = "program" if source == GROVER else "spectrum"
    dest = work / name
    image = work / "grover.aqi"
    args = [tool, "build", source, "--sysroot", root, "--backend", backend, f"-O{opt}"]
    if strip:
        args.append("--strip")
    row = dict(program=name, tool=tool.name, backend=backend, opt=opt, strip=strip, builds=[])
    for attempt in range(2):
        run(work, *args, "-o", dest)
        binary = dest.read_bytes()
        details = dict(binary_sha256=sha(binary), bytes=len(binary))
        if sys.platform == "darwin":
            run(work, "codesign", "--verify", "--strict", dest)
            sign = run(work, "codesign", "-dvv", dest).stderr.decode()
            details["identifier"] = re.search(r"^Identifier=(.+)$", sign, re.M)[1]
            details["strict_signature_valid"] = True
        if source == GROVER:
            stdout = run(work, dest, image).stdout
            assert re.fullmatch(rb"marked=5 probability=0\.94531250 instructions=[1-9][0-9]*\n", stdout)
            output = image.read_bytes()
            details.update(qisa_sha256=sha(output), stdout=stdout.decode().strip())
            capacity = json.loads(run(work, work / "capacity", image).stdout)
            assert image.read_bytes() == output and capacity["qubits"] == 3
            assert capacity["adjacent_candidates"] == (sum(capacity["excluded"].values())
                                                        + capacity["independent_local_pairs"])
            details["qisa_analysis"] = capacity
            image.unlink()
        else:
            stdout = run(work, dest, work / "tables").stdout
            details["synthetic"] = check_readout(stdout, expected)
            output = b""
        details["stdout_sha256"] = sha(stdout)
        if not attempt:
            first = (binary, stdout, output)
        else:
            row.update(whole_file_equal=binary == first[0], stdout_equal=stdout == first[1],
                       qisa_equal=output == first[2] if source == GROVER else None)
        row["builds"].append(details)
    if cli:
        row["fileveil_negative"] = detect(cli, work / "empty-home", dest)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kit", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--sysroot", type=Path)
    parser.add_argument("--fileveil", type=Path)
    a = parser.parse_args()
    if not __debug__:
        parser.error("assertions required")
    kit = a.kit.resolve(strict=True)
    root = (a.sysroot or (kit if (kit / "stdlib").is_dir() else ROOT)).resolve(strict=True)
    cli = a.fileveil.resolve(strict=True) if a.fileveil else None
    if cli:
        pin = re.search(r'check "\$FILEVEIL" ([a-f0-9]{64})', REFERENCE.read_text())[1]
        if sha(cli.read_bytes()) != pin:
            parser.error("FileVeil binary differs from tests/fileveil/reference.sh")
    a.work_dir.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="mark-", dir=a.work_dir.resolve()))
    print(out, flush=True)
    for var in ("AETHER_PATH", "AETHER_BACKEND", "AETHER_SYSROOT"):
        os.environ.pop(var, None)
    data, expected, distinct = fixture()
    rows = []
    report = dict(status="running", platform=platform.system(), machine=platform.machine(),
                  fileveil_sha256=pin if cli else None, fileveil_positive="not_tested",
                  scope="Synthetic signed amplitudes. Only unmarked native binaries go to FileVeil.",
                  inputs=dict(sha256=sha(data), positive=16, background=256, distinct_background=distinct),
                  tools={}, sysroot="kit" if root == kit else "checkout" if root == ROOT else "explicit",
                  sources={str(p.relative_to(ROOT)): sha(p.read_bytes())
                           for p in (Path(__file__).resolve(), GROVER, READOUT, CAPACITY, REFERENCE)},
                  stdlib={n: sha((root / "stdlib" / (n + ".aeth")).read_bytes())
                          for n in ("quantum", "qisa", "quantum_transform", "quantum_synthesis")},
                  rows=rows)

    def save():
        (out / "results.json").write_text(json.dumps(report, indent=2) + "\n")

    with tempfile.TemporaryDirectory(dir=out) as tmp:
        work = Path(tmp)
        os.environ["TMPDIR"] = tmp
        (work / "empty-home").mkdir()
        (work / "tables").write_bytes(data)
        run(work, kit / "aethc", "build", CAPACITY, "--sysroot", root, "--backend", "llvm",
            "-O2", "-o", work / "capacity")
        for name in TOOLS:
            tool = kit / name
            report["tools"][name] = dict(sha256=sha(tool.read_bytes()),
                                         version=run(work, tool, "--version").stdout.decode().strip())
            for backend in ("c", "llvm"):
                for opt, strip in ((0, False), (2, False), (3, False), (2, True)):
                    for source in (GROVER, READOUT):
                        rows.append(build_pair(work, tool, root, backend, opt, strip, source, expected, cli))
                        save()
    scans = [r["fileveil_negative"] for r in rows if "fileveil_negative" in r]
    positives = sum(s["known"] == "detected" for s in scans)
    negatives = sum(s["known"] == "not_detected" and s["packets"] == 0 for s in scans)
    summary = dict(pairs=len(rows), whole_file_equal=sum(r["whole_file_equal"] for r in rows),
                   stdout_equal=sum(r["stdout_equal"] for r in rows),
                   qisa_equal=sum(r["qisa_equal"] is True for r in rows),
                   qisa_pairs=sum(r["qisa_equal"] is not None for r in rows),
                   signatures_verified=sum(b.get("strict_signature_valid", False)
                                           for r in rows for b in r["builds"]),
                   fileveil=dict(scans=len(scans), true_negative=negatives, false_positive=positives,
                                 other=len(scans)-negatives-positives,
                                 distinct_files=len({s["input_sha256"] for s in scans})) if cli else None)
    report["summary"] = summary
    passed = (all(r["whole_file_equal"] and r["stdout_equal"] and r["qisa_equal"] is not False
                  and all(b.get("identifier", r["program"]) == r["program"] for b in r["builds"])
                  for r in rows) and (not cli or negatives == len(rows)))
    report["status"] = "passed" if passed else "failed"
    save()
    print(json.dumps(summary))
    return int(not passed)


if __name__ == "__main__":
    sys.exit(main())
