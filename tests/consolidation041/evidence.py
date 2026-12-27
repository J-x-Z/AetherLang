"""Export independent contrasts with sample counts and predeclared review thresholds.

Pass directories produced by cpu.py, passes.py or security_cost.py. CPU and
protection tables use process means for paired comparisons. The FP32 pass
study uses its predeclared within-process medians. Never combine runs.
"""
from collections import defaultdict
from pathlib import Path
import csv
import argparse
import json
from hashlib import sha256
from statistics import median, mean

from cpu import PROTOCOL, analyze, compare, checksum, stats


def data(file):
    return json.loads(file.read_bytes())


def paired(lhs,rhs):
    a,b=lhs["means"],rhs["means"]
    assert len(a)==len(b) and len(a)>=PROTOCOL["min_pairs"]
    return compare({"a":lhs,"b":rhs},"a","b")


def read_cpu(folder):
    meta=data(folder/"context.json")
    summary=data(folder/"summary.json")
    raw=defaultdict(list)
    for line in (folder/"raw.jsonl").read_text().splitlines():
        record=json.loads(line)
        raw[record["key"]].append(record)
    assert raw.keys()==summary.keys()
    for key,entry in summary.items():
        records=raw[key]
        assert len(records)==meta["pairs"]
        for i,r in enumerate(records):
            assert r["round"]==i
            assert sorted(r["order"])==sorted(meta["builds"])==sorted(r["results"])
            assert all(len(v["wall_ns"])==1+entry["work"][-1] for v in r["results"].values())
            for name,values in r["results"].items():
                backend=name.split("-")[-1]
                assert all(values["values"]==other["values"] for peer,other in r["results"].items()
                           if peer.endswith("-"+backend)), (key,name,i,"output drift")
        metrics=analyze(records,entry["work"][3])
        assert metrics==entry["stats"]
        for column,result in entry["pairs"].items():
            arms,be=column.split("-")
            a,b=(metrics[v+"-"+be] for v in arms)
            assert result==paired(a,b)
            yield ("cpu-"+meta["args"]["suite"],be,key,arms,a,b)


def metric(blocks,aggregate):
    times=[value for row,_ in blocks for value in row]
    by_process=[aggregate(row) for row,_ in blocks]
    rss=[r for _,r in blocks]
    return dict(ns=stats(times),means=by_process,peak_bytes=stats(rss) if all(rss) else None)


def read_passes(folder):
    report=data(folder/"results.json")
    name="fp32-state" if report["state"] else "fp32-sampled"
    for key,entry in report["cases"].items():
        arms={label:metric([(row["ns"],row["process"]["rss_bytes"]) for row in rows],median)
              for label,rows in entry["raw"].items()}
        for arm,v in arms.items():
            assert v["ns"]==entry["stats"][arm]["ns"]
        for label in sorted(arms.keys()-{"base"}):
            yield name,report["backend"],key,"base-"+label,arms["base"],arms[label]


def read_protection(folder):
    meta=data(folder/"summary.json")
    raw=[data(folder/f"runs-{i}.json") for i in range(meta["pairs"])]
    metrics={}
    for k,v in meta["timings"].items():
        blocks=[]
        for rpt in raw:
            r=rpt[k]
            if k.endswith(("-plain","-guard")):
                assert sha256(bytes(x[1] for x in r["rows"])).hexdigest()==meta["output"]
            trimmed=r["rows"][2 if k.endswith("-seal") else 4:]
            blocks.append(([x[0] for x in trimmed],r["process"]["rss_bytes"]))
        metrics[k]=metric(blocks,mean)
        assert metrics[k]["ns"]==v["ns"]
    for name in ("plain","guard","guard-seal","guard-ed","guard-pq"):
        yield "protection",meta["backend"],name,"CD",metrics["C-"+name],metrics["D-"+name]
    for arm in ("C","D"):
        yield "opt-in-cost",meta["backend"],arm,"plain-guard",metrics[arm+"-plain"],metrics[arm+"-guard"]


def export(folder):
    fn=read_cpu if (folder/"raw.jsonl").exists() else (
       read_passes if (folder/"results.json").exists() else read_protection)
    proof="raw.jsonl" if fn==read_cpu else "results.json" if fn==read_passes else "summary.json"
    pin=checksum(folder/proof)
    for suite,backend,key,contrast,a,b in fn(folder):
        report=paired(a,b)
        assert a["ns"]["n"]==b["ns"]["n"]
        out=dict(run=folder.name,suite=suite,backend=backend,workload=key,contrast=contrast,
                 pairs=len(a["means"]),observations_per_arm=a["ns"]["n"])
        for name,d in (("left",a),("right",b)):
            out.update({name+"_"+k+"_ns":d["ns"].get(k) for k in ("median","p95","p99")})
            out[name+"_rss_bytes"]=d["peak_bytes"]["median"] if d["peak_bytes"] else None
        for k in ("latency_drop_pct","throughput_gain_pct"):
            out[k]=report[k]["median"]
            for limit in ("min","max"):
                out[k+"_"+limit]=report[k][limit]
        out["p95_rise_pct"]=report.get("p95_rise_pct")
        out["rss_rise_pct"]=report.get("rss_rise_pct")
        alerts=[]
        if (out["p95_rise_pct"] or 0)>PROTOCOL["p95_regression_percent"]:
            alerts.append("p95")
        if (out["rss_rise_pct"] or 0)>PROTOCOL["peak_regression_percent"]:
            alerts.append("rss")
        if out["throughput_gain_pct"] < -PROTOCOL["throughput_regression_percent"]:
            alerts.append("throughput")
        yield dict(out,review=" ".join(alerts),source_sha256=pin)


def main():
    if not __debug__:
        raise SystemExit("assertions required")
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("folders",nargs="+",type=Path)
    p.add_argument("-o",type=Path,required=True)
    a=p.parse_args()
    assert len({f.name for f in a.folders})==len(a.folders)
    records=[r for f in a.folders for r in export(f)]
    assert records
    with a.o.open("x",newline="",encoding="utf-8") as out:
        writer=csv.DictWriter(out,fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)
    print(a.o,len(records),"rows",sum(bool(r["review"]) for r in records),"flagged for review")


if __name__=="__main__":
    main()
