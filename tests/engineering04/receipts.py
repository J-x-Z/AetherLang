"""Recalculate the published 0.4 study and latency summaries, offline.

This detects transcription and aggregation errors. It does not authenticate
the packager, replay a test, or prove that a recorded program is correct.
"""
import argparse
import collections
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
import statistics

ROOT=Path(__file__).resolve().parents[2]
STATUSES=("pass","fail","partial","blocked-device","unrun")


def sha(blob):
    return hashlib.sha256(blob).hexdigest()


def load_sets(path):
    catalog=json.loads((path/"catalog.json").read_bytes())
    assert catalog["schema"]=="aether.engineering04.measurements.1"
    data={}
    for name,meta in catalog["sets"].items():
        assert re.fullmatch(r"[a-z][a-z0-9-]*",name) and meta["file"]=="raw/"+name+".json.gz"
        assert 1<=meta["section"]<=12 and meta["description"]
        if "change" in meta:
            assert re.fullmatch(r"[0-9a-f]{40}",meta["change"])
        block=(path/meta["file"]).read_bytes()
        assert len(block)==meta["bytes"] and sha(block)==meta["sha256"],name
        payload=gzip.decompress(block)
        assert sha(payload)==meta["json_sha256"],name
        data[name]=json.loads(payload)
    assert set((path/"raw").glob("*.json.gz"))=={path/x["file"] for x in catalog["sets"].values()}
    return data


def training(t,curves):
    frozen=(ROOT/"examples/learning/protocol.json").read_bytes()
    config=json.loads(frozen)
    assert t["protocol_sha256"]==sha(frozen) and t["protocol"]==config
    assert not t["quick"] and config["data"]["sizes"]==[128,48,128]
    runs={r["key"]:r for r in t["results"]}
    seeds=config["seeds"]
    assert len(seeds)==len(set(seeds))==5 and config["tuning_trials"]==0
    kinds=[(task,name) for task in (1,2) for name in config["classifiers"]]+[(3,"cnn"),(4,"attention")]
    expected={f"{task}-{name}-{seed}" for task,name in kinds for seed in seeds}
    assert len(t["results"])==len(runs)==70 and set(curves)==set(runs)==expected
    epochs=0
    for key,row in runs.items():
        task,name,seed=row["task"],row["variant"],row["seed"]
        assert key==f"{task}-{name}-{seed}"
        logs=curves[key]
        fit=dict(row["fit"])
        if name=="mlp-time":
            paired=runs[f"{task}-hybrid-{seed}"]["fit"]["fit_ns"]
            assert fit.pop("requested_ns")==paired and fit["fit_ns"]>=paired>0
            assert fit.pop("ratio")==fit["fit_ns"]/paired
            if fit["epoch"]>1:
                assert logs[-3]["fit_ns"]<paired
        else:
            assert fit["epoch"]==config["epochs"]
        assert logs[-1]==fit and logs[0]==row["first"] and logs[-2]==row["last"]
        assert len(logs)==fit["epoch"]+1 and fit["steps"]==fit["epoch"]*8
        time=0
        for epoch,record in enumerate(logs[:-1],1):
            assert record["epoch"]==epoch and record["type"]=="curve"
            assert time<=record["fit_ns"]<=fit["fit_ns"]
            time=record["fit_ns"]
            assert 0<=record["correct"]<=128 and 0<=record["val_correct"]<=48
            assert all(math.isfinite(record[k]) and record[k]>=0 for k in ("variance","loss","val_loss"))
            epochs+=1
        ev=row["eval"]
        quantum=name in ("hybrid","frozen","no-entanglement")
        assert set(ev)==(set(config["conditions"]) if quantum else {"exact"})
        for condition,score in ev.items():
            assert score["dataset"]==task and score["n"]==128 and 0<=score["correct"]<=128
            assert score["accuracy"]==score["correct"]/128
            assert score["circuits"]==(128 if quantum else 0)
            assert score["shots"]==score["circuits"]*4*config["conditions"][condition][0]
            samples=score["raw_ns"]
            assert len(samples)==config["warmup"]+config["repeats"]
            assert score["inference_ns"]==statistics.median(samples[config["warmup"]:])
            assert all(score["total_"+field]==score[field]*len(samples) for field in ("shots","circuits"))
    expected_pairs={f"{task}-vs-{name}" for task,name in kinds if task<=2 and name!="hybrid"}
    assert set(t["paired"])==expected_pairs
    for key,row in t["paired"].items():
        task,control=key.split("-vs-")
        def correct(name,i):
            return runs[f"{task}-{name}-{i}"]["eval"]["exact"]["correct"]
        gaps=[(correct("hybrid",i)-correct(control,i))/128 for i in seeds]
        mean=statistics.mean(gaps)
        # Predeclared two-sided Student t interval with four degrees of freedom.
        half=2.776445105*statistics.stdev(gaps)/math.sqrt(5)
        assert row["n"]==5 and row["mean"]==mean
        assert len(row["ci95"])==2 and all(abs(x-y)<1e-14
            for x,y in zip(row["ci95"],[mean-half,mean+half]))
    return epochs


def quantiles(raw,reported):
    assert raw and all(math.isfinite(x) and x>=0 for x in raw)
    ordered=sorted(raw)
    assert reported=={"p"+str(p):ordered[(len(raw)*p+99)//100-1] for p in (50,95,99)}


def soak(data):
    s=data["summary"]
    log=data["resources"]
    values=data["latency_us"]
    assert s["seconds"]>=3600 and s["samples"]==len(values)
    quantiles(values,s["latency_us"])
    assert len(log)>=60 and log==s["intervals"] and s["omitted"]==0
    rss=[r["rss"] for r in log]
    handles=[r["handles"] for r in log]
    assert [rss[0],min(rss),max(rss),rss[-1]]==[s[k] for k in ("start_rss","min_rss","max_rss","end_rss")]
    assert s["handles"]==[min(handles),max(handles)]
    total=s["accepted"]
    last=log[-1]
    assert total==last["requests"] and last["stats"]["bytes"]==last["stats"]["abandoned"]==0
    assert all(last["stats"][k]==total for k in ("submitted","delivered","reaped"))
    assert s["final"]==dict(submitted=total,terminal=total,released=total,status="closed",bytes=0)
    return total


def services(data):
    rows=data["report"]["samples"]
    assert len(rows)==len(data["us"])==24
    for summary,raw in zip(rows,data["us"]):
        assert all(raw[k]==summary[k] for k in ("impl","batch"))
        assert len(raw["us"])==summary["requests"]
        quantiles(raw["us"],summary["latency_us"])
        rate=summary["requests"]/summary["seconds"]
        assert math.isclose(summary["requests_s"],rate,rel_tol=1e-12)
        assert math.isclose(summary["rows_s"],rate*summary["batch"],rel_tol=1e-12)


def builds(data):
    assert len(data)==7
    count=0
    for name,record in data.items():
        rows=record["results"]
        assert [x["case"] for x in rows[:4]]==["cold","warm","warm","warm"]
        for mode in ("inc","full"):
            # Different links need not be byte-identical to each other.
            def image(r):
                return r[mode+"_sha256"] if name.startswith("real-") else r[mode+"_image"]["sha256"]
            assert len({image(r) for r in rows[:4]})==1
        for row in rows:
            c=row["cache"]
            assert c["total"]==len(c["reasons"])==c["hits"]+c["compiled"]
            if row["case"]=="warm":
                assert c["compiled"]==0
            if row["case"] in ("cold","lock","target"):
                assert c["hits"]==0
            if row["case"]=="private":
                assert c["compiled"]==1
            count+=1
    assert count==62
    return count


def memory(data):
    phases=data["seed-memory"]["profile"]
    for language in ("c","llvm"):
        assert phases["before"][language+"_sha256"]==phases["after"][language+"_sha256"]
    ck=data["checkpoint"]
    assert ck["shared_result"]["partials"]==2*ck["width"]
    assert set(ck["runs"])=={c+"-"+b for c in ("self","seed") for b in ("c","llvm")}
    output=ck["shared_result"]["loss_dotw_dotx_gw0"]
    for r in ck["runs"].values():
        assert r["fault_heap"]["live_after"]==0 and min(r["rejected_per_sweep"])>0
        assert r["checkpoint"]["heap"]["peak_requested_bytes"]<r["saved"]["heap"]["peak_requested_bytes"]
        for label in ("saved","checkpoint"):
            run=r[label]
            assert run["heap"]["live_after"]==0 and run["output"].split()[5:]==output
            assert len(run["samples"])==9 and all(z["exit"]==0 for z in run["samples"])
            assert statistics.median(z["ms"] for z in run["samples"])==run["median_ms"]


def check(path):
    data=load_sets(path)
    epochs=training(data["training"],data["curves"])
    totals=[soak(data[k]) for k in ("service-hour","protected-hour")]
    services(data["service-comparison"])
    pairs=builds(data["build-scale"])
    memory(data)
    hole=data["finite-hole"]
    assert hole["limited_search"]["counts"]["unknown"]==1
    verdict=hole["full_u8"]["results"][0]
    assert verdict["kind"]=="counterexample" and verdict["witness"]["args"]==[117]
    assert verdict["domain"]["tested"]==118
    print(f"{len(data)} data sets, {epochs} epochs, 10 paired intervals, "
          f"24 trials, {totals} service requests, {pairs} build pairs")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",type=Path,default=ROOT/"docs/results/engineering04")
    if not __debug__:
        p.error("Run without -O. Receipt checks require assertions.")
    check(p.parse_args().root)
