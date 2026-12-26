"""Replay joint terminal Z shots and paired bit flips. No training or tuning."""
import argparse
from bisect import bisect_right
import json
import math
from pathlib import Path
import statistics
from measure import ROOT,build,checksum,sample
from training import CONFIG,Sequence,must_fail,statistic,unpack


def amplitudes(q,theta,x,y,entangle=True):
    # Real product state followed by basis permutations and local RY.
    psi=[1.]
    for j in range(q):
        a=math.pi*j/q
        t=1.35*(x*math.cos(a)+y*math.sin(a))/2
        psi=[v*math.cos(t) for v in psi]+[v*math.sin(t) for v in psi]
    for d in (0,1):
        if entangle:
            order=list(range(q)) if d==0 else list(reversed(range(q)))
            for src,dst in zip(order,order[1:]):
                psi=[psi[b^(((b>>src)&1)<<dst)] for b in range(len(psi))]
        for j in range(q):
            t=theta[d*q+j]/2
            c,s=math.cos(t),math.sin(t)
            psi=[c*v+(s if b&(1<<j) else -s)*psi[b^(1<<j)] for b,v in enumerate(psi)]
    total=math.fsum(v*v for v in psi)
    assert abs(total-1)<1e-12
    return psi


def oracle(q,theta,x,y,rng,flip,entangle=True,shots=256):
    psi=amplitudes(q,theta,x,y,entangle)
    cumulative=[]
    mass=0.
    for v in psi:
        mass+=v*v
        cumulative.append(mass)
    counts=[0]*q
    for _ in range(shots):
        word=bisect_right(cumulative,rng.unit()*mass)
        assert word<len(psi)
        for j in range(q):
            counts[j]+=((word>>j)&1)^(rng.unit()<flip)
    z=[1-2*c/shots for c in counts]
    score=theta[-1]+math.fsum(w*v for w,v in zip(theta[2*q:],z))
    return z,score


def probe(compiler,d,backend):
    exe=d/("joint-"+backend)
    meta=build(compiler,ROOT/"tests/regressions/learning04/joint.aeth",exe,backend)
    out,run=sample([exe])
    assert len(out.splitlines())==18
    delta=0.
    for i,row in enumerate(out.splitlines()):
        n,t,state,logit,*fields=row.split()
        q=int(n)
        assert q==2*(1+i//3) and int(t)==i%3 and len(fields)==4*q+1
        rng=Sequence(11)
        z,score=oracle(q,list(map(float,fields[:-q])),.37,-.25,rng,(0.,1.,.04)[int(t)])
        assert rng.x==int(state) and z==list(map(float,fields[-q:]))
        delta=max(delta,abs(float(logit)-score))
        assert delta<=CONFIG["limits"]["browser_probability"]
    return dict(build=meta,run=run,rows=18,ghz_words=6*4096,max_logit_abs=delta)


def heldout(compiler,d,models):
    exe=d/"train"
    meta=build(compiler,ROOT/"examples/learning/train.aeth",exe)
    results=[]
    summary={}
    inputs={}
    for task in (1,2):
        raw=models/f"{task}-2.txt"
        inputs[task]=checksum(raw)
        data=[list(map(float,line.split())) for line in raw.read_text().splitlines()]
        assert len(data)==128
        for variant in ("hybrid","no-entanglement","frozen"):
            for mode in ("finite","noisy"):
                shots,ppm=CONFIG["conditions"][mode]
                acc=[]
                losses=[]
                for seed in CONFIG["seeds"]:
                    file=models/f"{task}-{variant}-{seed}.public"
                    m=unpack(file)
                    assert m["kind"]==CONFIG["classifiers"][variant] and m["dataset"]==task and m["width"]==4
                    trials=CONFIG["warmup"]+CONFIG["repeats"]
                    out,run=sample([exe,"score",file,shots,ppm,seed+7103,1,trials,"--joint"])
                    rows=list(map(json.loads,out.splitlines()))
                    rng=Sequence(seed+7103)
                    correct=0
                    loss=0.
                    for label,x,y in data:
                        _,v=oracle(4,m["weights"],x,y,rng,ppm/1e6,variant!="no-entanglement",shots)
                        correct+=((v>=0)==label)
                        loss+=max(0,v)-v*label+math.log1p(math.exp(-abs(v)))
                    loss/=len(data)
                    assert len(rows)==trials
                    for row in rows:
                        assert row["measurement"]=="joint" and row["circuits"]==row["n"]==128
                        assert row["shots"]==shots*128 and row["correct"]==correct
                        assert abs(row["loss"]-loss)<=CONFIG["limits"]["browser_probability"]
                    assert len({r["loss"] for r in rows})==1
                    acc.append(correct/128)
                    losses.append(rows[0]["loss"])
                    results.append(dict(task=task,variant=variant,mode=mode,seed=seed,rng=seed+7103,
                                  sha256=checksum(file),rows=rows,oracle_loss=loss,run=run))
                summary[f"{task}-{variant}-{mode}"]=dict(accuracy=statistic(acc),loss=statistic(losses))
    for file,flags in [("1-hybrid-11.public",["0","0"]),("1-mlp-11.public",["16","0"]),
                       ("1-hybrid-11.public",["16","1000001"]),("1-hybrid-11.public",["1048577","0"])]:
        must_fail([exe,"score",models/file,*flags,"11","1","--joint"])
    return dict(build=meta,protocol=CONFIG,inputs=inputs,summary=summary,results=results,
                shots=sum(v["rows"][0]["shots"] for v in results),
                shots_with_repeats=sum(r["shots"] for v in results for r in v["rows"]),
                median_ns=statistics.median(r["inference_ns"] for v in results for r in v["rows"][CONFIG["warmup"]:]),
                max_loss_abs=max(abs(v["rows"][0]["loss"]-v["oracle_loss"]) for v in results))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler",type=Path,required=True)
    parser.add_argument("--work-dir",type=Path,required=True)
    parser.add_argument("--models",type=Path)
    args=parser.parse_args()
    d=args.work_dir.resolve()
    d.mkdir(parents=True,exist_ok=True)
    result={b:probe(args.compiler,d,b) for b in ("c","llvm")}
    if args.models:
        result["heldout"]=heldout(args.compiler,d,args.models)
    (d/"joint.json").write_text(json.dumps(result,indent=2)+"\n")
    print("18 deterministic readouts, 24576 GHZ words per backend", "60 held-out comparisons" if args.models else "")


if __name__=="__main__":
    main()
