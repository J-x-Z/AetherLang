"""Small repeatable timing experiment. No accelerator performance threshold."""
import json
from statistics import median
from device_support import ROOT


def bench(t, image, backend):
    t.run([t.cc, "-std=c11", "-O2", "-c", ROOT / "tests/regressions/compute/device_timing.c",
           "-o", t.out / "timing.o"])
    t.link[1] = t.out / "timing.o"
    exe = t.out / "vqpu-bench"
    t.build("tests/regressions/compute/vqpu_bench.aeth", exe, backend)
    report = {"workload": "fill_16q(0.41), full host vector and norm",
              "device": t.device, "host_backend": backend, "repeats": 31, "warmup": 3,
              "copy_units": "logical bytes through the API, not physical bus traffic"}
    for mode in ("fp64", "host", "legacy", "resident"):
        out = t.run([exe, t.provider, image, t.device, mode])
        rows = [line.split() for line in out.splitlines() if line.startswith(mode+" ")]
        assert len(rows) == 34
        assert all(int(row[9]) == 0 and abs(float(row[10])-1) < 2e-6 for row in rows)
        for row in rows:
            transfers, volume = map(int, row[11:13])
            assert 0 <= transfers <= int(mode == "resident") and volume == transfers * 524288
            assert int(row[5]) - transfers == dict(fp64=0, host=10, legacy=10, resident=1)[mode]
        elapsed = sorted(int(row[3]) for row in rows[3:])
        report[mode] = {
            "open_ns": int(rows[0][2]), "first_ns": int(rows[0][3]),
            "median_ns": median(elapsed), "p95_ns": elapsed[29],
            "throughput_per_s": round(31e9/sum(elapsed), 1),
            "wait_median_ns": median(int(row[4]) for row in rows[3:]),
            "transfer_submits": int(rows[-1][11]), "transfer_bytes": int(rows[-1][12]),
            **dict(zip(["submits", "upload_bytes", "download_bytes", "peak_bytes"], map(int, rows[-1][5:9]))),
        }
    (t.out/"bench.json").write_text(json.dumps(report, indent=2)+"\n")
    print("16q warm median ns", {m:r["median_ns"] for m,r in report.items() if isinstance(r, dict)})
