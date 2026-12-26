"""Recompute distributions and consistency checks from the checked-in M4 samples."""
from collections import defaultdict
from pathlib import Path
import csv
import gzip
import json
import hashlib
from benchmark import summarize, quantiles
from encode_pair import summarize as encoder_summary

DATA = Path(__file__).resolve().parents[2]/"docs/results/graphics04"


def read(name):
    return json.loads((DATA/name).read_bytes())


def rows(name):
    with (gzip.open if name.endswith(".gz") else open)(DATA/name, "rt", newline="") as stream:
        yield from csv.DictReader(stream)


def check():
    meta = read("bench.json")
    for name, digest in meta["source_sha256"].items():
        assert hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest() == digest, name
    samples, checksums = defaultdict(list), {}
    key = lambda row: tuple(row[k] for k in ("suite", "device", "width", "height", "case", "variant"))
    for raw in rows("samples.csv.gz"):
        task = (raw["width"], raw["height"], raw["case"])
        assert checksums.setdefault(task, raw["checksum"]) == raw["checksum"], task
        samples[key(raw)].append({k: v if k in ("case", "variant", "checksum", "fingerprint") else int(v)
                                  for k, v in raw.items() if k not in ("suite", "warmups")})
    assert len(checksums) == meta["scenarios"] == 40
    assert len(samples) == meta["configurations"] == 648
    assert sum(map(len, samples.values())) == meta["samples"] == 15124
    for summary in rows("summary.csv"):
        trial, = summarize(samples.pop(key(summary)))
        assert all(summary[k] == ("" if v is None else str(v)) for k,v in trial.items()), key(summary)
    assert not samples
    runs = read("rotation.json")["runs"]
    for limit, run in zip([50, 58], runs, strict=True):
        data = list(rows(f"metal-{limit}.csv.gz"))
        assert len(data) == run["completions"] == run["frames"] == 3000
        assert run["failures"] == 0 and run["pool_allocations"] == run["pool_reclaimed"] == 17
        assert max(int(row["used"]) for row in data) == run["pool_peak"] <= (limit<<20)
        assert sum(int(row["dispatches"]) for row in data) == run["dispatches"]
        assert [int(row["frame"]) for row in data] == list(range(1,3001))
        for field, times in [("gpu_ns",[int(row["gpu_ns"]) for row in data]),
                             ("input_to_callback_ns",[int(row["callback_ns"])-int(row["input_ns"]) for row in data])]:
            assert quantiles(times) == [run["timing"][field][k] for k in ("p50","p95","p99")]
    ref = read("regression.json")["differential"]
    for v in ref.values():
        assert (v["reference"] if "target" in v else v) == ref["image-c"]
    assert sum(1 for _ in rows("graph_bench.csv.gz")) == 6144
    assert len(read("profiles.json")["choices"]) == 40
    assert read("arm64-linux.json")["checksums"] == read("amd64-linux.json")["checksums"]
    draws = defaultdict(list)
    for row in rows("draw.csv"):
        draws[row["case"],row["path"]].append(int(row["wall"]))
        assert int(row["blit_bytes"]) == (int(row["pixels"])*4 if row["path"]=="compute-blit" else 0)
    assert len(draws) == 6 and all(len(v)==101 for v in draws.values())
    for group, ns in draws.items():
        print(*group, *quantiles(ns))
    assert hashlib.sha256((DATA/"point.csv").read_bytes()).hexdigest() == (
        "6c7b29d31ad3ad585d42cdd61cf7dc504c1803ed794ed53d63baf2127356e9c0")
    paired = defaultdict(list)
    for row in rows("point.csv"):
        group = row["case"], row["path"]
        assert group[1] in ("checked", "point")
        assert int(row["trial"]) == len(paired[group])
        assert int(row["pixels"]) == (64 if group[0]=="damage" else 1080)*1920
        assert int(row["temp_bytes"]) == int(row["blit_bytes"]) == 0
        paired[group].append([int(row[k]) for k in ("gpu","wall","cpu")])
    assert len(paired) == 6 and {k for k,_ in paired} == {"xrgb","hidpi","damage"}
    for group, timing in paired.items():
        assert len(timing)==302 and all(min(t)>0 for t in timing)
        print(*group, *(quantiles(list(ns)) for ns in zip(*timing)))
    enc = read("encode.json")
    assert enc["csv_sha256"] == hashlib.sha256((DATA/"encode.csv").read_bytes().replace(b"\r\n",b"\n")).hexdigest()
    assert enc["results"] == encoder_summary(DATA/"encode.csv")
    print("M4 graphics data verified")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("run without -O")
    check()
