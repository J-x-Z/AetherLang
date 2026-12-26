#!/usr/bin/env python3
"""Byte-exact ADL1 replay and repeatable 256x256 band/ACK measurements."""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import platform
import struct
import subprocess

ROOT = Path(__file__).resolve().parents[2]
NATIVE = ROOT / "runtime/surface"


def run(*args, payload=None):
    p = subprocess.run(list(map(str, args)), input=payload, capture_output=True, timeout=120)
    if p.returncode:
        raise SystemExit(f"{Path(args[0]).name} returned {p.returncode}\n{p.stderr.decode(errors='replace')[-1500:]}")
    return p.stdout


def digest(data):
    return hashlib.sha256(data).hexdigest()


def measure(program, name, caps, writer):
    rows = csv.reader(run(program, "t", caps).decode().splitlines())
    data = {}
    for flags, scene, *fields in rows:
        trial, ops, ns, size, copies, moved = map(int, fields)
        writer.writerow((name, flags, scene, *fields))
        group = data.setdefault("batch" if int(flags) else "default", {})
        rec = group.setdefault(scene, dict(ops=ops, packet_bytes=size, copies=copies, copied_bytes=moved, times=[]))
        assert trial == len(rec["times"])+1 and size == rec["packet_bytes"] and copies == rec["copies"]
        rec["times"].append(ns/ops)
    assert len(data) == (2 if caps else 1)
    assert all(set(g) == {"repeat", "dirty", "full"} for g in data.values())
    for rec in (row for group in data.values() for row in group.values()):
        values = sorted(rec.pop("times"))
        assert len(values) == 200
        rec["ns"] = {f"p{p}": values[math.ceil(p*len(values)/100)-1] for p in (50, 95, 99)}
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--sdk", type=Path)
    source.add_argument("--compiler", type=Path)
    parser.add_argument("--legacy-lib", type=Path, help="optional pre-batch static library")
    parser.add_argument("--codec-prefix", type=Path)
    parser.add_argument("--work-dir", type=Path, required=True)
    args = parser.parse_args()
    out = args.work_dir.resolve()
    out.mkdir(exist_ok=True, parents=True)
    if any(out.iterdir()):
        parser.error("use an empty work directory")
    inc = args.sdk / "include" if args.sdk else NATIVE
    flags = ["-O3", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", inc]
    libs = []
    if args.codec_prefix:
        libs = ["-L", args.codec_prefix / "lib", "-llz4", "-lzstd"]
    archives = {}
    if args.legacy_lib:
        archives["legacy"] = args.legacy_lib
    if args.sdk:
        archives["sdk"] = args.sdk / "lib/libaether_delta.a"
    else:
        extra = ["-DADELTA_WITH_LZ4", "-DADELTA_WITH_ZSTD", "-I", args.codec_prefix / "include"] if args.codec_prefix else []
        run("cc", "-std=c11", "-O2", *extra, "-c", NATIVE / "delta_codec.c", "-o", out / "codec.o")
        for backend in ("llvm", "c"):
            obj = out / f"{backend}.o"
            run(args.compiler.resolve(), "build", ROOT / "stdlib/gfx_delta.aeth", "--sysroot", ROOT,
                "--backend", backend, "-O2", "--emit-obj", "-o", obj)
            archives[backend] = out / f"{backend}.a"
            run("ar", "rcs", archives[backend], obj, out / "codec.o")
    for name, archive in archives.items():
        run("cc", *flags, Path(__file__).with_suffix(".c"), archive, *libs, "-o", out / name)
    baseline = next(iter(archives))
    reference = run(out / baseline, "w", 0)
    first = next(k for k in archives if k != "legacy")
    bulk = run(out / first, "w", 16)
    report = {
        "arch": platform.machine(), "host": platform.system(),
        "workload": "256x256 XRGB, 16-pixel tiles, full / 16 rows / repeat. Plain bodies",
        "method": "16 warmups, 200 trials, nearest rank. Default/batch alternate within each new binary. Local encode/decode/ACK",
        "counts": "one operation per trial except repeats: 128 with committed stats per operation",
        "replay": "one initial key per scene and all warmup and timed packets regenerated outside timing",
        "frames_per_recording": 3+216*(1+1+128),
        "legacy_included": bool(args.legacy_lib),
        "default_sha256": digest(reference), "batch_sha256": digest(bulk), "builds": {},
    }
    with (out / "samples.csv").open("x", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(("build", "caps", "scene", "trial", "ops", "total_ns", "packet_bytes", "copies", "copied_bytes"))
        for name, archive in archives.items():
            exe = out / name
            if name != baseline:
                assert run(exe, "w", 0) == reference
            run(exe, "r", 0, payload=reference)
            # A receiver that did not negotiate the extension must refuse it.
            run(exe, "x", 0, payload=bulk[:4+struct.unpack_from("<I", bulk)[0]])
            entry = {"library_sha256": digest(archive.read_bytes())}
            if name != "legacy":
                if name != first:
                    assert run(exe, "w", 16) == bulk
                run(exe, "r", 16, payload=reference)
                run(exe, "r", 16, payload=bulk)
                run(exe, "g", 16)
            entry.update(measure(exe, name, 0 if name == "legacy" else 16, writer))
            report["builds"][name] = entry
    report["samples_sha256"] = digest((out / "samples.csv").read_bytes())
    path = out / "rows.json"
    path.write_text(json.dumps(report, indent=2, sort_keys=True)+"\n")
    print(path)


if __name__ == "__main__":
    main()
