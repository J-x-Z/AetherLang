"""Export independent contrasts with sample counts and predeclared review thresholds.

Pass directories produced by cpu.py, model.py, representations.py, passes.py
or security_cost.py. CPU and
protection tables use process means for paired comparisons. The FP32 pass
study uses its predeclared within-process medians. Never combine runs.
"""
from collections import defaultdict
from fractions import Fraction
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


def review(a, b):
    """Apply strict thresholds to recorded values before rounding percentages.

    For example, 2625/2500-1 is slightly larger than 0.05 in binary64.
    Keep receipts bit-for-bit reproducible and compare the ratios separately.

    >>> def cell(ns, rss, mean_ns):
    ...     return dict(ns=dict(p95=ns), peak_bytes=dict(median=rss), means=[mean_ns])
    >>> old = cell(2500, 100, 95)
    >>> review(old, cell(2625, 110, 100))
    ''
    >>> review(old, cell(2626, 111, 101))
    'p95 rss throughput'
    >>> review(old, cell(2624, 109, 99))
    ''
    """
    def exceeded(key, x, y):
        return 100 * Fraction(y) > (100 + PROTOCOL[key]) * Fraction(x)

    alerts = []
    if "p95" in a["ns"] and exceeded("p95_regression_percent", a["ns"]["p95"], b["ns"]["p95"]):
        alerts.append("p95")
    if a["peak_bytes"] and b["peak_bytes"] and exceeded(
            "peak_regression_percent", a["peak_bytes"]["median"], b["peak_bytes"]["median"]):
        alerts.append("rss")
    speeds = [Fraction(x) / Fraction(y) for x, y in zip(a["means"], b["means"])]
    if 100 * median(speeds) < 100 - PROTOCOL["throughput_regression_percent"]:
        alerts.append("throughput")
    return " ".join(alerts)


def read_cpu(folder):
    meta=data(folder/"context.json")
    if "matrix" in meta:
        yield from read_structures(folder,meta)
        return
    is_model="arms" in meta
    if is_model:
        from model import agree, probes
        work={name:(program,iters) for program,name,_,iters,_ in probes(meta.get("score_widths",False))}
    summary=data(folder/"summary.json")
    raw=defaultdict(list)
    for line in (folder/"raw.jsonl").read_text().splitlines():
        record=json.loads(line)
        raw[record["work" if is_model else "key"]].append(record)
    assert raw.keys()==summary.keys()
    for key,entry in summary.items():
        records=raw[key]
        assert len(records)==meta["pairs"]
        if is_model:
            program,iters=work[key]
            assert entry["iterations_per_sample"]==iters
            builds=[k for k,v in meta["builds"].items() if program in v["programs"]]
            suite,samples="model",25
        else:
            builds=meta["builds"]
            iters,samples=entry["work"][3],1+entry["work"][-1]
            suite="cpu-"+meta["args"]["suite"]
        for i,r in enumerate(records):
            assert r["round"]==i
            assert sorted(r["order"])==sorted(builds)==sorted(r["results"])
            assert all(len(v["wall_ns"])==samples for v in r["results"].values())
            if is_model:
                agree(r["results"],lambda v:(v["values"],v.get("parameters")))
                continue
            for name,values in r["results"].items():
                backend=name.split("-")[-1]
                assert all(values["values"]==other["values"] for peer,other in r["results"].items()
                           if peer.endswith("-"+backend)), (key,name,i,"output drift")
        metrics=analyze(records,iters)
        assert metrics==entry["stats"]
        for column,result in entry["pairs"].items():
            arms,be=column.split("-")
            a,b=(metrics[v+"-"+be] for v in arms)
            assert result==paired(a,b)
            yield (suite,be,key,arms,a,b)


def read_structures(folder,meta):
    from representations import summarize
    assert meta["measured"] and sorted(meta["builds"]["binaries"])==["C","D"]
    batch=meta.get("batch",1)
    assert 1<=batch<=256
    summary=data(folder/"summary.json")
    raw=defaultdict(list)
    for position,line in enumerate((folder/"raw.jsonl").read_text().splitlines()):
        row=json.loads(line)
        if meta.get("rotate"):
            cases=meta["matrix"]
            pair, pos=divmod(position,len(cases))
            expected=cases[(pos+1+pair//2)%len(cases)]
            assert row["pair"]==pair and row["key"]=="/".join(expected[:2])
        raw[row["key"]].append(row)
    assert raw.keys()==summary.keys()=={n+"/"+m for n,m,_,_ in meta["matrix"]}
    for index,(name,mode,err,_) in enumerate(meta["matrix"]):
        key=name+"/"+mode
        rows=raw[key]
        assert len(rows)==(1 if err else meta["rounds"])
        for i,row in enumerate(rows):
            assert row["seed"]==meta["seed"]+101*i and row["pair"]==i
            assert row["order"]==(["C","D"] if (index+i)%2==0 else ["D","C"])
            assert sorted(row["results"])==["C","D"]
            a,b=(row["results"][k] for k in "CD")
            if err:
                assert a["status"]==b["status"]=="rejected"
                continue
            assert len(a["wall_ns"])==len(b["wall_ns"])==meta["samples"]
            if batch>1:
                for arm in (a,b):
                    assert arm["wall_ns"]==[x["wall"]/batch for x in arm["blocks_ns"]]
                    assert arm["stages_ns"]["cpu"]==[x["cpu"]/batch for x in arm["blocks_ns"]]
            if a["selected"]==b["selected"]:
                assert a["semantic_sha256"]==b["semantic_sha256"], (key,i,"output drift")
        metrics=summarize(rows,["C","D"],True)
        assert metrics=={k:v for k,v in summary[key].items() if k!="inputs"}
        if metrics["comparable_costs"]:
            a,b=(metrics["arms"][k] for k in "CD")
            assert paired(a,b)==metrics["comparable_costs"]
            suite="structure" if batch==1 else f"structure-block-{batch}"
            yield suite,meta["backend"],key,"CD",a,b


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
        yield dict(out,review=review(a,b),source_sha256=pin)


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
