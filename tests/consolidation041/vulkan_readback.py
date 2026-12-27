"""Paired 32 MiB readback test. Each pair uses the same buffer and GPU.

The executable checks every byte, guard words, cleanup and error paths.
Separate device initialization and verification from the timed read calls.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from quantum_scale import MIB, allowance, headroom, parse


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify(rows, vendor, staged, first, tight):
    if [row["type"] for row in rows] != ["device", *(["read"] * 18), "ok"]:
        raise ValueError("expected a warmup pair and eight measured pairs")
    if rows[-1]["remaining"] != 0 or rows[0]["id"] >> 32 != vendor:
        raise ValueError("device or cleanup mismatch")
    limit = (35 if tight else 48) * MIB
    if "held" not in rows[1]:
        raise ValueError("missing held bytes, rebuild the readback fixture with --cc")
    held = rows[1]["held"]
    if not 32 * MIB < held <= 34 * MIB:
        raise ValueError("resident data and metadata must leave room for the narrow window")
    observations = {1: [], 4: []}
    for index, row in enumerate(rows[1:-1]):
        r, arm = divmod(index, 2)
        m = 4 if (r + arm) % 2 == (1 - first) else 1
        size = 32 if r else 8
        length = size * MIB + (0 if r else 28)
        window = m * MIB
        room = limit - held
        # Each oversized window uses a 1 MiB reservation. As soon as the
        # remainder fits, it can be staged in one piece, including a short
        # partial tail. A separate fragment below 16 KiB is read directly.
        if window > room:
            whole = (length - room + MIB - 1) // MIB
            tail = length - whole * MIB
        else:
            whole, tail = divmod(length, window)
        extra = int(tail >= 16384)
        expected = dict(round=r, arm=arm, bytes=length, window=window, held=held,
                        copies=whole+extra if staged else 0,
                        staged=length-(0 if extra else tail) if staged else 0)
        if (any(row.get(k) != v for k, v in expected.items()) or
                not held <= row["peak"] <= limit or row["ns"] <= 0):
            raise ValueError(f"inconsistent read: {row}, expected {expected}")
        if r:
            observations[m].append(row["ns"])
    return [statistics.median(observations[m]) for m in (1, 4)]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kit", required=True, type=Path)
    p.add_argument("--work-dir", required=True, type=Path)
    p.add_argument("--vendor", required=True, type=lambda s: int(s, 16))
    p.add_argument("--readback", required=True, choices=("mapped", "staged"))
    p.add_argument("--backends", nargs="+", choices=("llvm", "c"), default=["llvm", "c"])
    p.add_argument("--sessions", type=int, default=6)
    p.add_argument("--tight", action="store_true", help="35 MiB cap forces smaller windows until the remainder fits")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--prebuilt", type=Path)
    g.add_argument("--cc", type=Path)
    a = p.parse_args()
    if not 0 < a.vendor <= 65535 or not 1 <= a.sessions <= 16:
        p.error("invalid vendor or session count")
    root, kit, out = Path(__file__).resolve().parents[1], a.kit.resolve(strict=True), a.work_dir.resolve()
    out.mkdir(parents=True, exist_ok=False)
    suffix = ".exe" if os.name == "nt" else ""
    compiler = kit / ("aethc.exe" if suffix else "aethc-native")
    provider = kit / "runtime/device" / ("vulkan.dll" if suffix else "vulkan.so")
    image = kit / "runtime/device/statevector-vulkan.adk"
    env = dict(os.environ, AETHER_VK_VENDOR=format(a.vendor, "x"), AETHER_PATH=str(kit/"stdlib"),
               TMP=str(out), TEMP=str(out), TMPDIR=str(out), MVK_CONFIG_LOG_LEVEL="1")
    for field in ("AETHER_VK_DEVICE", "AETHER_VK_INDEX"):
        env.pop(field, None)
    exe_dir = a.prebuilt.resolve(strict=True) if a.prebuilt else out
    if a.cc:
        cc = a.cc.resolve(strict=True)
        env["CC"] = str(cc)
        env["PATH"] = str(cc.parent) + os.pathsep + env["PATH"]
        obj = out / "timing.o"
        subprocess.run([cc, "-std=c11", "-O2", "-DAETHER_INSTALLED_LOADER", "-I", kit, "-c",
                        root/"regressions/compute/device_timing.c", "-o", obj], cwd=out, env=env, check=True)
        link = ["-l", "psapi"] if suffix else (["-l", "dl"] if sys.platform.startswith("linux") else [])
        for b in a.backends:
            subprocess.run([compiler, "build", Path(__file__).with_suffix(".aeth").resolve(), "--sysroot", kit,
                            "--cc", cc, "--backend", b, "-O2", "--link-object", obj, *link, "-o",
                            exe_dir / f"readback-{b}{suffix}"], env=env, cwd=out, check=True)
    report = dict(schema="aether.vulkan.readback/1", complete=False, platform=platform.platform(),
                  requested_heap=env.get("AETHER_VK_HEAP") or "default", vendor=a.vendor, path=a.readback,
                  provider=digest(provider), image=digest(image), manifest=digest(kit/"manifest.json"),
                  prebuilt=bool(a.prebuilt), tight=a.tight, runs=[])
    target = out / "report.json"
    for n in range(a.sessions):
        for b in a.backends[::(-1 if n % 2 else 1)]:
            exe = exe_dir / f"readback-{b}{suffix}"
            total, free = headroom()
            # 48 MiB queue, two 32 MiB host buffers and at least the same
            # driver reserve as quantum_scale.py (320 MiB), rounded up.
            if allowance(total, free, 512*MIB) < 448*MIB:
                raise RuntimeError("insufficient physical headroom")
            first = (n + a.backends.index(b)) % 2
            item = dict(backend=b, binary=digest(exe), session=n, first_large=first, free=free)
            report["runs"].append(item)
            start = time.monotonic_ns()
            r = subprocess.run([exe, provider, image, str(first+2*int(a.tight))], env=env, cwd=out, text=True,
                               capture_output=True, timeout=180)
            item.update(elapsed_ns=time.monotonic_ns()-start, exit=r.returncode, rows=parse(r.stdout))
            target.write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
            if r.returncode:
                raise RuntimeError(f"readback failed ({r.returncode}) {r.stderr[-512:]}")
            item["median_ns"] = verify(item["rows"], a.vendor, a.readback == "staged", first, a.tight)
            print(b, n, item["median_ns"], flush=True)
    report["complete"] = True
    target.write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")


if __name__ == "__main__":
    main()
