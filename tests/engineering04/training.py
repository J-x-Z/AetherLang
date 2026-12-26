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


def statistic(xs):
    n=len(xs)
    mean=statistics.mean(xs)
    # Student CI over independent training seeds, not over individual predictions.
    error=2.776445105*statistics.stdev(xs)/math.sqrt(n) if n==5 else None
    return {"mean":mean,"ci95":[mean-error,mean+error] if error is not None else None,"n":n}


def run(args):
    out=args.work_dir.resolve()
    out.mkdir(parents=True,exist_ok=True)
    exe=out/"train"
    evidence=dict(protocol=CONFIG,protocol_sha256=checksum(SRC/"protocol.json"),quick=args.quick,
                  build=build(args.compiler.resolve(),SRC/"train.aeth",exe,args.backend),
                  inputs={},results=[],summary={},paired={})
    evidence["files"]=verify_files(exe,out/"format")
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
                    calls=128*len(rows)*(1 if k==5 else 4)
                    assert result["circuits"]==calls and result["validation_circuits"]==48*len(rows)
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
