"""Check an extracted toolchain through JXZ. No SDK or source checkout needed."""
import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def verify(directory, work, require_assets, device):
    suffix = ".exe" if os.name == "nt" else ""
    env = {k: v for k, v in os.environ.items() if not k.startswith("AETHER_")}
    env["PATH"] = str(directory) + os.pathsep + env.get("PATH", "")
    for name in ("jxz", "qisac", "vqrun", "vqsample", "vqobserve"):
        check((directory / (name + suffix)).is_file(), f"missing packaged {name}")
    for backend in set(require_assets + ([device] if device else [])):
        assets = directory / "runtime/device"
        provider = "metal.dylib" if backend == "metal" else ("vulkan.dll" if suffix else "vulkan.so")
        check((assets / provider).is_file(), f"missing {provider}")
        for name in ("vqpu", "pauli", "sample", "parity", "born", "branch"):
            adk = assets / f"{name}-{backend}.adk"
            with adk.open("rb") as f:
                check(f.read(4) == b"ADK1", f"invalid {adk}")

    def qisa(*args):
        return subprocess.check_output([directory / ("jxz" + suffix), "qisa", *args],
                                       cwd=work, env=env, timeout=90, text=True)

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
        scan = json.loads(qisa("observe", target, "spin.aqi", src / "two_spin.json"))
        check(scan["backend"] == target and len(scan["results"]) == 4, scan)
        for report in (shot, scan):
            check(report["retained"] == 0 and (report["submits"] > 0) == gpu, report)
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
    p.add_argument("--require-assets", choices=["metal", "vulkan"], action="append", default=[])
    p.add_argument("--device", choices=["metal", "vulkan"], help="also execute on a physical device")
    a = p.parse_args()
    with tempfile.TemporaryDirectory(prefix="aether qisa ") as temp:
        verify(a.directory.resolve(strict=True), Path(temp), a.require_assets, a.device)
