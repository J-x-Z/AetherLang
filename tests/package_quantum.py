"""Check an extracted toolchain through JXZ. No SDK or source checkout needed."""
import argparse
import hashlib
import struct
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile

BRANCH_MODES = {"metal": 13, "vulkan": 14, "cuda": 18}


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def package_environment(device, vendor=None, heap=None):
    # Keep the SDK isolated. The four Vulkan selectors describe the test hardware,
    # not a search path for other providers, kernels, or compilers.
    env = {k: v for k, v in os.environ.items() if not k.startswith("AETHER_")}
    if device == "vulkan":
        if vendor is None:
            for key in ("AETHER_VK_VENDOR", "AETHER_VK_DEVICE", "AETHER_VK_INDEX"):
                if os.environ.get(key):
                    env[key] = os.environ[key]
        else:
            env["AETHER_VK_VENDOR"] = format(vendor, "x")
        heap = heap or os.environ.get("AETHER_VK_HEAP") or "default"
        check(heap in ("default", "shared"), "invalid Vulkan heap")
        if heap == "shared":
            env["AETHER_VK_HEAP"] = heap
    return env


def selected_vulkan(run, env):
    gpu, = (c for c in run["candidates"] if c["engine"] == "vulkan")
    ident = gpu["device_id"]
    check(gpu["device"] and ident > 0, gpu)
    if "AETHER_VK_VENDOR" in env:
        check(ident >> 32 == int(env["AETHER_VK_VENDOR"], 16), ("wrong Vulkan vendor", gpu))
    if "AETHER_VK_DEVICE" in env:
        check(ident & 0xffffffff == int(env["AETHER_VK_DEVICE"], 16), ("wrong Vulkan device", gpu))
    return gpu


def verify(directory, work, require_assets, device, vendor=None, heap=None):
    suffix = ".exe" if os.name == "nt" else ""
    env = package_environment(device, vendor, heap)
    env["PATH"] = str(directory) + os.pathsep + env.get("PATH", "")
    meta = json.loads((directory / "manifest.json").read_bytes())
    for tool in ("aethc", "jxz"):
        printed = subprocess.check_output([directory / (tool + suffix), "--version"], cwd=work,
                                          env=env, text=True).split()
        check(printed[:2] == [tool, meta["version"]], printed)
    for name in ("jxz", "qisac", "vqrun", "vqsample", "vqobserve",
                 "aether-equiv", "aether-qplugins", "aether-schedule"):
        check((directory / (name + suffix)).is_file(), f"missing packaged {name}")
    for backend in set(require_assets + ([device] if device else [])):
        assets = directory / "runtime/device"
        provider = {"metal": "metal.dylib", "cuda": "cuda.so",
                    "vulkan": "vulkan.dll" if suffix else "vulkan.so"}[backend]
        check((assets / provider).is_file(), f"missing {provider}")
        kernels = ["vqpu", "pauli", "sample", "parity", "born", "branch", "statevector"]
        if tuple(map(int, meta["version"].split(".")[:2])) >= (0, 4):
            kernels.append("qlayer")
        for name in kernels:
            adk = assets / f"{name}-{backend}.adk"
            with adk.open("rb") as f:
                check(f.read(4) == b"ADK1", f"invalid {adk}")

    def qisa(*args):
        return subprocess.check_output([directory / ("jxz" + suffix), "qisa", *args],
                                       cwd=work, env=env, timeout=90, text=True)

    # Prove the packaged commands resolve each other without a source tree,
    # Python worker or a second Aether installation on PATH.
    math_src = directory / "examples/math"
    plugin = directory / ("aether-qplugins" + suffix)
    query = json.loads(subprocess.check_output([plugin, "query", "native"], cwd=work, env=env))
    check(query["python"] is False and query["loaded"] is True, query)
    source = work / "native request.json"
    source.write_bytes((math_src / "native.json").read_bytes())
    counts = work / "feedback.u64"
    counts.write_bytes(b"old")
    command = [plugin, "run", "native", source.name, "--binary"]
    report = json.loads(subprocess.check_output([*command, counts.name], cwd=work, env=env))
    raw = counts.read_bytes()
    check(report["sha256"] == hashlib.sha256(raw).hexdigest() and
          report["worker"]["python"] is False, report)
    # RY(pi/2) and CX produce correlated measurements. The conditional X
    # clears the second bit. Reusing the fixed seed also checks shot ordering.
    check(struct.unpack("<4Q", raw) == (2098, 1998, 0, 0), report)
    original = source.read_bytes()
    denied = subprocess.run([*command, "./" + source.name], cwd=work, env=env, capture_output=True)
    check(denied.returncode == 1 and source.read_bytes() == original, "input alias overwrote request")
    source.write_bytes(b"{")
    failed = subprocess.run([*command, counts.name], cwd=work, env=env, capture_output=True)
    check(failed.returncode == 1 and counts.read_bytes() == raw, "invalid request changed prior output")
    qisa("build", math_src / "phase.aeth", "phase.aqi", "0.7", "0.2")
    qisa("fold-bound", "phase.aqi", "folded.aqi")
    eq = json.loads(subprocess.check_output(
        [directory / ("jxz" + suffix), "equiv", "unitary", "phase.aqi", "folded.aqi", "absolute"],
        env=env, cwd=work, timeout=90))
    check(eq["status"] == "numerical" and eq["counterexample"] is None, eq)
    # At the first yield the amplitudes of 00 and 11 carry opposite RZ phases.
    c, s = math.cos(0.35), math.sin(0.35)
    cr, sr = math.cos(0.325/2), math.sin(0.325/2)
    expected_state = (c*cr, -c*sr, 0, 0, 0, 0, s*cr, s*sr)
    adapter_name = None
    for engine in ["cpu"] + ([device] if device else []):
        run = json.loads(qisa("schedule", "run", engine, "folded.aqi", "fp32",
                              "state.f32", "--checksum", "sha256"))
        state = (work / "state.f32").read_bytes()
        check(run["selected"] == engine and run["status"] == "ok" and not run["fallback"], run)
        check(run["output_sha256"] == hashlib.sha256(state).hexdigest(), run)
        check((run["samples"][0]["submits"] > 0) == (engine != "cpu"), run)
        values = struct.unpack("<8f", state)
        check(max(abs(x - y) for x, y in zip(values, expected_state)) < 2e-7, values)
        summary = {"native": report["sha256"], "equiv": eq["status"],
                   "statevector": engine, "output": run["output_sha256"]}
        if engine == "vulkan":
            adapter = selected_vulkan(run, env)
            adapter_name = adapter["device"]
            summary.update(device=adapter["device"], device_id=adapter["device_id"],
                           requested_heap=env.get("AETHER_VK_HEAP", "default"))
        print(json.dumps(summary))

    src = directory / "examples/vqpu"
    qisa("build", src / "bell_service.aeth", "bell.aqi")
    trace = qisa("run", "bell.aqi", "731", "1")
    check("live=0" in trace.splitlines()[-1].split(), "live allocations after Bell circuit")
    qisa("build", src / "two_spin.aeth", "spin.aqi", "0.1", "0.3")
    for target in ["cpu"] + ([device] if device else []):
        gpu = target != "cpu"
        engine = target + "-branch" if gpu else "blocks"
        shot = json.loads(qisa("sample", "--json", engine, "bell.aqi", "4096", "731", "6", "7", "1"))
        # The two measured bits must agree even after the basis switch.
        check(shot["backend"] == engine and shot["counts"] == [2098, 0, 0, 1998], shot)
        check(shot["mode"] == (BRANCH_MODES[target] if gpu else 1), shot)
        scan = json.loads(qisa("observe", target, "spin.aqi", src / "two_spin.json"))
        check(scan["backend"] == target and len(scan["results"]) == 4, scan)
        for report in (shot, scan):
            check(report["retained"] == 0 and (report["submits"] > 0) == gpu, report)
            if target == "vulkan":
                check(report["device"] == adapter_name, ("Vulkan device changed", report))
        # At theta = phi = 0 only ZI and ZZ contribute. Differentiate the
        # XX, YY and YX terms at the fixed 0.125 radian phase offset.
        row = scan["results"][0]
        expected = [-0.25, -1.25 * math.cos(0.125) + 0.375 * math.sin(0.125), 0]
        values = [row["energy"], *row["gradient"]]
        tol = 2e-6 if gpu else 1e-12
        check(len(values) == 3 and all(math.isclose(x, y, abs_tol=tol, rel_tol=0)
                                        for x, y in zip(values, expected)), row)
        print(json.dumps({"device": shot["device"], "counts": shot["counts"],
                          "energy": row["energy"], "gradient": row["gradient"],
                          "submits": [shot["submits"], scan["submits"]]}))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path, help="bin directory or extracted Windows bundle")
    p.add_argument("--require-assets", choices=tuple(BRANCH_MODES), action="append", default=[])
    p.add_argument("--device", choices=tuple(BRANCH_MODES), help="also execute on a physical device")
    p.add_argument("--vulkan-vendor", type=lambda s: int(s, 16),
                   help="pin the PCI vendor in hex, overriding Vulkan device and index selectors")
    p.add_argument("--vulkan-heap", choices=("default", "shared"))
    a = p.parse_args()
    if a.vulkan_vendor is not None and not 0 < a.vulkan_vendor <= 0xffff:
        p.error("--vulkan-vendor must be a nonzero 16-bit PCI vendor")
    if (a.vulkan_vendor is not None or a.vulkan_heap) and a.device != "vulkan":
        p.error("--vulkan-vendor and --vulkan-heap require --device vulkan")
    with tempfile.TemporaryDirectory(prefix="aether qisa ") as temp:
        verify(a.directory.resolve(strict=True), Path(temp), a.require_assets, a.device,
               a.vulkan_vendor, a.vulkan_heap)
