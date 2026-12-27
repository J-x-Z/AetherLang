#!/usr/bin/env python3
"""Budgeted state-vector, concurrent grid and compact-engine acceptance."""

import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import platform
import re
from statistics import median
import subprocess
import sys
import time

from device_support import ROOT, Runner, Tools, options

MIB = 1 << 20
REQUIRED = (*range(1, 9), 12, 16, 17, 20, 22)
PRESSURE = (24, 26, 28)
CPU_DEPTH = {16: 384, 20: 160, 22: 128}
EQUAL = ((22, 1), (16, 64), (14, 256), (12, 1024))
DEVICE_BACKENDS = {"metal": 2, "vulkan": 3, "cuda": 4}


def headroom():
    """Physical headroom only. Never count swap or compressed pages as available."""
    if sys.platform == "darwin":
        vm = subprocess.check_output(["vm_stat"], text=True)
        size = int(re.search(r"page size of (\d+)", vm)[1])
        page = {k: int(n) * size for k, n in re.findall(r"^([^:]+):\s+(\d+)", vm, re.M)}
        available = page["Pages free"] + min(page["Pages inactive"], page["File-backed pages"])
        status = subprocess.check_output(["memory_pressure", "-Q"], text=True)
        physical = int(re.search(r"system has (\d+)", status)[1])
        percent = int(re.search(r"free percentage: (\d+)", status)[1])
        if percent < 20:
            available = 0
        level = subprocess.run(
            ["sysctl", "-n", "kern.memorystatus_vm_pressure_level"], capture_output=True, text=True
        )
        if not level.returncode and level.stdout.strip() not in ("0", "1"):
            available = 0
    elif sys.platform.startswith("linux"):
        mem = Path("/proc/meminfo").read_text()
        physical, available = [
            1024 * int(re.search(rf"^{field}:\s+(\d+)", mem, re.M)[1])
            for field in ("MemTotal", "MemAvailable")
        ]
        # Respect a smaller container or service cgroup, including ancestors.
        base = Path("/sys/fs/cgroup")
        paths = {base}
        for row in Path("/proc/self/cgroup").read_text().splitlines():
            if row.startswith("0::"):
                current = base / row[3:].lstrip("/")
                paths.update(p for p in [current, *current.parents] if base in p.parents)
        for path in paths:
            for cap in ("memory.max", "memory.high"):
                limit = path / cap
                if limit.exists() and (n := limit.read_text().strip()).isdigit():
                    physical = min(physical, int(n))
                    available = min(available, int(n) - int((path / "memory.current").read_text()))
    elif os.name == "nt":

        class Memory(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_uint32),
                ("load", ctypes.c_uint32),
                ("values", ctypes.c_uint64 * 7),
            ]

        mem = Memory()
        mem.length = ctypes.sizeof(mem)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
            raise RuntimeError("GlobalMemoryStatusEx")
        physical, available = mem.values[0], mem.values[1]
    else:
        raise RuntimeError("No reliable physical memory probe on this platform")
    return physical, max(0, available)


def allowance(total, available, ceiling):
    # Hold back 1-2 GiB on normal hosts and another third of the remainder.
    reserve = min(2048 * MIB, max(256 * MIB, total // 10))
    return max(0, min(total // 4, (available - reserve) * 2 // 3, ceiling))


def estimate(kind, q, count):
    """Conservative simultaneous byte estimates. Each case runs in a fresh process."""
    states = (1 << q) * count if q else 0
    live = states * 8
    gpu = kind in ("full", "deep", "analytic", "tasks", "swap")
    snapshot = live if kind == "tasks" else 0
    if not gpu:
        live = 0
    # At most 1024 workers per wide trajectory up to 28 wires. Include
    # cursors, readouts, matrix/instruction parking, driver padding and meta.
    width = max(1024, 1 << max(q - 18, 0)) if q > 16 else 1
    frames = count * width * 2688 if gpu else 0
    queue = live + snapshot + frames + 8 * MIB if gpu else 0
    host = {
        "joint": 96 * MIB + 32,
        "compact": 8 * MIB,
        "cpu": states * 32 + (1 << ((q + 1) // 2)) * 32,
        "full": states * 16,
        "deep": states * 16,
        "swap": states * 16,
        "analytic": (1 << ((q + 1) // 2)) * 32,
        "tasks": 0,
    }["cpu" if kind == "cpu-depth" else kind]
    # Charges deliberately overlap. The image loader, 1 MiB read windows,
    # host executable, compiled pipeline and provider can coexist. Do not
    # double-count mapped storage on UMA or infer a dedicated VRAM heap.
    overhead = (320 if gpu else 96) * MIB
    return dict(
        state=live,
        checkpoint=snapshot,
        control=frames,
        queue=queue,
        host=host,
        overhead=overhead,
        combined=queue + host + overhead,
        largest=max(live + snapshot, frames),
    )


def denial(plan, budget, caps):
    if plan["combined"] > budget:
        return f"combined {plan['combined']} exceeds safe host budget {budget}"
    if plan["queue"]:
        if 0 < caps["max_buffer"] < plan["largest"]:
            return "device buffer limit"
        for name in ("available", "heap"):
            if caps[name] and plan["queue"] > caps[name] // 2:
                return f"device {name} reserve"
    return ""


def parse(output):
    rows = []
    for line in output.splitlines():
        row = {"type": line.split()[0]}
        for k, v in re.findall(r"(\w+)=([^ ]+)", line):
            try:
                row[k] = int(v) if v.isdigit() else float(v)
            except ValueError:
                row[k] = v
        if " name=" in line:
            row["name"] = line.split(" name=")[-1]
        rows.append(row)
    return rows


def cases(a):
    if not a.only or "core" in a.only:
        yield "joint", 0, 1
        yield "compact", 0, 1
        for q in REQUIRED:
            yield "cpu", q, 1
        for q in CPU_DEPTH:
            yield "cpu-depth", q, 1
    if not a.device:
        return
    if not a.only or "dense" in a.only:
        for q in REQUIRED:
            yield "deep" if q == 22 else "full", q, 1
        for q in (8, 16, 22):
            yield "swap", q, 1
    if not a.only or "tasks" in a.only:
        # Two banks of two full states exercise the 128 MiB limit and
        # interleaved per-trajectory reductions after checkpoint/resume.
        for q, g in (*EQUAL, (17, 4), (22, 2)):
            yield "tasks", q, g
    if a.mode == "stress" and (not a.only or "pressure" in a.only):
        for q in a.pressure_qubits:
            yield "analytic", q, 1


def feedback(t, qc, q):
    # Compile the same Aether program with the declared top wire adjusted.
    src = (t.sysroot / "examples/vqpu/scale_feedback.aeth").read_text()
    assert "qreg(22)" in src and src.count("[21]") >= 3
    source = t.out / f"feedback-{q}.aeth"
    source.write_text(src.replace("qreg(22)", f"qreg({q})").replace("[21]", f"[{q - 1}]"))
    image = source.with_suffix(".aqi")
    t.run([qc, "build", source, image])
    return image


def verify(rows, kind, q, count, caps, plan):
    types = [r["type"] for r in rows]
    if kind == "joint":
        assert types == ["joint"]
        assert "11+11 CZ" in rows[0]["raw"] and "rollback=2 remaining=0" in rows[0]["raw"]
    elif kind == "compact":
        assert [r["q"] for r in rows] == [1024, 2048, 62, 256, 256]
        assert types == ["tableau", "tableau", "sparse", "mps", "mps"]
        for row in rows[:2]:
            assert (row["z_mismatch"], row["x_plus"], row["x_minus"]) == (0, 0, 1)
        assert rows[2]["support"] == 4096 and rows[2]["rollback"] == 1
        assert 0 <= rows[2]["max_l1"] < 1e-14 and 0 <= rows[2]["norm"] < 1e-12
        for approx, row in enumerate(rows[3:]):
            assert row["bond"] == 2 - approx and row["truncated"] == approx
            assert abs(row["loss"] - 0.25 * approx) < 1e-11 and 0 <= row["z_error"] < 1e-11
            assert abs(row["z_bias"] - 0.5 * approx) < 1e-11
    elif kind in ("cpu", "cpu-depth"):
        assert types == ["cpu"]
        assert rows[0]["q"] == q and rows[0]["amplitudes"] == 1 << q and 0 <= rows[0]["max_l1"] < 1e-12
        if kind == "cpu-depth":
            assert rows[0]["gates"] == CPU_DEPTH[q] and rows[0]["analytic_l1"] == -1
        elif q >= 3:
            assert 0 <= rows[0]["analytic_l1"] < 1e-12
    else:
        usage = rows[-1]
        assert rows[0]["id"] == caps["id"] and usage["type"] == "usage" and usage["retained"] == 0
        assert usage["q"] == q and rows[0]["backend"] == caps["backend"]
        assert usage["submits"] == usage["syncs"] and plan["state"] <= usage["peak"] <= plan["queue"]
        # Old prebuilt kits did only direct mapped reads.
        assert ("transfer_submits" in usage) == ("transfer_bytes" in usage)
        transfers = usage.get("transfer_submits", 0)
        volume = usage.get("transfer_bytes", 0)
        assert 0 <= transfers < usage["submits"] and volume <= usage["downloaded"]
        assert transfers * 16384 <= volume <= transfers * MIB
        if kind == "tasks":
            assert types == ["device", "tasks", "usage"]
            task = rows[1]
            assert task["q"] == q and task["groups"] == count == task["served"]
            assert 0 <= task["ones"] == task["branch1"] <= count and task["branch0"] + task["ones"] == count
            assert task["state_bytes"] == plan["state"] == task["snapshot_bytes"]
            assert task["scheduling_read"] == 0 and task["feedback_submits"] == 1
            # Golden first draws from uniform(731 + 494371 * row, 0) >= 0.5.
            assert task["ones"] == {1: 1, 2: 2, 4: 2, 64: 33, 256: 127, 1024: 483}[count]
            assert task["min_steps"] > 0 and 0 <= task["max_steps"] - task["min_steps"] <= 2
            assert task["cancelled"] == task["recovered"] == 1
        else:
            extra = 6 if kind == "deep" else 0
            assert types == ["device", "evolve", "layer"] + ["append", "layer"] * extra + ["usage"]
            assert rows[1]["stream"] == int(kind == "analytic") and rows[1]["state_bytes"] == plan["state"]
            layers = [r for r in rows if r["type"] == "layer"]
            # Recheck transported logs too, including nonfinite or missing metrics.
            for segment, row in zip(rows[1:-1:2], layers):
                assert segment["q"] == q and 0 < segment["gates"] == row["gates"]
                assert row["q"] == q and row["amplitudes"] == 1 << q
                for key in ("norm", "l2", "tv", "bins", "x", "y", "z", "pre_scale"):
                    assert 0 <= row[key] < 5e-6, (key, row)
                for key in ("max_abs", "max_prob"):
                    assert 0 <= row[key] < 2e-6, (key, row)
                assert 0 <= row["reduction"] < 1e-6
                assert 0 <= row["infidelity"] < 1e-10 and 0 <= row["ref_norm"] < 1e-10
            assert usage["downloaded"] >= len(layers) * plan["state"]
            if kind == "swap":
                assert layers[0]["gates"] == 7
            if kind == "deep":
                assert [r["gates"] for r in layers] == [29, 63, 64, 65, 128, 257, 384]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    options(parser, compiler_required=False, devices=tuple(DEVICE_BACKENDS))
    parser.add_argument(
        "--prebuilt", type=Path, help="trusted test programs and images, no compiler required"
    )
    parser.set_defaults(backends=["llvm"])
    parser.add_argument(
        "--bin-dir", type=Path, help="use installed compiler, libraries, provider and GPU images"
    )
    parser.add_argument("--qisac", type=Path)
    parser.add_argument("--vulkan-vendor", type=lambda s: int(s, 16),
                        help="select a PCI vendor (hex) and check each backend's actual device ID")
    parser.add_argument("--mode", choices=["acceptance", "stress"], default="acceptance")
    parser.add_argument("--only", nargs="+", choices=["core", "dense", "tasks", "pressure"])
    parser.add_argument(
        "--pressure-qubits",
        nargs="+",
        type=int,
        choices=[*PRESSURE, 29, 30],
        default=PRESSURE,
        help="select individual stress sizes or opt in above 28",
    )
    parser.add_argument("--repeat", type=int, choices=range(1, 32), default=1)
    parser.add_argument("--cap-mib", type=int, default=16384, help="extra ceiling, never overrides headroom")
    parser.add_argument("--strict-stress", action="store_true")
    a = parser.parse_args()
    if a.device == "cuda" and not (a.bin_dir or a.prebuilt):
        parser.error("CUDA requires a --bin-dir SDK with --bundle-cuda or --prebuilt with --provider")
    if a.vulkan_vendor is not None and (a.device != "vulkan" or not 0 < a.vulkan_vendor <= 0xffff):
        parser.error("--vulkan-vendor requires --device vulkan and a nonzero 16-bit PCI vendor")
    if a.bin_dir:
        if a.prebuilt:
            parser.error("--bin-dir builds test programs and cannot be used with --prebuilt")
        a.bin_dir = a.bin_dir.resolve(strict=True)
        a.compiler = a.compiler or a.bin_dir / ("aethc.exe" if os.name == "nt" else "aethc-native")
        a.qisac = a.qisac or a.bin_dir / ("qisac.exe" if os.name == "nt" else "qisac")
    if bool(a.prebuilt) == bool(a.compiler):
        parser.error("choose exactly one of --compiler and --prebuilt")
    if a.prebuilt and (a.qisac or a.devicec or a.spirv or (a.device and not a.provider)):
        parser.error("prebuilt runs use existing images and require --provider for a GPU")
    if a.cap_mib < 1 or (not a.device and (a.mode == "stress" or a.only and a.only != ["core"])):
        parser.error("GPU cases require --device and a positive cap")
    if a.mode != "stress" and (
        a.strict_stress or a.pressure_qubits != PRESSURE or a.only and "pressure" in a.only
    ):
        parser.error("use --mode stress for pressure cases")
    if not __debug__:
        parser.error("assertions required")
    assert allowance(16 << 30, 500 * MIB, 8 << 30) == 0
    assert estimate("tasks", 12, 1024)["state"] == estimate("tasks", 22, 1)["state"] == 32 * MIB
    assert denial(estimate("analytic", 28, 1), 1 << 30, {})
    t = Runner(a) if a.prebuilt else Tools(a)
    if a.vulkan_vendor is not None:
        t.env["AETHER_VK_VENDOR"] = format(a.vulkan_vendor, "x")
        t.env.pop("AETHER_VK_DEVICE", None)
        t.env.pop("AETHER_VK_INDEX", None)
    programs = a.prebuilt.resolve(strict=True) if a.prebuilt else t.out
    suffix = ".exe" if os.name == "nt" else ""
    report = dict(
        host=platform.platform(),
        device=t.device,
        mode=a.mode,
        required=list(REQUIRED),
        prebuilt=bool(a.prebuilt),
        binaries={},
        cases=[],
        passed=0,
        skipped=0,
        failed=0,
        blocked=0,
    )
    out = t.out / "scale.json"
    if a.device == "vulkan":
        report["heap_policy"] = t.env.get("AETHER_VK_HEAP") or "default"

    def save():
        out.write_text(json.dumps(report, indent=2) + "\n")

    def check(plan, caps):
        total, available = headroom()
        budget = allowance(total, available, a.cap_mib * MIB)
        return dict(total=total, available=available, budget=budget, reason=denial(plan, budget, caps))

    def identify(file):
        report["binaries"][file.name] = hashlib.sha256(file.read_bytes()).hexdigest()
        return file

    # A single process owns one workload. Build sequentially and re-probe
    # before every launch. Unknown memory or failed probes stop allocation.
    if a.prebuilt:
        if t.device:
            t.provider = a.provider.resolve(strict=True)
    else:
        include = []
        if a.bin_dir:
            identify(a.bin_dir / "manifest.json")
            identify(t.compiler)
            identify(a.qisac)
            include = ["-DAETHER_INSTALLED_LOADER", "-I", a.bin_dir]
        timing = t.out / "timing.o"
        t.run(
            [
                t.cc,
                "-std=c11",
                "-O2",
                *include,
                "-c",
                ROOT / "tests/regressions/compute/device_timing.c",
                "-o",
                timing,
            ]
        )
        t.link = ["--link-object", timing] + (
            [] if sys.platform == "darwin" else ["-l", "psapi" if os.name == "nt" else "dl"]
        )
        qc = a.qisac.resolve() if a.qisac else t.out / ("qisac" + suffix)
        if t.device and (not a.only or "tasks" in a.only) and not a.qisac:
            t.build("src_aether/core/qisac.aeth", qc, a.backends[0], link=False)
    if t.device:
        identify(t.provider)
        image = programs / f"vqpu-{t.device}.adk" if a.prebuilt else t.quantum_kernel("vqpu")
        report["kernel"] = hashlib.sha256(image.read_bytes()).hexdigest()
    for backend in a.backends:
        app = programs / (f"scale-{backend}" + suffix)
        if not a.prebuilt:
            t.build("tests/regressions/compute/grid_scale.aeth", app, backend)
        identify(app)
        assert "words32=ok" in t.run([app, "limits"])
        caps = {}
        if t.device:
            base = [app, t.provider, image, t.device]
            if check(dict(combined=320 * MIB, queue=0), {})["reason"]:
                raise RuntimeError("insufficient headroom for device initialization")
            caps = parse(t.run([*base, 1, 8 * MIB, "caps"]))[0]
            assert caps["backend"] == DEVICE_BACKENDS[a.device]
            if a.vulkan_vendor is not None:
                report["requested_vendor"] = a.vulkan_vendor
                assert caps["id"] >> 32 == a.vulkan_vendor, caps
            report.setdefault("devices", {})[backend] = caps
            report["caps"] = caps
        for kind, q, count in cases(a):
            plan = estimate(kind, q, count)
            record = dict(kind=kind, q=q, count=count, backend=backend, plan=plan, trials=[])
            report["cases"].append(record)
            if kind in ("joint", "compact"):
                unit = "joint22" if kind == "joint" else "scale_compact"
                exe = programs / (f"{unit}-{backend}" + suffix)
                if not a.prebuilt:
                    t.build(f"tests/regressions/vqpu/{unit}.aeth", exe, backend, link=False)
                identify(exe)
                cmd = [exe]
            elif kind in ("cpu", "cpu-depth"):
                cmd = [app, "cpu", q]
                if kind == "cpu-depth":
                    cmd.append(CPU_DEPTH[q])
            else:
                cmd = [*base, q, plan["queue"], kind]
                if kind == "tasks":
                    source = programs / f"feedback-{q}.aqi" if a.prebuilt else feedback(t, qc, q)
                    cmd.extend([count, identify(source)])
            record["cmd"] = list(map(str, cmd))
            runs = 1 if kind in ("joint", "compact", "analytic") else a.repeat
            for _ in range(runs):
                mem = check(dict(combined=plan["combined"], queue=0), {}) if kind == "analytic" else check(plan, caps)
                if kind == "analytic" and not mem["reason"]:
                    # Refresh changing heap usage after the preceding run.
                    # Keep the initial probe as a separate device identity.
                    fresh = parse(t.run([*base, 1, 8 * MIB, "caps"]))[0]
                    if any(fresh[k] != caps[k] for k in ("backend", "id", "max_buffer")):
                        raise RuntimeError("device changed between pressure cases")
                    caps = fresh
                    record["caps"] = fresh
                    mem = check(plan, caps)
                trial = dict(memory=mem)
                record["trials"].append(trial)
                save()
                if mem["reason"]:
                    key = "skipped" if kind == "analytic" and not a.strict_stress else "blocked"
                    report[key] += 1
                    record["status"] = key
                    print(key, backend, kind, count, q, mem["reason"], flush=True)
                    break
                start = time.monotonic_ns()
                try:
                    raw = t.run(cmd)
                    rows = parse(raw) if kind != "joint" else [{"type": "joint", "raw": raw}]
                    trial.update(elapsed_ns=time.monotonic_ns() - start, rows=rows)
                    verify(rows, kind, q, count, caps, plan)
                except (AssertionError, subprocess.TimeoutExpired, KeyError, IndexError) as exc:
                    trial["error"] = repr(exc)
                    record["status"] = "failed"
                    report["failed"] += 1
                    print("FAILED", kind, q, count, exc, flush=True)
                    break
            else:
                values = [x["elapsed_ns"] for x in record["trials"]]
                record["median_process_ns"] = median(values)
                record["status"] = "passed"
                report["passed"] += 1
                print("PASS", backend, kind, f"{count}x{q}", f"{median(values) / 1e6:.2f} ms", flush=True)
            save()
    print("scale", {k: report[k] for k in ("passed", "failed", "skipped", "blocked")}, out)
    return int(bool(report["failed"] or report["blocked"]))


if __name__ == "__main__":
    sys.exit(main())
