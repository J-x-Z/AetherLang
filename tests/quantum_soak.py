#!/usr/bin/env python3
"""Run autonomous feedback and fault isolation on a real device session."""

import argparse
import hashlib
import json
from pathlib import Path
import statistics
import subprocess
import sys

from device_support import ROOT, Tools, options


def records(log, kind):
    return [{k: int(v) for k, v in (x.split("=") for x in line.split()[1:])}
            for line in log.splitlines() if line.startswith(kind + " ")]


def trend(values):
    # The first four rebuilds exercise all fault paths and warm driver caches.
    warm = values[4:] or values
    n = min(5, len(warm))
    return dict(start=values[0], last=values[-1], peak=max(values),
                median_delta=statistics.median(warm[-n:]) - statistics.median(warm[:n]))


def mixed_report(log, seconds, cycles, metal):
    summary, = records(log, "mixed")
    sessions = summary["sessions"]
    rebuilt = records(log, "rebuild")
    traffic = records(log, "group")
    faults = records(log, "isolation")
    windows = records(log, "soak")
    assert summary["elapsed_ns"] >= seconds*10**9
    assert len(windows) == len(rebuilt) == len(faults) == sessions >= 5
    assert len(traffic) == sessions * 4
    assert faults[3]["nth"] == 2 and faults[3]["code"] == 7
    for i, r in enumerate(rebuilt):
        assert r["epoch"] == i and r["rss"] > 0
        assert r["before_close"] == r["metadata"] > 0
        assert 0 < r["peak"] <= 16*2**20 and faults[i]["retained"] == 0
        assert faults[i] == faults[i % 4]
        assert 0 < r["elapsed_ns"] <= summary["elapsed_ns"]
        if i:
            assert r["elapsed_ns"] > rebuilt[i-1]["elapsed_ns"]
        block = traffic[4*i:4*i+4]
        assert [g["count"] for g in block] == [1, 10, 50, 100]
        for g in block:
            assert g["epoch"] == i and g["charged"] > 0 and g["submitted"] > 0
            assert g["uploaded"] and g["downloaded"]
            if metal:
                assert 0 < g["active_bytes"] < 2**64-1 and g["idle_bytes"] < 2**64-1
                assert r["device_bytes"] < 2**64-1
    for row in windows:
        check_window(row, cycles, 0)
    summary.update(cycles=sum(w["cycles"] for w in windows),
                   feedback=sum(w["feedback"] for w in windows),
                   restored_tickets=len(traffic), old_keys=len(traffic)-1,
                   serviced=sum(g["count"] for g in traffic), lost_sessions=sessions,
                   reopens=sessions-1, task_bytes_left=max(r["before_close"]-r["metadata"] for r in rebuilt),
                   post_close_rss=trend([r["rss"] for r in rebuilt]),
                   post_close_metal=trend([r["device_bytes"] for r in rebuilt]) if metal else None)
    return summary


def check_window(row, cycles, seconds):
    n = row["cycles"]
    assert n >= cycles and row["elapsed_ns"] >= seconds*10**9
    assert row["trajectories"] == 8*n and row["feedback"] == 448*n
    assert row["restores"] == row["cancels"] == n and row["retained"] == 0
    assert row["submits"] == 6*n and row["passes"] == 68*n
    assert 0 < row["peak"] <= 16*(1 << 20)
    assert row["rss_peak"] >= row["rss_warm"] > 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    options(parser)
    parser.add_argument("--cycles", type=int, default=32)
    parser.add_argument("--seconds", type=int, default=0, help="minimum wall time per code generator")
    parser.add_argument("--bin-dir", type=Path)
    parser.add_argument("--mixed", action="store_true", help="interleave idle, suspension, batches, failure and reopen")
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
    metal = a.device == "metal" and sys.platform == "darwin"
    extra = []
    if metal and a.mixed:
        probe = t.out / "memory.dylib"
        t.run([t.cc, "-O2", "-fobjc-arc", "-dynamiclib", "-framework", "Metal",
               "-framework", "Foundation", ROOT / "tests/regressions/compute/vq_device_memory.m",
               "-o", probe])
        extra = ["--link-object", probe]
        flags.append("-DVQB_METAL_MEMORY")
    t.run([t.cc, "-O2", "-std=c11", "-DVQB_FAULT_TEST", *flags, "-c",
           ROOT / "tests/regressions/compute/device_timing.c", "-o", obj])
    t.link = ["--link-object", obj, *extra]
    if sys.platform != "darwin":
        t.link += ["-l", "psapi" if sys.platform == "win32" else "dl"]
    for backend in a.backends:
        app = t.out / ("watch-" + backend)
        t.build("tests/regressions/compute/vq_watch.aeth", app, backend)
        if a.mixed:
            path = t.out / f"mixed-{backend}.log"
            with path.open("w") as sink:
                p = subprocess.Popen([app, t.provider, image, a.device, str(a.cycles), str(a.seconds),
                                      "mixed"], env=t.env, cwd=ROOT, stdout=sink, stderr=subprocess.STDOUT)
                print(f"pid={p.pid} log={path}", flush=True)
                try:
                    status = p.wait(timeout=max(300, a.seconds*2 + 120, a.cycles))
                except BaseException:
                    p.kill()
                    p.wait()
                    raise
            log = path.read_text()
            assert status == 0, (status, log[-1024:])
            row = mixed_report(log, a.seconds, a.cycles, metal)
            row.update(pid=p.pid, device=a.device, backend=backend,
                       sha256={x.name:hashlib.sha256(x.read_bytes()).hexdigest()
                               for x in [app, t.provider, image, t.compiler, path]})
            (t.out / f"mixed-{backend}.json").write_text(json.dumps(row, indent=2) + "\n")
            print(json.dumps(row), flush=True)
            continue
        log = t.run([app, t.provider, image, a.device, a.cycles, a.seconds],
                    timeout=max(180, a.seconds*2 + 60, a.cycles//5))
        assert log.count("isolation nth=") == 4 and "isolation nth=2 code=7 retained=0" in log
        line, = (s for s in log.splitlines() if s.startswith("soak "))
        row = {k: int(v) for k, v in (x.split("=") for x in line.split()[1:])}
        check_window(row, a.cycles, a.seconds)
        (t.out / f"soak-{backend}.json").write_text(json.dumps(row, indent=2) + "\n")
        print(a.device, backend, line, "faults=4", flush=True)


if __name__ == "__main__":
    main()
