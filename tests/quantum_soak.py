#!/usr/bin/env python3
"""Run autonomous feedback and fault isolation on a real device session."""

import argparse
import json
from pathlib import Path
import sys

from device_support import ROOT, Tools, options


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    options(parser)
    parser.add_argument("--cycles", type=int, default=32)
    parser.add_argument("--seconds", type=int, default=0, help="minimum wall time per code generator")
    parser.add_argument("--bin-dir", type=Path)
    a = parser.parse_args()
    if not __debug__ or not a.device or not 8 <= a.cycles <= 1_000_000 or not 0 <= a.seconds <= 3600:
        parser.error("require --device, assertions, 8..1000000 cycles and 0..3600 seconds")
    t = Tools(a)
    image = t.quantum_kernel("vqpu")
    if a.device == "metal" and sys.platform == "darwin":
        # Poll the provider from a plain C process with no ambient autorelease pool.
        probe = t.out / "metal-caps"
        t.run([t.cc, "-O2", "-std=c11", "-I", t.sysroot,
               ROOT / "tests/regressions/compute/metal_caps.c", t.loader, "-o", probe])
        print(t.run([probe, t.provider]).strip(), flush=True)

    obj = t.out / "timing.o"
    flags = ["-DAETHER_INSTALLED_LOADER", "-I", t.sysroot] if a.bin_dir else []
    t.run([t.cc, "-O2", "-std=c11", "-DVQB_FAULT_TEST", *flags, "-c",
           ROOT / "tests/regressions/compute/device_timing.c", "-o", obj])
    t.link = ["--link-object", obj]
    if sys.platform != "darwin":
        t.link += ["-l", "psapi" if sys.platform == "win32" else "dl"]
    for backend in a.backends:
        app = t.out / ("watch-" + backend)
        t.build("tests/regressions/compute/vq_watch.aeth", app, backend)
        log = t.run([app, t.provider, image, a.device, a.cycles, a.seconds],
                    timeout=max(180, a.seconds*2 + 60, a.cycles//5))
        assert log.count("isolation nth=") == 4 and "isolation nth=2 code=7 retained=0" in log
        line, = (s for s in log.splitlines() if s.startswith("soak "))
        row = {k: int(v) for k, v in (x.split("=") for x in line.split()[1:])}
        n = row["cycles"]
        assert n >= a.cycles and row["elapsed_ns"] >= a.seconds*10**9
        assert row["trajectories"] == 8*n and row["feedback"] == 448*n
        assert row["restores"] == row["cancels"] == n and row["retained"] == 0
        assert row["submits"] == 6*n and row["passes"] == 68*n
        assert 0 < row["peak"] <= 16*(1 << 20)
        assert row["rss_peak"] >= row["rss_warm"] > 0
        (t.out / f"soak-{backend}.json").write_text(json.dumps(row, indent=2) + "\n")
        print(a.device, backend, line, "faults=4", flush=True)


if __name__ == "__main__":
    main()
