#!/usr/bin/env python3
"""Validate bounded Surface commits and exercise real shared images across two processes."""
import csv
import hashlib
import json
import os
from pathlib import Path
import platform
import sys

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent / "systems"))
from support import Check, ROOT, options


def measure(t, name, library, seconds):
    binary = t.out / (name + "-stress")
    path = t.out / (name + "-samples.csv")
    t.run(*t.cc, TESTS / "surface_stress.c", library, "-o", binary)
    result = json.loads(t.run(binary, seconds, path, timeout=seconds + 90))
    with path.open() as f:
        rows = list(csv.DictReader(f))
    assert result["rounds"] == len(rows)*64 and len(rows)>=8
    assert result["commits"] == result["windows"]*result["rounds"]
    assert result["callbacks"] + result["cancelled"] == result["commits"]
    assert result["bytes_checked"] == result["commits"]*256
    assert result["buffer_releases"] == 3*result["rounds"]
    assert result["elapsed_ns"] >= seconds*10**9 and not result["live_after_drain"]
    values = sorted(int(row["sampled_commit_ns"]) for row in rows)
    result["sample_count"] = len(rows)
    result["sampled_commit_ns"] = {f"p{p}": values[(len(values)*p-1)//100] for p in (50,95,99)}
    result["commits_per_second"] = result["commits"]*10**9/result["elapsed_ns"]
    result["pixel_bytes_per_second"] = result["bytes_checked"]*10**9/result["elapsed_ns"]
    return result


def main():
    parser = options(__doc__)
    parser.add_argument("--seconds", type=int, default=3, help="minimum duration per backend (0..3600)")
    parser.add_argument("--quick", action="store_true", help="512 producer rounds per backend")
    args = parser.parse_args()
    if not 0 <= args.seconds <= 3600:
        parser.error("--seconds must be in [0, 3600]")
    t = Check(args)
    if sys.platform=="darwin":
        t.env.setdefault("MACOSX_DEPLOYMENT_TARGET", "12.0")
    result = dict(host=platform.platform(), cc=t.run(t.cc[0],"--version").splitlines()[0],
                  sizes=[[1920,1080],[2560,1440],[3840,2160]], scales=[1,2], backends={})
    if t.sdk:
        example = t.sdk / "examples/surface.c"
        if not example.exists():
            example = t.sdk / "examples/surface/surface.c"
    else:
        result.update(compiler=t.run(t.compiler,"--version").strip(),
                      compiler_sha256=hashlib.sha256(t.compiler.read_bytes()).hexdigest())
        t.cc += ["-I", ROOT / "runtime/surface"]
        example = ROOT / "examples/surface/surface.c"
    for backend in t.backends:
        obj = t.library("surface","surface",backend)
        library = obj
        if not t.sdk:
            library = t.out / ("libaether_surface-" + backend + ".a")
            t.run(os.environ.get("AR","ar"), "rcs", library, obj, env={"ZERO_AR_DATE":"1"})
        check = t.out / (backend + "-check")
        client = t.out / (backend + "-client")
        t.run(*t.cc, TESTS / "surface.c", library, "-o", check)
        checks = json.loads(t.run(check))
        t.run(*t.cc, example, library, "-o", client)
        sample = t.run(client).strip()
        assert sample=="surface=77 damage=60x30 callback=42 released=91"
        stats = measure(t,backend,library,0 if args.quick else args.seconds)
        result["backends"][backend] = dict(checks=checks, sample=sample, stress=stats,
            library_sha256=hashlib.sha256(library.read_bytes()).hexdigest())
    t.save("surface",result)


if __name__=="__main__":
    main()
