"""Reproduce the offline experiment. Training, sampling and inference run in Aether."""
import argparse
import gzip
import hashlib
import json
import math
from pathlib import Path
import statistics
import struct
import subprocess
from measure import ROOT,checksum,build,sample

SRC=ROOT/"examples/learning"
CONFIG=json.loads((SRC/"protocol.json").read_bytes())


MASK=(1<<64)-1


class Sequence:
    def __init__(self,x):
        self.x=x or 1

    def unit(self):
        z=self.x
        z^=z>>12
        z^=(z<<25)&MASK
        self.x=z^(z>>27)
        return (((self.x*2685821657736338717)&MASK)>>11)*2**-53

    def permute(self,n):
        order=list(range(n))
        for i in reversed(range(1,n)):
            j=int(self.unit()*(i+1))
            order[i],order[j]=order[j],order[i]
        return order


def unpack(path):
    raw=path.read_bytes()
    assert hashlib.sha256(raw[:-32]).digest()==raw[-32:]
    fields=struct.unpack_from("<4s11I2Q",raw)
    assert fields[0]==b"ANM1" and fields[1]==fields[3]==1 and fields[2]==len(raw)
    _,_,_,_,kind,w,d,dtype,n,count,saved,schema,epoch,order=fields
    blocks=[]
    data=64+48*n
    weights=[]
    for i in range(n):
        name,role,offset,rows,cols,train,layout,scale=struct.unpack_from("<16s6Id",raw,64+48*i)
        assert len(weights)==offset and train<=1 and layout==1 and 0<scale<math.inf
        fmt={1:"d",2:"f",3:"b"}[dtype]
        shape=rows*cols
        v=struct.unpack_from("<"+str(shape)+fmt,raw,data)
        weights.extend([x*scale for x in v])
        blocks.append([name.rstrip(b"\0").decode(),offset,rows,cols,train,scale])
        data+=struct.calcsize(fmt)*shape
    assert len(weights)==count and all(map(math.isfinite,weights))
    assert len(raw)==data+(32+16*count if saved else 0)+32
    return dict(kind=kind,width=w,inputs=d,weights=weights,blocks=blocks,dtype=dtype,
                dataset=schema>>16,checkpoint=saved,epoch=epoch,order=order)


def reference_forward(path,x,y):
    """Direct real-valued simulator independent of Aether kernels, one input."""
    data=unpack(path)
    w=data["width"]
    p=data["weights"]
    if data["kind"]==1:
        z=[math.tanh(x*p[i]+y*p[w+i]+p[2*w+i]) for i in range(w)]
    else:
        assert data["kind"]==3 and w==4
        state=[1.]+[0.]*15
        rotations=[1.35*(x*math.cos(i*math.pi/w)+y*math.sin(i*math.pi/w)) for i in range(w)]
        rotations+=p[:2*w]
        for d in range(3):
            for control,target in ([],[(0,1),(1,2),(2,3)],[(3,2),(2,1),(1,0)])[d]:
                state=[state[j^(((j>>control)&1)<<target)] for j in range(16)]
            for i in range(w):
                a=rotations[d*w+i]*.5
                c,s=math.cos(a),math.sin(a)
                for j in range(16):
                    k=j|(1<<i)
                    if j!=k:
                        u,v=state[j],state[k]
                        state[j],state[k]=c*u-s*v,s*u+c*v
        z=[sum(v*v*(-1 if j&(1<<i) else 1) for j,v in enumerate(state)) for i in range(w)]
    score=sum(a*b for a,b in zip(z,p[-1-w:-1]))+p[-1]
    return 1/(1+math.exp(-score)),z


def must_fail(args):
    r=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=5)
    assert 0<r.returncode<128 and "error" in json.loads(r.stdout),(args,r.returncode,r.stderr[:100])


def verify_files(exe,work):
    cases=[]
    work.mkdir(exist_ok=True,parents=True)
    for k in range(1,8):
        task=1 if k<=5 else k-3
        def call(*args):
            return sample([exe,*args])[0]
        half,full,res,public=[work/x for x in ("half","full","resumed","public")]
        call("fit",str(task),str(k),"127","2",half)
        call("resume",str(task),half,"3",res)
        call("fit",str(task),str(k),"127","5",full)
        assert full.read_bytes()==res.read_bytes()
        assert unpack(res)["epoch"]==5
        call("export",full,"1",public)
        assert unpack(public)["weights"]==unpack(full)["weights"]
        before=checksum(full)
        for args in (("resume",str(task),public,"2",full),("resume","0",res,"2",full),
                     ("export",res,"9",full)):
            must_fail([exe,*args])
            assert checksum(full)==before
        cases.append({"kind":k,"resume":before,"public":checksum(public)})
        if k in (3,4):
            switch="--full-jacobian"
            call("fit",str(task),k,127,2,half,switch)
            call("resume",str(task),half,3,res,switch)
            call("fit",str(task),k,127,5,full,switch)
            assert full.read_bytes()==res.read_bytes()
            cases[-1]["jacobian_resume"]=checksum(full)
    raw=public.read_bytes()
    bad=work/"invalid"
    def reject(data):
        bad.write_bytes(data)
        must_fail([exe,"score",bad,"0","0","1","1"])
    for length in [0,4,63,64,95,len(raw)-1]:
        reject(raw[:length])
    reject(raw+b"\0")
    reject(raw[:-1]+bytes([raw[-1]^1]))
    payload=64+48*len(unpack(public)["blocks"])
    tests=[(0,b"BAD\x00"),(4,b"\x02"),(12,b"\x02"),(16,b"\x01"),(20,b"\xff"),
           (24,b"\x00"),(28,b"\x08"),(32,b"\xff"*4),(36,b"\xff"*4),
           (40,b"\x04"),(44,b"\x02"),(48,b"\x01"),(64,b"Z"),(80,b"\x05"),
           (84,b"\x07"),(88,b"\xff"*4),(92,b"\xff"*4),(96,b"\x02"),
           (100,b"\x00"),(104,struct.pack("<d",math.nan)),(payload,struct.pack("<d",math.inf))]
    for pos,val in tests:
        changed=bytearray(raw[:-32])
        changed[pos:pos+len(val)]=val
        assert changed!=raw[:-32]
        reject(changed+hashlib.sha256(changed).digest())
    for offset,val in [(-48,math.inf),(-40,-1.0)]:
        changed=bytearray(full.read_bytes()[:-32])
        struct.pack_into("<d",changed,offset+32,val)
        reject(changed+hashlib.sha256(changed).digest())
    return {"resume":cases,"invalid":len(tests)+10,"preserved":21}


def verify_duration(exe, out):
    file = out/"duration.anm"
    cmd = [exe,"fit",1,1,11,3,file,"--elapsed-ns"]
    checks = []
    # The budget is a stopping rule, not permission to run past the epoch cap.
    for ns,epochs in ((1,1),(10**17,3)):
        lines = sample([*cmd,ns])[0].splitlines()
        total = json.loads(lines[-1])
        assert total["epoch"] == len(lines)-1 == unpack(file)["epoch"] == epochs
        assert (total["total_ns"] >= ns) == (epochs == 1)
        assert 0 <= total["before_last_ns"] < min(ns,total["total_ns"])
        assert total["fit_ns"] + total["validation_ns"] <= total["total_ns"]
        checks.append(total)
    last = checksum(file)
    for extra in ([],[0],["-1"],["12x"],[123,"--full-jacobian"]):
        must_fail(list(map(str,[*cmd,*extra])))
        assert checksum(file) == last
    return dict(cases=checks,rejected=5)


def statistic(xs):
    n=len(xs)
    mean=statistics.mean(xs)
    # Student CI over independent training seeds, not over individual predictions.
    error=2.776445105*statistics.stdev(xs)/math.sqrt(n) if n==5 else None
    return {"mean":mean,"ci95":[mean-error,mean+error] if error is not None else None,"n":n}


def compare_readouts(exe, out, records, quick):
    """One output-weighted adjoint against all rows, with identical training data."""
    report=[]
    for baseline in records:
        kind=baseline["fit"]["kind"]
        if kind not in (3,4):
            continue
        key=baseline["key"]
        task,seed=baseline["task"],baseline["seed"]
        ref=unpack(out/(key+".anm"))
        history=[json.loads(v) for v in gzip.decompress((out/baseline["curve"]).read_bytes()).splitlines()]
        summary=history.pop()
        assert summary==baseline["fit"] and summary["epoch"]==len(history)==ref["epoch"]
        # Compare every training seed once. Alternate the order for timings
        # on the first seed. Do not include the reference in the MLP budget.
        paired=not quick and seed==CONFIG["seeds"][0] and kind==3
        count=CONFIG["warmup"]+CONFIG["repeats"] if paired else 1
        samples=[]
        weights=loss=variance=0.
        for trial in range(count):
            order=["jacobian","linear"] if paired else ["jacobian"]
            if trial%2:
                order.reverse()
            for name in order:
                checkpoint=out/("compare-"+name+".anm")
                flag=["--full-jacobian"] if name=="jacobian" else []
                data,meta=sample([exe,"fit",task,kind,seed,len(history),checkpoint,*flag])
                run=[json.loads(v) for v in data.splitlines()]
                end=run.pop()
                assert end["epoch"]==len(history)==len(run)
                assert end["circuits"]==end["reverses"]==128*len(run)*(end["width"] if flag else 1)
                assert end["validation_circuits"]==48*len(run)
                assert end["pool_bytes"]==baseline["fit"]["pool_bytes"]
                saved=unpack(checkpoint)
                assert saved["blocks"]==ref["blocks"] and saved["order"]==ref["order"]
                if not flag:
                    assert checksum(checkpoint)==baseline["sha256"]
                for old,current in zip(history,run):
                    assert old["correct"]==current["correct"] and old["val_correct"]==current["val_correct"]
                    assert all(math.isfinite(current[x]) for x in ("loss","val_loss","variance"))
                    loss=max(loss,*(abs(old[x]-current[x]) for x in ("loss","val_loss")))
                    variance=max(variance,abs(old["variance"]-current["variance"]))
                weights=max(weights,*(abs(a-b) for a,b in zip(saved["weights"],ref["weights"])))
                samples.append(dict(method=name,index=trial,warmup=paired and trial<CONFIG["warmup"],
                                    measured=paired and trial>=CONFIG["warmup"],fit=end,process=meta,
                                    sha256=checksum(checkpoint)))
        assert max(weights,loss,variance)<CONFIG["limits"]["training_loss_abs"],(key,weights,loss,variance)
        times={s:statistics.median(v["fit"]["fit_ns"] for v in samples
                                    if v["method"]==s and v["measured"])/1e6
               for s in ("jacobian","linear")} if paired else None
        report.append(dict(key=key,params_max_abs=weights,loss_max_abs=loss,variance_max_abs=variance,
                           median_ms=times,raw=samples))
    return report


def run(args):
    out=args.work_dir.resolve()
    out.mkdir(parents=True,exist_ok=True)
    exe=out/"train"
    evidence=dict(protocol=CONFIG,protocol_sha256=checksum(SRC/"protocol.json"),quick=args.quick,
                  build=build(args.compiler.resolve(),SRC/"train.aeth",exe,args.backend),
                  inputs={},results=[],summary={},paired={})
    evidence["files"]=verify_files(exe,out/"format")
    evidence["duration"]=verify_duration(exe,out)
    for task in range(1,5):
        blocks=[]
        for split,count in enumerate(CONFIG["data"]["sizes"]):
            data=sample([exe,"data",str(task),str(split)])[0]
            (out/f"{task}-{split}.txt").write_bytes(data)
            rows=data.splitlines()
            assert len(rows)==count and sum(x.startswith(b"1 ") for x in rows)==count//2
            assert all(not set(rows).intersection(previous) for previous in blocks)
            blocks.append(rows)
            evidence["inputs"][f"{task}-{split}"]=[count,hashlib.sha256(data).hexdigest()]
    seeds=CONFIG["seeds"][:1] if args.quick else CONFIG["seeds"]
    epochs=2 if args.quick else CONFIG["epochs"]
    records=evidence["results"]
    for task in range(1,5):
        family=CONFIG["classifiers"] if task<3 else dict([list(CONFIG["other"].items())[task-3]])
        if args.quick:
            family={name:k for name,k in family.items() if name!="mlp-time"}
        for seed in seeds:
            budget=0
            for variant,k in family.items():
                key=f"{task}-{variant}-{seed}"
                path=out/(key+".anm")
                cap=65536 if variant=="mlp-time" else epochs
                cmd=[exe,"fit",str(task),str(k),str(seed),str(cap),path]
                if variant=="mlp-time":
                    assert budget>0
                    cmd.append(str(budget))
                raw,run=sample(cmd)
                rows=[json.loads(line) for line in raw.splitlines()]
                result=rows.pop()
                assert len(rows)==result["epoch"] and 1<=len(rows)<=cap
                assert result["steps"]==8*len(rows)
                assert all(math.isfinite(row[k]) for row in rows for k in ("variance","loss","val_loss"))
                if k==3:
                    budget=result["fit_ns"]
                if k in (3,4,5):
                    calls=128*len(rows)
                    assert result["circuits"]==calls and result["validation_circuits"]==48*len(rows)
                    assert result["reverses"]==(0 if k==5 else calls)
                if variant=="mlp-time":
                    assert result["fit_ns"]>=budget
                    result["requested_ns"]=budget
                    result["ratio"]=result["fit_ns"]/budget
                curve=out/(key+".jsonl.gz")
                curve.write_bytes(gzip.compress(raw,mtime=0))
                record=dict(task=task,key=key,variant=variant,seed=seed,train=run,fit=result,
                            first=rows[0],last=rows[-1],gradient_variance=statistics.mean(r["variance"] for r in rows),
                            curve=curve.name,sha256=checksum(path),eval={})
                ckpt=unpack(path)
                assert ckpt["epoch"]==len(rows) and ckpt["dataset"]==task
                if task<=2:
                    assert result["params"]==13
                file=out/(key+".public")
                sample([exe,"export",path,"1",file])
                for condition,(shots,ppm) in CONFIG["conditions"].items():
                    if shots and k not in (3,4,5):
                        continue
                    warm=CONFIG["warmup"]
                    count=warm+CONFIG["repeats"]
                    data,meta=sample([exe,"score",file,str(shots),str(ppm),str(seed+7103),"1",str(count)])
                    trials=[json.loads(line) for line in data.splitlines()]
                    assert len(trials)==count and all(v["load_ns"]==0 for v in trials[1:])
                    measured=trials[0]
                    assert measured["shots"]==shots*128*result["width"]
                    assert measured["n"]==128 and measured["circuits"]==(128 if k in (3,4,5) else 0)
                    for v in trials[1:]:
                        for field in ("n","correct","loss","shots","circuits","kind","dataset"):
                            assert v[field]==measured[field],(key,field,v,measured)
                    timing=[v["inference_ns"] for v in trials]
                    measured["inference_ns"]=statistics.median(timing[warm:])
                    record["eval"][condition]=dict(**measured,process=meta,accuracy=measured["correct"]/128,
                        raw_ns=timing,warmup=warm,total_shots=count*measured["shots"],
                        total_circuits=count*measured["circuits"])
                records.append(record)
        print("finished",CONFIG["data"]["tasks"][task-1],len(seeds),"seeds",flush=True)
        assert len([v for v in records if v["task"]==task])==len(family)*len(seeds)
        for variant,k in family.items():
            select=[r for r in records if r["task"]==task and r["variant"]==variant]
            for mode in select[0]["eval"]:
                metrics=[r["eval"][mode] for r in select]
                evidence["summary"][f"{task}-{variant}-{mode}"]={
                    "accuracy":statistic([r["accuracy"] for r in metrics]),
                    "loss":statistic([r["loss"] for r in metrics]),
                    "variance":statistic([r["gradient_variance"] for r in select]),
                    "fit_ms":statistic([r["fit"]["fit_ns"]/1e6 for r in select]),
                    "inference_us_128":statistic([r["inference_ns"]/1000 for r in metrics]),
                    "max_rss":max((r["train"]["rss_bytes"] or 0 for r in select))}
            if task<3 and variant!="hybrid":
                hybrid={r["seed"]:r for r in records if r["task"]==task and r["variant"]=="hybrid"}
                deltas=[hybrid[v["seed"]]["eval"]["exact"]["accuracy"]-v["eval"]["exact"]["accuracy"] for v in select]
                evidence["paired"][f"{task}-vs-{variant}"]=statistic(deltas)
    evidence["readouts"]=compare_readouts(exe,out,records,args.quick)
    for repeats,trials,shots in [(1,0,0),(1,33,0),(10000,2,0),(1024,2,1024)]:
        must_fail([exe,"score",out/"1-hybrid-11.public",str(shots),"0","99",str(repeats),str(trials)])
    (out/"training.json").write_text(json.dumps(evidence,indent=2,allow_nan=False)+"\n")
    for key,v in evidence["summary"].items():
        print(key,round(v["accuracy"]["mean"],4),round(v["fit_ms"]["mean"],3),"ms fit")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler",type=Path,required=True)
    p.add_argument("--work-dir",type=Path,required=True)
    p.add_argument("--backend",choices=("llvm","c"),default="llvm")
    p.add_argument("--quick",action="store_true")
    run(p.parse_args())
