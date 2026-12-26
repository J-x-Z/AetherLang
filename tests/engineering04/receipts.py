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


def interval(report, samples):
    """Two-sided t interval. The observational unit is an independent seed."""
    assert report["n"]==len(samples)==5
    mean=statistics.mean(samples)
    half=2.776445105*statistics.stdev(samples)/math.sqrt(5)
    assert math.isclose(report["mean"],mean,abs_tol=1e-14)
    assert len(report["ci95"])==2
    for a,b in zip(report["ci95"],(mean-half,mean+half)):
        assert math.isclose(a,b,rel_tol=1e-13,abs_tol=1e-14)


def sampled(data):
    record=data["sampled-risk"]
    study=record["study"]
    paired=data["timed-curves"]
    config=data["training"]["protocol"]
    assert study["config"]==config
    baseline={row["key"]:row["sha256"] for row in data["training"]["results"]}
    seeds=config["seeds"]
    assert set(record["checks"])=={a+"-"+b for a in ("native","seed") for b in ("llvm","c")}
    for check in record["checks"].values():
        cases=check["cases"]
        assert sum(len(c["replayed"]) for c in cases)==158
        exact=[e for c in cases for e in c["enumerated"]]
        assert len(exact)==12 and max(e["whole_loss_shift_error"] for e in exact)>1e-4
        for e in exact:
            error=max(abs(x-y) for x,y in zip(e["analytic"],e["numeric"]))
            assert error==e["max_abs"]<config["limits"]["quantum_central"]
        assert max(c["max_abs"] for c in cases)<config["limits"]["torch_max_abs"]
    assert len(record["recovery"]["resume"])==4 and record["recovery"]["rejected"]==8
    controls={r["key"]:r for r in study["controls"]}
    fits={r["key"]:r for r in study["fits"]}
    assert len(fits)==len(study["fits"])==60 and len(controls)==len(study["controls"])==20
    assert set(paired)==set(controls) and len(study["summary"])==12
    assert len(study["reference"])==30
    words=circuits=epochs=0
    for key,row in {**controls,**fits}.items():
        task,name,mode,seed=(row[k] for k in ("task","variant","condition","seed"))
        assert key==f"{task}-{name}-{mode}-{seed}"
        last=row["fit"]
        assert last["dataset"]==task and last["kind"]==config["classifiers"][name]
        assert last["steps"]==8*last["epoch"] and last["reverses"]==0
        if name=="mlp-time":
            logs=paired[key][:-1]
            assert logs[0]==row["first"] and logs[-1]==row["last"] and logs[-2]==row["previous"]
            assert paired[key][-1]==last and last["training_words"]==0
            budget=fits[f"{task}-hybrid-{mode}-{seed}"]["fit"]["fit_ns"]
            assert logs[-2]["fit_ns"]<row["budget_ns"]==budget<=last["fit_ns"]
            assert last["epoch"]<=65536
        else:
            logs=row["curve"]
            assert last["epoch"]==config["epochs"] and not row["budget_ns"]
            k,noise=config["conditions"][mode]
            assert (last["joint_shots"],last["flip_ppm"])==(k,noise)
            n=128*last["epoch"]
            # The shift estimator reuses K-1 draws, with two new terminal
            # words for each of eight differentiated gate occurrences.
            extra=0 if name=="frozen" else 16
            assert last["training_words"]==n*(k+extra)
            assert last["circuits"]==n*(1+extra)
            assert last["validation_circuits"]==48*last["epoch"]
            words+=last["training_words"]
            circuits+=last["circuits"]
        assert len(logs)==last["epoch"]
        elapsed=0
        for i,point in enumerate(logs,1):
            assert i==point["epoch"] and elapsed<=point["fit_ns"]<=last["fit_ns"]
            assert 0<=point["correct"]<=128 and 0<=point["val_correct"]<=48
            assert all(math.isfinite(point[k]) and point[k]>=0 for k in ("variance","loss","val_loss"))
            elapsed=point["fit_ns"]
        assert row["variance"]==statistics.mean(p["variance"] for p in logs)
        epochs+=len(logs)
    assert words==65_536_000 and circuits==2_867_200

    def score(row):
        assert row["n"]==128 and 0<=row["correct"]<=128
        assert len(row["raw_ns"])==config["repeats"]
        assert row["accuracy"]==row["correct"]/128
        return row["accuracy"]

    for task in (1,2):
        for name in ("hybrid","no-entanglement","frozen"):
            for mode in ("finite","noisy"):
                key=f"{task}-{name}-{mode}"
                report=study["summary"][key]
                group=[fits[f"{key}-{seed}"] for seed in seeds]
                acc=[score(r["eval"][mode]) for r in group]
                base=[]
                for seed in seeds:
                    ref=f"{task}-{name}-{seed}"
                    model=study["reference"][ref]
                    assert model["sha256"]==baseline[ref]
                    base.append(score(model["eval"][mode]))
                interval(report["accuracy"],acc)
                interval(report["exact_fit"],base)
                interval(report["vs_exact_fit"],[x-y for x,y in zip(acc,base)])
                interval(report["variance"],[r["variance"] for r in group])
                interval(report["fit_ms"],[r["fit"]["fit_ns"]/1e6 for r in group])
                interval(report["predict_ms"],[statistics.median(r["eval"][mode]["raw_ns"])/1e6 for r in group])
                assert report["max_rss"]==max(r["train"]["rss_bytes"] for r in group)
                if name=="hybrid":
                    timed=[score(controls[f"{task}-mlp-time-{mode}-{s}"]["eval"]) for s in seeds]
                    interval(report["matched_mlp"],timed)
                    interval(report["vs_matched_mlp"],[x-y for x,y in zip(acc,timed)])
    return epochs,words


def batches(data):
    assert set(data)=={"metal","vulkan"}
    total=0
    for device,report in data.items():
        assert report["device"]==device and set(report["runs"])=={"c","llvm"}
        assert report["tolerance"]==2e-5 and report["samples"]==6 and report["warmups"]==1
        for run in report["runs"].values():
            assert {row["q"] for row in run["cases"]}=={1,2,4,6,8,10,12} and len(run["cases"])==19
            samples=[]
            count=0
            for row in run["cases"]:
                q,r,p=row["q"],row["rows"],row["params"]
                trials=row["trials"]
                assert [t["iteration"] for t in trials]==list(range(7))
                assert row["values"]==r*(q+1+row["vjp"]*p)
                for t in trials:
                    assert t["up"]==4*(1+r*(2*p+row["vjp"]*q)) and t["down"]==4*(row["values"]+r)
                    assert t["submits"]==t["syncs"]==1+t["transfers"] and t["passes"]==1
                    assert t["total_ns"]==sum(t[k+"_ns"] for k in ("pack","submit","wait","read"))
                samples.extend(trials)
                count+=row["values"]*len(trials)
                times={k:statistics.median(t[k] for t in trials[1:]) for k in trials[0] if k.endswith("_ns")}
                assert times==row["medians"]
                assert times["scalar_ns"]/times["total_ns"]==row["cpu32_over_device"]
            assert run["checked_values"]==count==375795
            total+=count
            for key in ("cpu32_error","cross","z","norm","grad","rms"):
                errors=[t[key] for t in samples]
                assert min(errors)>=0 and max(errors)==run["maxima"][key]<=report["tolerance"]
            close=run["close"]
            assert close["submissions"]==close["completed"]==3+sum(t["submits"] for t in samples)
            assert not close["failed"] and not run["guards"]["retained"]
            assert all(run["guards"][k]==1 for k in ("rollback","norm","busy","reset","injected_loss","unchanged","detached"))
        assert [(t["task"],t["q"]) for t in report["training"]]==[(1,12),(2,8)]
        for t in report["training"]:
            assert t["resumed"]["steps"]==15 and t["resumed"]["epoch"]==8
            assert set(t["runs"])=={"fp64","cpu",device}
            reference=t["runs"]["fp64"]
            for run in t["runs"].values():
                assert len(run["curve"])==7
                for k in ("loss","norm"):
                    error=max(abs(a[k]-b[k]) for a,b in zip(run["curve"],reference["curve"]))
                    assert error==run["errors"][k]
                assert all(0<=x<report["tolerance"] for x in run["errors"].values())
                assert abs(run["score"]["loss"]-reference["score"]["loss"])<report["tolerance"]
    return total


def debug_and_ownership(data):
    debug=data["host-debug"]
    assert debug["count"]==len(debug["checks"])==34
    assert debug["live"]==debug["llvm_live"] and len(debug["live"])==4
    assert [s[0] for s in debug["live"]]==["keep","offset","keep","resume__poll"]
    assert debug["live"][-1][2]=={"resumed":17,"saved":14}
    assert not data["resume-failures"]["pre_fix_borrow"]["success"]
    lifetime=data["lifetimes"]
    assert lifetime["owners"]["passed"] and lifetime["async"]["success"]
    for key in ("async","owners"):
        case=lifetime[key]
        assert sum(case["counts"].values())==len(case["commands"])
    legacy=lifetime["legacy"]["checks"]
    assert len(legacy)==348 and all(r["status"]==r["expected"] for r in legacy)


def sessions(data):
    profiles = data["acceptance"]
    sizes = {"full":38, "quality":6, "crypto":4, "web":3, "references":9,
             "device":5, "kernel":9, "linux":1}
    assert set(profiles) == set(sizes)
    for name, report in profiles.items():
        assert not report["dirty"] and report["profile"] == name
        assert report["status"] == "passed" and len(report["steps"]) == sizes[name]
        assert all(s["exit"] == 0 and s["wall_s"] >= 0 and re.fullmatch(r"[0-9a-f]{64}", s["log_sha256"])
                   for s in report["steps"])
    clean = data["clean-cpu"]
    assert clean["run"]["status"] == "passed" and clean["smoke"]["status"] == "passed"
    assert set(clean["fixed"]) == {"c", "llvm"}
    for exe, role in (("aethc-native", "compiler"), ("jxz", "jxz")):
        assert clean["run"]["tools"][role]["sha256"] == clean["tools"][exe]["sha256"]
    views = data["array-windows"]
    assert views["windows"] == {"valid":120, "excluded":690}
    assert views["window_arithmetic"]["transitions"] == 202248
    assert views["native_traps"] == 30 and views["fifo_cases"] == 240
    assert len(views["checks"]) == 85 and views["wrap_pairs"] == 65536
    assert {(v["backend"], v["fold"]) for v in views["sizes"] if v["source"] == "views.aeth"} == {
        (b, fold) for b in ("llvm", "c") for fold in (True, False)}
    generated, replay, rejected = (v for v in views["checks"] if "window.json" in v["args"])
    assert generated["counts"] == clean["smoke"]["windows"] == {"checked":6, "unknown":0, "counterexample":0}
    assert generated["results"] == replay["results"] and replay["replayed"]
    assert rejected["exit"] == 2 and "certificate rejected" in rejected["error"]
    for arch in ("amd64", "arm64"):
        guest = data["linux-guests"][arch]
        assert not guest["physical"] and not guest["clang_in_guest"]
        assert set(guest["services"]) == {"c", "llvm"}
        assert all(r["max_abs"] <= 1e-12 for r in guest["services"].values())
    review = data["offline-html"]["review"]
    assert review["offline"] and review["status"] == "passed" and not review["errors"] and not review["network"]
    engines = {r["engine"]:r for r in data["browser"]["engines"]}
    assert set(engines) == {"chromium", "firefox", "webkit"}
    for e in engines.values():
        context = e["offline"]["context"]
        assert not context["online"] and not context["isolated"] and context["protocol"] == "file:"
    gpu = engines["chromium"]["isolated"]["gpu"]
    assert not gpu["isFallback"] and gpu["afterLoss"] == "rollback" and gpu["restored"] == gpu["first"]
    loads = data["authenticated-loads"]
    assert loads["gate"]["counts"] == {"checked":3, "unknown":0, "counterexample":0}
    assert sum(a["executions"] for a in loads["assets"]["cases"]) == 60
    assert len(loads["locker"]["loads"]) == 5 and len(loads["locker"]["rejections"]) == 31


def matrix(path, data):
    table=json.loads((path/"matrix.json").read_bytes())
    baseline=json.loads((path/"baseline-matrix.json").read_bytes())
    assert table["stage"]=="candidate" and baseline["stage"]=="baseline"
    assert table["baseline"]==baseline["source"]!=table["source"]
    assert re.fullmatch(r"[0-9a-f]{40}",table["source"])
    assert {r["section"] for r in table["cases"]}==set(range(1,13))
    names={r["name"] for r in table["cases"]}
    assert len(names)==len(table["cases"]) and names.issuperset(r["name"] for r in baseline["cases"])
    counts=collections.Counter(row["status"] for row in table["cases"])
    assert set(counts)<=set(STATUSES) and table["counts"]=={s:counts[s] for s in STATUSES}
    for row in table["cases"]:
        for k in ("name","source","consumer","target","implementation","command","detail"):
            assert row[k].strip() and not re.search(r"/(?:Users|Volumes)/",row[k])
        assert re.fullmatch(r"[0-9a-f]{40}",row["commit"])
        assert row["evidence"] and set(row["evidence"])<=data.keys()
        src=(ROOT/row["source"]).resolve()
        assert src.is_relative_to(ROOT) and src.is_file(),row["source"]
    return table["source"]


def elapsed_pairs(report,config):
    """Recheck whole-epoch stops and paired intervals without pooling the seeds."""
    assert report["config"]==config and len(report["pairs"])==30
    for task in (1,2):
        for mode,(shots,ppm) in config["conditions"].items():
            rows=[p for p in report["pairs"] if (p["hybrid"]["task"],p["hybrid"]["condition"])==(task,mode)]
            assert [r["hybrid"]["seed"] for r in rows]==config["seeds"]
            for pair in rows:
                h,m=pair["hybrid"],pair["mlp"]
                budget=h["fit"]["total_ns"]
                assert h["fit"]["epoch"]==config["epochs"] and budget==m["budget_ns"]
                assert h["fit"]["joint_shots"]==shots and h["fit"]["flip_ppm"]==ppm
                assert m["fit"]["before_last_ns"]<budget<=m["fit"]["total_ns"]
                assert pair["overrun_ns"]==m["fit"]["total_ns"]-budget
                for row,kind in ((h,3),(m,1)):
                    run=row["fit"]
                    assert row["condition"]==mode and row["task"]==run["dataset"]==task
                    assert row["seed"]==h["seed"] and run["params"]==13 and run["kind"]==kind
                    assert run["steps"]==8*run["epoch"] and 0<run["fit_ns"]+run["validation_ns"]<=run["total_ns"]
                    assert row["eval"]["n"]==128 and row["eval"]["accuracy"]==row["eval"]["correct"]/128
                    assert row["eval"]["shots"]==(128*shots if kind==3 else 0)
            s=report["summary"][f"{task}-{mode}"]
            a,b=([r[k]["eval"]["accuracy"] for r in rows] for k in ("hybrid","mlp"))
            interval(s["hybrid"],a)
            interval(s["mlp"],b)
            interval(s["difference"],[x-y for x,y in zip(a,b)])
            interval(s["overrun_ns"],[r["overrun_ns"] for r in rows])


def candidate_results(data, rev):
    clean=data["candidate-clean"]
    kit=data["candidate-sdk"]
    release=kit["platforms"]["macos"]
    win=kit["platforms"]["windows"]
    assert clean["head"]==kit["head"]==release["source_commit"]==win["source_commit"]==rev
    assert release["version"]==win["version"]=="0.4.0-dev"
    assert not win["native_windows_executed"] and len(kit["archives"])==3
    assert all(release["bootstrap"][b]["checks"]==144 for b in ("c","llvm"))
    assert clean["fixed"]=={"c":release["regular_compiler"]["fixed_point"]["c"],
                            "llvm":release["regular_compiler"]["fixed_point"]["ll"]}
    assert clean["launcher"]=="aethc-native" and clean["smoke"]["status"]=="passed"
    assert clean["proof"]["counts"]=={"checked":7,"counterexample":0,"unknown":0}
    tools={row["name"]:row["sha256"] for row in release["artifacts"]}
    # A fresh extraction with only the selected kit and system tools on PATH.
    archive=kit["client"]
    assert archive["archive"]==kit["archives"][release["release_id"]+".tar.gz"]["sha256"]
    targets={("aethc-native","llvm"),("aethc-native","c"),("aethc","c"),("aethc","llvm"),("aethc-c","c")}
    expected={(cc,b,opt,src) for cc,b in targets for opt in (0,2) for src in ("math/fit.aeth","vqpu/shot_parity.ath")}
    assert len(archive["runs"])==len(expected)
    for x in archive["runs"]:
        expected.remove((x["compiler"],x["backend"],x["optimization"],x["example"]))
        assert x["verified_signature"] and x["compiler_sha256"]==tools[x["compiler"]]
        assert x["source_sha256"]==tools["examples/"+x["example"]]
        obs=x["observed"]
        if x["example"].endswith(".ath"):
            assert obs==dict(parity=0.625,wrong_total=2)
        else:
            assert obs["steps"]==48 and abs(obs["slope"]-2)<=1e-12 and abs(obs["intercept"]+0.5)<=1e-12
    assert len(kit["signatures"])==25 and not any(kit["signatures"].values())
    smoke=kit["smoke"]
    assert smoke["status"]=="passed" and smoke["manifest"]==kit["manifests"]["macos"]["sha256"]
    assert smoke["artifacts"]==len(tools)+len(release["stdlib"]["files"])
    assert smoke["protected"]["loads"]==5 and smoke["protected"]["rejected"]==31
    cold,warm,edited=(stage["compiled"] for stage in smoke["units"])
    assert cold>0 and warm==0 and edited>0
    assert smoke["verified"]==clean["proof"]["counts"] and smoke["claims"]==68
    demo=kit["tutorial"]
    assert demo["manifest"]==smoke["manifest"] and demo["workspace_runs"]==demo["bb84_runs"]==2
    service=[json.loads(line) for line in demo["requests"]]
    assert [s["status"] for s in service]==["queued","ok","queued","ok","stats","draining"]
    stats=service[-2]
    assert stats["submitted"]==stats["reaped"]==2 and stats["bytes"]==stats["active"]==0
    assert data["candidate-legacy"]["status"]=="passed"
    assert "struct Box" in data["candidate-legacy"]["prior_failure"]["reason"]
    full=data["candidate-full"]
    browser=data["candidate-browser"]
    for report,n in ((clean["run"],12),(full["run"],38),(browser["run"],3)):
        assert report["status"]=="passed" and len(report["steps"])==n
        assert all(s["exit"]==0 and s["wall_s"]>=0 and re.fullmatch(r"[0-9a-f]{64}",s["log_sha256"])
                   for s in report["steps"])
        if report["profile"]!="cpu":
            assert not report["dirty"] and report["head"]==rev
            assert report["tools"]["compiler"]["sha256"]==tools["aethc-native"]
            assert report["tools"]["jxz"]["sha256"]==tools["jxz-native"]
    assert full["run"]["tools"]["seed"]["sha256"]==tools["aethc"]
    owners=full["owners"]
    assert owners["passed"] and len(owners["commands"])==651
    assert all(owners["counts"]["reject."+k]==156 for k in ("check","c","llvm"))
    assert full["duration"]["rejected"]==5 and [v["epoch"] for v in full["duration"]["cases"]]==[1,3]
    verify=data["candidate-verification"]
    timing=verify["timing"]
    assert timing["compiler"]==tools["aethc-native"] and timing["jxz"]==tools["jxz-native"]
    assert len(timing["trials"])==9 and timing["warmups"]==1 and timing["repeats"]==8
    for name,recorded in timing["median_ms"].items():
        samples=[trial["samples"][name]["ms"] for trial in timing["trials"][1:]]
        assert math.isclose(statistics.median(samples),recorded,abs_tol=0.00051)
    assert len(verify["proof"]["checks"])==85 and verify["proof"]["native_traps"]==30
    assert verify["proof"]["windows"]=={"valid":120,"excluded":690}
    assert verify["proof"]["window_arithmetic"]["transitions"]==202248
    for name,suite in data["candidate-devices"].items():
        assert suite["compiler"]==tools["aethc-native"]
        assert suite["kernel"]==tools[f"runtime/device/qlayer-{name}.adk"]
        assert suite["provider"]==tools["runtime/device/"+("metal.dylib" if name=="metal" else "vulkan.so")]
    assert batches(data["candidate-devices"])==1503180
    assert browser["navigation"]["commit"]==rev and browser["navigation"]["compiler_sha256"]==tools["aethc-native"]
    review=browser["offline"]
    assert review["revision_label"]==release["version"]+" · "+rev[:7]
    outputs=browser["navigation"]["files"]
    assert outputs["compare.html"]["sha256"]==browser["models"]["html_sha256"]
    assert outputs["bb84.html"]["sha256"]==browser["bb84"]["web"]["html_sha256"]
    assert outputs["playground04.html"]["sha256"]==browser["editor"]["page"]["sha256"]
    assert review["status"]=="passed" and review["offline"] and not review["network"] and not review["errors"]
    assert {row["engine"] for row in browser["engines"]}=={"chromium","firefox","webkit"}
    for row in browser["engines"]:
        context=row["offline"]["context"]
        assert not context["online"] and not context["isolated"] and context["protocol"]=="file:"
        if row["engine"]=="chromium":
            gpu=row["isolated"]["gpu"]
            assert not gpu["isFallback"] and gpu["afterLoss"]=="rollback" and gpu["restored"]==gpu["first"]
    elapsed=data["candidate-elapsed"]
    assert elapsed["protocol_sha256"]==data["training"]["protocol_sha256"]
    assert elapsed["trainer"]["compiler"]==tools["aethc-native"]
    elapsed_pairs(elapsed,data["training"]["protocol"])
    logs=data["candidate-curves"]
    assert len(logs)==30
    for pair in elapsed["pairs"]:
        row=pair["mlp"]
        *curve,summary=logs[row["key"]]
        assert summary==row["fit"] and summary["epoch"]==len(curve)
        assert curve[0]==row["first"] and curve[-1]==row["last"]
        assert row["previous"]==(curve[-2] if len(curve)>1 else None)
        assert all(c["epoch"]==i and math.isfinite(c["loss"]) and math.isfinite(c["val_loss"])
                   for i,c in enumerate(curve,1))


def check(path):
    data=load_sets(path)
    candidate_results(data,matrix(path,data))
    epochs=training(data["training"],data["curves"])
    totals=[soak(data[k]) for k in ("service-hour","protected-hour")]
    services(data["service-comparison"])
    pairs=builds(data["build-scale"])
    memory(data)
    sample_epochs, words = sampled(data)
    values = batches(data["layer-device"])
    debug_and_ownership(data)
    sessions(data)
    hole=data["finite-hole"]
    assert hole["limited_search"]["counts"]["unknown"]==1
    verdict=hole["full_u8"]["results"][0]
    assert verdict["kind"]=="counterexample" and verdict["witness"]["args"]==[117]
    assert verdict["domain"]["tested"]==118
    print(f"{len(data)} data sets, 30 duration-matched pairs, {epochs} epochs, 10 paired intervals, "
          f"24 trials, {totals} service requests, {pairs} build pairs, "
          f"{sample_epochs} sampled/control epochs, {words} training words, {values} device values")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",type=Path,default=ROOT/"docs/results/engineering04")
    if not __debug__:
        p.error("Run without -O. Receipt checks require assertions.")
    check(p.parse_args().root)
