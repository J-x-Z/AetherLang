"""Compare two JXZ executables against the same real SDK, unit cache and sources.

Both drivers build and link every time. The ABI and all file contents must agree,
including the tool key. The host time(1) peak is not a sum of concurrent RSS.
"""
import argparse
import json
import os
from pathlib import Path
import platform
from statistics import median
import sys
import tempfile

from jxz_stages import check_build, copy_fixture, sha

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engineering04"))
from measure import sample


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kit", type=Path, required=True)
    p.add_argument("--control", type=Path, required=True)
    p.add_argument("--candidate", type=Path, help="defaults to KIT/jxz-native")
    p.add_argument("--work-dir", required=True, type=Path)
    p.add_argument("--jobs", type=int, default=2, choices=range(1, 5))
    p.add_argument("--pairs", type=int, default=12, choices=range(6, 41, 2))
    a = p.parse_args()
    kit = a.kit.resolve(strict=True)
    programs = dict(before=a.control.resolve(strict=True),
                    after=(a.candidate or kit/"jxz-native").resolve(strict=True))
    a.work_dir.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="jxz-driver-", dir=a.work_dir.resolve()))
    print(out, flush=True)
    sources = copy_fixture(kit/"examples/verified", out/"verified")
    project = out/"verified/app"
    env = {k: v for k, v in os.environ.items()
           if k != "CC" and not k.startswith(("AETHER_", "AETHC", "JXZ_", "LLVM_SYS_"))}
    env.update(AETHER_BACKEND="llvm", AETHC=str(kit/"aethc-native"),
               AETHER_PATH=str(kit/"stdlib"), TMPDIR=str(out))
    files = {**programs, **{name: kit/name for name in (
        "aethc-native", "aether-cc", "llvm-select.sh", "manifest.json", "llvm/bin/clang")}}
    stamps = {k: sha(v) for k, v in files.items()}
    rows = []
    report = dict(schema="aether.jxz-drivers/1", host=platform.platform(),
                  tools=stamps, inputs=sources, jobs=a.jobs, pairs=a.pairs, rows=rows)
    dest = out/"report.json"
    warmup = 4
    # Prime the same cache with both drivers and both orders before measurement.
    for pair in range(a.pairs + warmup // 2):
        for label in (("before", "after") if pair % 2 == 0 else ("after", "before")):
            args = [programs[label], "build", "--frozen", "--release", "--incremental",
                    "--explain", f"--jobs={a.jobs}"]
            stdout, values = sample(args, cwd=project, env=env)
            row = dict(round=len(rows), warmup=len(rows)<warmup, arm=label,
                       mode="incremental", **values)
            check_build(row, project, env, stdout, a.jobs)
            for field in ("exe_sha256", "index_sha256"):
                if rows and row[field] != rows[0][field]:
                    raise ValueError("build identity changed: " + field)
            rows.append(row)
            dest.write_text(json.dumps(report, indent=2) + "\n")
    if stamps != {k: sha(v) for k, v in files.items()}:
        raise ValueError("tool image changed during comparison")
    measured = rows[warmup:]
    order = [{r["arm"]: r["ms"] for r in measured[i:i+2]}
             for i in range(0, len(measured), 2)]
    report["summary"] = dict(
        ms={k: median(r["ms"] for r in measured if r["arm"] == k) for k in programs},
        rss_bytes={k: median(r["rss_bytes"] for r in measured if r["arm"] == k)
                   if all(r["rss_bytes"] is not None for r in measured) else None for k in programs},
        wins=sum(pair["after"] < pair["before"] for pair in order),
        paired_drop_pct=median(100*(1-pair["after"]/pair["before"]) for pair in order))
    report["complete"] = True
    dest.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    main()
