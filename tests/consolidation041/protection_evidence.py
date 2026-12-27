"""Summarize scale.json and/or completed service_contrast.py runs without private paths.

Use the separate evidence.py for security_cost.py. No process is started here.
A smoke run never counts towards the hour or the measured build contrasts.
"""
import argparse
import gzip
import json
from pathlib import Path

from cpu import PROTOCOL, checksum, stats


def stream(folder):
    receipt = folder / "scale.json"
    r = json.loads(receipt.read_bytes())
    assert r["schema"] == "aether.stream-scale/2" and r["warmup_round"] == 0
    assert r["rounds"] >= PROTOCOL["min_pairs"] and sorted(r["programs"]) == ["after", "before"]
    sizes = sorted({row["bytes"] for row in r["measurements"]})
    assert sizes == [1048576, 17*1048576+7, 128*1048576+7]
    obs = {}
    for trial in r["measurements"]:
        key = (trial["bytes"], trial["round"], trial["arm"])
        assert key not in obs
        obs[key] = trial
    expected = [(n, i, arm) for i in range(r["rounds"]+1)
                for n in (sizes if i%2 else sizes[::-1])
                for arm in (("before", "after") if i%2 else ("after", "before"))]
    assert list(obs) == expected
    results = []
    for n in sizes:
        for mode in ("write", "read", "rotate", "read_new"):
            cell = dict(bytes=n, op=mode)
            for arm in ("before", "after"):
                rows = [obs[n, i, arm][mode] for i in range(1, r["rounds"]+1)]
                cell[arm] = dict(rss_bytes=stats([o["peak_rss_bytes"] for o in rows]),
                                 db_bytes=stats([o["db_bytes_after_close"] for o in rows]),
                                 ms=stats([o["ns"]/1e6 for o in rows]),
                                 MiB_s=stats([n*1e9/1048576/o["ns"] for o in rows]))
            cell["paired_gain_pct"] = stats([
                100*(obs[n, i, "before"][mode]["ns"]/obs[n, i, "after"][mode]["ns"]-1)
                for i in range(1, r["rounds"]+1)])
            results.append(cell)
    return dict(folder=folder.name, source_sha256=checksum(receipt), openssl=r["openssl"],
                programs=r["programs"], results=results)


def service(folder):
    names = ["report.json", "startup.json", "observations.jsonl", "requests.json.gz"]
    report, startup = (json.loads((folder/file).read_bytes()) for file in names[:2])
    assert report["schema"] == "aether.loopback-comparison/1" and report["passed"]
    assert not startup["passed"] and all(report[k] == v for k, v in startup.items() if k != "passed")
    samples = json.loads(gzip.decompress((folder/names[3]).read_bytes()))
    frames = [json.loads(line) for line in (folder/names[2]).read_text().splitlines()]
    p, resident = report["pairs"], report["residency"]
    assert resident["seconds"] == frames[-1]["elapsed_s"]
    assert all(a["elapsed_s"] < b["elapsed_s"] for a, b in zip(frames, frames[1:]))
    assert report["builds"]["D"]["tool"] == report["builds"]["G"]["tool"]
    assert sorted(samples) == sorted(report["labels"]) == ["C", "D", "G"]
    assert len(report["admission"]) == 3*(p+2)
    for i in range(p+2):
        group = report["admission"][3*i:3*i+3]
        assert all(v["round"] == i for v in group)
        assert "".join(v["arm"] for v in group) == report["orders"][(i-1)%6]
    n = resident["rounds"]
    probes = resident["cancel_cycles"]
    total = resident["requests_per_arm"]
    assert probes == (n+119)//120 and total == 2+n+2*probes
    result = dict(folder=folder.name, sources={f:checksum(folder/f) for f in names},
                  outputs=report["output_sha256"], labels=report["labels"], pairs=p,
                  complete_hour=resident["seconds"] >= PROTOCOL["soak_seconds"],
                  controls=p >= PROTOCOL["min_pairs"], frames=len(frames), startup={},
                  residency=resident)
    for arm, meta in report["builds"].items():
        cold = [row for row in report["admission"] if row["arm"] == arm and 1 <= row["round"] <= p]
        assert len(cold) == p
        assert all(x["exit"] == 0 and x["round"] == i for i,x in enumerate(meta["runs"]))
        runs = meta["runs"][1:]
        assert len(runs) == p
        result["startup"][arm] = dict(
            binary_sha256=meta["binary"], tool=meta["tool"], bytes=meta["bytes"],
            compile_ms=stats([x["ms"] for x in runs]), peak_bytes=stats([x["rss_bytes"] for x in runs]),
            **{k:stats([x[k] for x in cold]) for k in ("ready_ns", "rss_bytes", "infer_ns", "simulate_ns")})
        tail = resident["arms"][arm]
        assert tail["final"]["submitted"] == tail["final"]["released"] == total
        assert tail["final"]["status"] == "closed" and not tail["final"]["bytes"]
        for op,count in (("infer",(n+1)//2),("simulate",n//2)):
            data = samples[arm][op]
            assert len(data) == count and stats(data) == tail["latency_ns"][op]
        rss,handles = [],[]
        for f in frames:
            x = f["arms"][arm]
            c = x["counters"]
            assert c["submitted"] == c["reaped"] == c["ok"] + c["timeouts"] + c["cancelled"]
            assert not any(c[k] for k in ("active","running","bytes","errors"))
            rss.append(x["rss"])
            handles.append(x["handles"])
        assert c["submitted"] == total and c["timeouts"] == c["cancelled"] == probes
        assert tail["rss"] == dict(initial=rss[0], end=rss[-1], maximum_sampled=max(rss))
        assert tail["handles"] == [min(handles),max(handles)]
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--stream", type=Path)
    p.add_argument("--service", type=Path)
    p.add_argument("-o", type=Path, required=True)
    a = p.parse_args()
    if not __debug__ or not (a.stream or a.service):
        p.error("use normal Python with a completed --stream or --service directory")
    summary = {}
    if a.service:
        summary["service"] = service(a.service)
    if a.stream:
        summary["stream"] = stream(a.stream)
    with a.o.open("x", encoding="utf-8") as out:
        json.dump(summary, out, ensure_ascii=False, indent=2, allow_nan=False)
        out.write("\n")


if __name__ == "__main__":
    main()
