"""Check source identity, Unicode coordinates and complete output on large inputs."""
import argparse
import hashlib
import json
from pathlib import Path
import statistics
import subprocess

from measure import ROOT, checksum, sample


def identity(raw):
    data = json.loads(raw)
    ids = {s["id"] for s in data["symbols"]}
    assert len(ids) == len(data["symbols"])
    assert all(r["symbol"] in ids for r in data["references"])
    return dict(bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest(),
                definitions=len(ids), references=len(data["references"]))


def benchmark(args, result):
    tools = {"candidate": args.compiler}
    if args.reference_compiler:
        tools["reference"] = args.reference_compiler
    result["tools"] = {k: checksum(v) for k, v in tools.items()}
    workspace = ROOT/"examples/verified"
    mapping = [a for dep in ("queue", "shape")
               for a in ("--module", dep+"="+str(workspace/dep/"src/lib.aeth"))]
    apps = [("app", workspace/"app/src/main.aeth", mapping),
            ("jxz", ROOT/"jxz/src/main.aeth", []),
            ("compiler", ROOT/"src_aether/core/aethc.aeth", [])]
    for name, entry, flags in apps:
        if args.quick and name != "app":
            continue
        rows = {k: [] for k in tools}
        oracle = None
        for i in range(args.repeat + 1):
            order = list(tools.items())
            if i % 2:
                order.reverse()
            for k, compiler in order:
                raw, measurement = sample([compiler, "symbols", entry, "--sysroot", ROOT, *flags])
                if oracle is None:
                    oracle = identity(raw)
                assert len(raw) == oracle["bytes"] and hashlib.sha256(raw).hexdigest() == oracle["sha256"], (name,k,i)
                rows[k].append(measurement)
        result[name] = {**oracle, "warmup": 1, "samples": rows,
                        "median_ms": {k: statistics.median(s["ms"] for s in v[1:]) for k,v in rows.items()}}
        print(name, result[name]["median_ms"], flush=True)


def positions(args, result):
    # The first physical line crosses many anchor boundaries, including
    # non-BMP scalars. Every ref after the comment is a distinct program use.
    count = 750 if args.quick else 88_000
    name = args.work_dir/"索引.aeth"
    prefix = "fn main()->i32 {let 值:i32=2; /*😀*/"
    row = "值;"
    lines = [prefix + row*count, " /* 带𐐀的注释 */ 值}"]
    name.write_bytes(("\r\n".join(lines)+"\r\n").encode())
    raw, meta = sample([args.compiler, "symbols", name])
    if not args.quick:
        assert len(raw) > 16*1024**2
    data = json.loads(raw)
    keys = [s["id"] for s in data["symbols"] if s["name"] == "值"]
    assert len(keys) == 1
    sites = [r["location"] for r in data["references"] if r["symbol"] == keys[0]]
    assert len(sites) == count+1
    seen = set()
    base = len(prefix.encode())
    stride = len(row.encode())
    for loc in sites:
        if loc["line"] == 1:
            i,r = divmod(loc["start"]-base,stride)
            assert r == 0 and 0 <= i < count and i not in seen
            seen.add(i)
            column = len(prefix) + len(row)*i
        else:
            assert loc["line"] == 2
            column = lines[1].index("值")
            assert loc["start"] == len((lines[0]+"\r\n"+lines[1][:column]).encode())
        assert loc["column"] == column+1 and loc["end_column"] == column+2
        # Each line has exactly one preceding supplementary character.
        assert loc["utf16_column"] == column+1 and loc["end_utf16_column"] == column+2
        assert loc["end"]-loc["start"] == 3
    assert len(seen) == count
    result["wide"] = dict(**meta, **identity(raw), source=checksum(name))
    if not args.quick:
        name = args.work_dir/"over.aeth"
        name.write_text("fn main()->i32{let x:i32=1;"+"x;"*262145+"x}")
        proc = subprocess.run([args.compiler, "symbols", name], capture_output=True, timeout=45)
        assert proc.returncode == 1 and not proc.stdout and b"symbol index exceeded" in proc.stderr
        result["limit"] = dict(source=checksum(name), exit=proc.returncode, output_bytes=0)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler", type=Path, required=True)
    p.add_argument("--reference-compiler", type=Path)
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--quick", action="store_true")
    args = p.parse_args()
    if args.repeat < 1 or args.repeat > 30:
        p.error("choose 1–30 measured trials")
    args.work_dir.mkdir(parents=True,exist_ok=True)
    result = {}
    positions(args, result)
    benchmark(args, result)
    (args.work_dir/"symbols.json").write_text(json.dumps(result, indent=2)+"\n")


if __name__ == "__main__":
    main()
