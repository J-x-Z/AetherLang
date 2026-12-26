"""Joint-shot BCE. Cross-check individual estimators and the full small law."""
import argparse
from bisect import bisect_right
from itertools import accumulate, product
import json
import math
from pathlib import Path
import statistics

from joint import amplitudes
from measure import ROOT, build, checksum, sample
from training import CONFIG, Sequence, must_fail, statistic, unpack

FIX = ROOT / "tests/regressions/learning04/shots.aeth"
TRAIN = ROOT / "examples/learning/train.aeth"
LIMITS = CONFIG["limits"]
CASES = [
    # width, shots, flip ppm, family, share last slot with inverted sign, trials
    (1,1,0,3,0,24), (1,3,40000,3,0,24), (2,2,0,3,0,24),
    (2,3,40000,3,1,24), (2,3,1000000,4,0,24), (2,3,500000,5,0,24),
    (4,256,40000,3,0,12), (12,16,0,3,1,2),
]


def require(value, detail):
    if not value:
        raise AssertionError(detail)


def head(q, theta, z, label):
    logit = theta[-1] + math.fsum(a*b for a,b in zip(theta[2*q:], z))
    loss = max(0., logit) - label*logit + math.log1p(math.exp(-abs(logit)))
    signal = 1/(1+math.exp(-logit))-label
    return logit, loss, [signal*x for x in (*z, 1.)]


def owner(q, tied, i):
    return q-1 if tied and i==2*q-1 else i


def ideal(q, theta, kind, tied, occurrence=None, delta=0.):
    # Independent construction from single-qubit rotations and bit
    # permutations. No simulator IR or parameter map is imported.
    a = [theta[owner(q,tied,i)] + (delta if i==occurrence else 0.) for i in range(2*q)]
    if tied:
        a[-1] *= -1
    psi = amplitudes(q,a,.37,-.25,kind!=4)
    return [v*v for v in psi]


def distribution(q, p, flip):
    # Sum all possible independent readout masks analytically.
    def weight(i,j):
        n = (i^j).bit_count()
        return flip**n*(1-flip)**(q-n)
    return [math.fsum(weight(i,j)*v for i,v in enumerate(p)) for j in range(len(p))]


def features(q, words):
    return [1-2*sum((b>>i)&1 for b in words)/len(words) for i in range(q)]


def exact(q, k, flip, kind, tied, theta, label):
    # Enumerate EVERY sequence of K complete words, including repeats.
    # Product rule on the joint distribution, independent of Monte Carlo.
    words = list(product(range(2**q),repeat=k))
    zs = [features(q,w) for w in words]

    def evaluate(t, prob=None):
        if prob is None:
            prob = distribution(q,ideal(q,t,kind,tied),flip)
        return math.fsum(math.prod(prob[w] for w in seq)*head(q,t,z,label)[1]
                         for seq,z in zip(words,zs))

    freq = distribution(q,ideal(q,theta,kind,tied),flip)
    shifts = [tuple(distribution(q,ideal(q,theta,kind,tied,i,sign*math.pi/2),flip)
                    for sign in (1,-1)) for i in range(2*q)] if kind!=5 else []
    analytic = [0.] * len(theta)
    naive = [0.] * (2*q)
    for i,(plus,minus) in enumerate(shifts):
        naive[owner(q,tied,i)] += (evaluate(theta,plus)-evaluate(theta,minus))/2
    for seq,z in zip(words,zs):
        mass = math.prod(freq[w] for w in seq[:-1])
        _,loss,deriv = head(q,theta,z,label)
        for i,d in enumerate(deriv):
            analytic[2*q+i] += mass*freq[seq[-1]]*d
        for i,(plus,minus) in enumerate(shifts):
            analytic[owner(q,tied,i)] += k*mass*(plus[seq[-1]]-minus[seq[-1]])*loss/2
    numeric = []
    for i in range(len(theta)):
        if kind==5 and i<2*q:
            numeric.append(0.)
            continue
        delta = 2e-5
        left,right = theta[:],theta[:]
        left[i] -= delta
        right[i] += delta
        numeric.append((evaluate(right)-evaluate(left))/(2*delta))
    error = max(abs(a-b) for a,b in zip(numeric,analytic))
    wrong = max(abs(a-b) for a,b in zip(numeric,naive))
    require(error < LIMITS["quantum_central"], (label,theta,numeric,analytic))
    return dict(label=label,distribution=freq,words=len(words),loss=evaluate(theta),
                analytic=analytic,numeric=numeric,max_abs=error,whole_loss_shift_error=wrong)


def replay(lines):
    out = []
    for q,k,ppm,kind,tied,repeat in CASES:
        rng = Sequence(23)
        flip = ppm / 1000000
        pairs = 0 if kind==5 else 2*q
        error = 0.
        samples = []
        for trial in range(repeat):
            line = next(lines).split()
            code = list(map(int,line[:6]))
            require(code == [q,k,ppm,kind,tied,trial],code)
            state,draws,circuits = map(int,line[6:9])
            logit,loss,*row = map(float,line[9:])
            n = 3*q+1
            w = row[:n]
            if trial==0:
                theta = w
                base = list(accumulate(ideal(q,w,kind,tied)))
                shifted = [[list(accumulate(ideal(q,w,kind,tied,i,sign*math.pi/2)))
                            for sign in (1,-1)] for i in range(pairs)]
            require(w==theta and len(row)==2*n+q,code)

            def draw(cdf):
                b = bisect_right(cdf,rng.unit()*cdf[-1])
                require(b<len(cdf),b)
                return b ^ sum((rng.unit()<flip)<<j for j in range(q))

            bits = [draw(base) for _ in range(k)]
            z = features(q,bits)
            y = trial%2
            a,b,tail = head(q,w,z,y)
            g = [0.]*(2*q)+tail
            for i,pair in enumerate(shifted):
                plus,minus = [head(q,w,features(q,bits[:-1]+[draw(cdf)]),y)[1] for cdf in pair]
                g[owner(q,tied,i)] += k*(plus-minus)/2
            observed = [logit,loss]+row[n:]
            predicted = [a,b]+z+g
            require((state,draws,circuits)==(rng.x,(k+2*pairs)*(trial+1),(1+2*pairs)*(trial+1)), code)
            require(all(map(math.isfinite,observed)), observed)
            error = max(error,max(abs(x-y) for x,y in zip(observed,predicted)))
            require(error < LIMITS["torch_max_abs"], (code,error,observed,predicted))
            samples.append([state,*observed])
        enum = [exact(q,k,flip,kind,tied,theta,y) for y in (0,1)] if q<=2 else []
        out.append(dict(width=q,k=k,ppm=ppm,kind=kind,tied=tied,draws=draws,circuits=circuits,
                        theta=theta,replayed=samples,max_abs=error,enumerated=enum))
    require(next(lines,None) is None,"unexpected extra estimator")
    require(max(r["whole_loss_shift_error"] for c in out for r in c["enumerated"])>1e-4,
            "negative control failed to distinguish naive whole-loss shift")
    return out

def rows(raw):
    return [json.loads(line) for line in raw.splitlines()]


def smoke(exe, out):
    checks = []
    text,_ = sample([exe,"--help"])
    require(b"--joint-train SHOTS FLIP_PPM" in text, text)
    half,whole,continued = (out/name for name in ("half.anm","whole.anm","next.anm"))
    for task,kind,k,ppm in ((1,3,1,0),(2,3,256,40000),(2,4,8,0),(1,5,3,1000000)):
        cfg = ["--joint-train", k, ppm]
        sample([exe,"fit",task,kind,11,2,half,*cfg])
        sample([exe,"resume",task,half,3,continued,*cfg])
        sample([exe,"fit",task,kind,11,5,whole,*cfg])
        require(whole.read_bytes()==continued.read_bytes(), (task,kind,k))
        checks.append(dict(task=task,kind=kind,k=k,ppm=ppm,sha256=checksum(continued)))
    bad = [
        ["fit",1,1,11,1,whole,"--joint-train",4,0],
        ["fit",1,2,11,1,whole,"--joint-train",4,0],
        ["fit",1,3,11,1,whole,"--joint-train",0,0],
        ["fit",1,3,11,1,whole,"--joint-train",1048577,0],
        ["resume",1,half,1,whole,"--joint-train",4,1000001],
        ["resume",1,half,1,whole,"--joint-train",1],
        ["resume",1,half,1,whole,"--joint-train",0,1],
        ["resume",2,half,1,whole,"--joint-train",256,40000],
    ]
    digest = checksum(whole)
    for args in bad:
        must_fail(list(map(str,[exe,*args])))
        require(checksum(whole)==digest, args)
    return dict(resume=checks,rejected=len(bad))


def evaluate(exe, path, mode, seed):
    k,ppm = CONFIG["conditions"][mode]
    trials = CONFIG["warmup"]+CONFIG["repeats"]
    raw,info = sample([exe,"score",path,k,ppm,seed+7103,1,trials,*(["--joint"] if k else [])])
    scores = rows(raw)
    first = scores[0]
    require(len(scores)==trials and first["n"]==128 and first["shots"]==128*k,first)
    for row in scores:
        require(row["measurement"]==("joint" if k else "exact") and math.isfinite(row["loss"]),row)
        require(all(row[k]==first[k] for k in ("kind","dataset","n","correct","loss","shots","circuits")),row)
    return dict(first,accuracy=first["correct"]/128,raw_ns=[r["inference_ns"] for r in scores[1:]],
                total_shots=trials*first["shots"],total_circuits=trials*first["circuits"],process=info)


def fit(exe, out, task, seed, variant, mode, budget=0, *, elapsed=False):
    import gzip
    kind = CONFIG["classifiers"][variant]
    key = f"{task}-{variant}-{mode}-{seed}"
    file = out/(key+".anm")
    k,ppm = (0,0) if budget else CONFIG["conditions"][mode]
    extra = ["--joint-train",k,ppm] if k else []
    if budget:
        extra = ["--elapsed-ns",budget] if elapsed else [budget]
    raw,info = sample([exe,"fit",task,kind,seed,65536 if budget else CONFIG["epochs"],file,*extra])
    history = rows(raw)
    total = history.pop()
    state = unpack(file)
    require(state["checkpoint"] and total["steps"]==8*len(history) and
            state["epoch"]==total["epoch"]==len(history), key)
    reverses = len(history)*128 if kind in (3,4) and not k else 0
    require(total["joint_shots"]==k and total["flip_ppm"]==ppm and total["reverses"]==reverses,key)
    for i,row in enumerate(history,1):
        require(row["epoch"]==i and all(math.isfinite(row[f]) for f in ("loss","val_loss","variance")), key)
    if budget:
        before = history[-2]["fit_ns"] if len(history)>1 else 0
        charged = total["fit_ns"]
        if elapsed:
            before,charged = total["before_last_ns"],total["total_ns"]
        require(before<budget<=charged and total["training_words"]==0,key)
    else:
        calls = 16 if k and kind!=5 else 0
        count = CONFIG["epochs"]*128
        require(len(history)==CONFIG["epochs"] and total["circuits"]==(1+calls)*count and
                total["training_words"]==(k+calls)*count and total["validation_circuits"]==48*len(history),key)
    curve = out/(key+".jsonl.gz")
    curve.write_bytes(gzip.compress(raw,compresslevel=5,mtime=0))
    record = dict(key=key,seed=seed,task=task,variant=variant,condition=mode,fit=total,train=info,
                  budget_ns=budget,sha256=checksum(file),order=state["order"],curve_sha256=checksum(curve),
                  variance=statistics.mean(r["variance"] for r in history))
    if budget:
        record.update(first=history[0],previous=history[-2] if len(history)>1 else None,last=history[-1])
    else:
        record.update(curve=history)
    return record


def elapsed_study(exe, out):
    """Fresh pairs, including the cost of validating and reporting each epoch."""
    out.mkdir()
    pairs, summary = [], {}
    for task,mode in product((1,2),CONFIG["conditions"]):
        group = []
        for seed in CONFIG["seeds"]:
            hybrid = fit(exe,out,task,seed,"hybrid",mode)
            target = hybrid["fit"]["total_ns"]
            require(target>0,hybrid["key"])
            mlp = fit(exe,out,task,seed,"mlp-time",mode,target,elapsed=True)
            # Pick the stopping epoch before either held-out evaluation.
            for row,condition in ((hybrid,mode),(mlp,"exact")):
                require(row["fit"]["fit_ns"]+row["fit"]["validation_ns"]<=row["fit"]["total_ns"],row["key"])
                row["eval"] = evaluate(exe,out/(row["key"]+".anm"),condition,seed)
            group.append(dict(hybrid=hybrid,mlp=mlp,overrun_ns=mlp["fit"]["total_ns"]-target))
        pairs.extend(group)
        a = [p["hybrid"]["eval"]["accuracy"] for p in group]
        b = [p["mlp"]["eval"]["accuracy"] for p in group]
        summary[f"{task}-{mode}"] = dict(hybrid=statistic(a),mlp=statistic(b),
            difference=statistic([x-y for x,y in zip(a,b)]),
            overrun_ns=statistic([p["overrun_ns"] for p in group]))
    return dict(config=CONFIG,pairs=pairs,summary=summary)


def study(exe, out, models):
    # Fixed seeds, data splits and hyperparameters. Baseline checkpoints
    # from training.py must predate held-out scoring. No test-time tuning.
    h = json.loads((models/"training.json").read_bytes())
    require(not h["quick"] and h["protocol"]==CONFIG,"incompatible reference study")
    families = ("hybrid","no-entanglement","frozen")
    modes = ("finite","noisy")
    exact = {r["key"]:r for r in h["results"]}
    fits,controls,reference = [],[],{}
    for task in (1,2):
        for si,seed in enumerate(CONFIG["seeds"]):
            for variant in families:
                key = f"{task}-{variant}-{seed}"
                original = models/(key+".anm")
                require(checksum(original)==exact[key]["sha256"],key)
                state = unpack(original)
                baseline = {mode:evaluate(exe,original,mode,seed) for mode in modes}
                reference[key] = dict(sha256=checksum(original),eval=baseline)
                for mode in modes[::(1 if si%2==0 else -1)]:
                    record = fit(exe,out,task,seed,variant,mode)
                    require(record["order"]==state["order"],"sampling changed data order")
                    path = out/(record["key"]+".anm")
                    record["eval"] = {c:evaluate(exe,path,c,seed) for c in CONFIG["conditions"]}
                    fits.append(record)
                    if variant=="hybrid":
                        cost = fit(exe,out,task,seed,"mlp-time",mode,record["fit"]["fit_ns"])
                        cost["eval"] = evaluate(exe,out/(cost["key"]+".anm"),"exact",seed)
                        controls.append(cost)
            print(f"  task {task}, seed {seed}",flush=True)
    summary = {}
    for task,variant,mode in product((1,2),families,modes):
        group = [r for r in fits if (r["task"],r["variant"],r["condition"])==(task,variant,mode)]
        require([r["seed"] for r in group]==CONFIG["seeds"],(task,variant,mode))
        acc = [r["eval"][mode]["accuracy"] for r in group]
        old = [reference[f"{task}-{variant}-{s}"]["eval"][mode]["accuracy"] for s in CONFIG["seeds"]]
        result = dict(accuracy=statistic(acc),exact_fit=statistic(old),
                      vs_exact_fit=statistic([x-y for x,y in zip(acc,old)]),
                      variance=statistic([r["variance"] for r in group]),
                      fit_ms=statistic([r["fit"]["fit_ns"]/1e6 for r in group]),
                      predict_ms=statistic([statistics.median(r["eval"][mode]["raw_ns"])/1e6 for r in group]),
                      max_rss=max((r["train"]["rss_bytes"] or 0 for r in group)))
        if variant=="hybrid":
            control = [r["eval"]["accuracy"] for r in controls if r["task"]==task and r["condition"]==mode]
            result.update(matched_mlp=statistic(control),vs_matched_mlp=statistic([x-y for x,y in zip(acc,control)]))
        summary[f"{task}-{variant}-{mode}"]=result
    return dict(config=CONFIG,reference=reference,fits=fits,controls=controls,summary=summary)

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler",type=Path,required=True)
    p.add_argument("--seed",type=Path)
    p.add_argument("--work-dir",type=Path,required=True)
    p.add_argument("--models",type=Path,help="run the fixed 60 fits plus 20 time-matched MLP controls")
    p.add_argument("--elapsed",action="store_true",help="30 additional pairs matched by total training duration")
    p.add_argument("--sanitize",action="store_true")
    args = p.parse_args()
    out = args.work_dir.resolve()
    out.mkdir(parents=True,exist_ok=True)
    report = dict(protocol=checksum(TRAIN.parent/"protocol.json"),checks={})
    for driver,name in [(args.compiler,"native"),(args.seed,"seed")]:
        if not driver:
            continue
        for backend in ("llvm","c"):
            key = name+"-"+backend
            print("Checking",key,flush=True)
            exe = out/key
            meta = build(driver,FIX,exe,backend)
            data,run = sample([exe])
            checks = replay(iter(data.decode().splitlines()))
            record = dict(build=meta,process=run,cases=checks)
            report["checks"][key] = record
            if args.sanitize:
                unit = exe.with_suffix(".c" if backend=="c" else ".ll")
                sample([driver,"build",FIX,"--sysroot",ROOT,"--backend",backend,"-O0",
                        "--emit-"+backend,"-o",unit])
                image = out/(key+"-sanitize")
                sample(["clang","-O1","-fsanitize=address,undefined","-fno-sanitize-recover=all",
                        unit,"-lm","-o",image])
                output,record["sanitized"] = sample([image])
                replay(iter(output.decode().splitlines()))
    exe = out/"train"
    report["trainer"] = build(args.compiler,TRAIN,exe)
    report["recovery"] = smoke(exe,out)
    if args.models:
        report["study"] = study(exe,out,args.models.resolve())
    if args.elapsed:
        report["elapsed"] = elapsed_study(exe,out/"elapsed")
    (out/"shots.json").write_text(json.dumps(report,allow_nan=False,indent=2)+"\n")
    print("Sampled-risk checks passed",out/"shots.json")


if __name__=="__main__":
    main()
