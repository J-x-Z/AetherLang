#!/usr/bin/env python3
"""Native structural-state checks. Without --measure no clocks are called.

. ./env.sh  # or export CC=/absolute/path/to/aether-cc
python3 -B representations.py --frozen SDK_C --work-dir DIR
python3 -B representations.py --frozen SDK_C --candidate SDK_D --work-dir DIR \
    --suite full --measure --pairs 8 --samples 24 --shots 4096

Every cell runs in a fresh process. One untimed run exports the complete
verification payload. Timed repeats stay in process and exclude output I/O.
The stages include instrument overhead. Compare the same mode and output only.
With --batch > 1, each sample is a block average including result checks,
not a single request latency. Only the outer wall and CPU clocks are active.
"""
import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import struct
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
import cpu

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from quantum_measure import GATE, pack_gates, sample_error, state
from quantum_reference import circuit, gate, simulate, density_error, phase_error

MODE = {0:"auto", 1:"blocks", 2:"tableau", 3:"sparse", 4:"mps", 5:"density",
        8:"routed", 10:"dense", 11:"trajectory", 12:"lindblad", 13:"mps-cap1", 99:"invalid"}
NAMES = {v:k for k,v in MODE.items()}
BUDGET = 64 << 20
TOL = cpu.PROTOCOL["fp64_small"]["amplitude_abs"]
STAGES = ("prepare", "execute", "convert", "noise", "observe", "export", "release", "cpu")
POOL = ("before_conversion", "after_conversion", "peak_execute", "peak_conversion", "peak_final")
ROUTE = ("selected", "reason", "components", "support", "capacity", "peak_bond", "swaps")
RESULT = ("x", "z", "true_ones", "reported", "draws", "jumps", "phase_flips", "pair_flips", "m2")
ACTIVE = ("auto", "dense", "blocks", "tableau", "sparse", "mps", "density")


def families():
    # The adjacent exchanges place the first wire of every Bell pair on
    # the left of the central cut. The exact rank there is 2**(n/2).
    def paired(n):
        gates = [g for q in range(0,n,2) for g in (gate("h",q),gate("cx",q,q+1))]
        for k in range(1,n//2):
            gates.extend(gate("swap",q-1,q) for q in range(2*k,k,-1))
        return circuit(n,*gates)

    def chain(n, first):
        return circuit(n,first,*(gate("cx",q-1,q) for q in range(1,n)))

    def product(n):
        return circuit(n,*(gate("ry",q,angle=0.52+q*0.083) for q in range(n)))

    def spreading(n):
        return circuit(n,*(gate("h",q) for q in range(n)),
                       *(gate("cz",q-1,q) for q in range(1,n)),
                       gate("rz",n-1,angle=-0.38))

    return {"ghz4":chain(4,gate("h",0)), "product4":product(4),
            "remote4":circuit(4,gate("ry",0,angle=0.71),gate("cx",0,3),gate("rz",1,angle=-0.33)),
            "crossed6":paired(6), "spread6":spreading(6),
            "low12":chain(12,gate("ry",0,angle=0.73)), "product12":product(12),
            "spread10":spreading(10), "ghz12":chain(12,gate("h",0))}


def jobs(suite):
    """(circuit name, route, expected error and stage, pool byte cap)."""
    for name, c in families().items():
        if suite == "smoke" and name not in ("ghz4","product4","remote4"):
            continue
        operations = c["gates"]
        clifford = not any(g["op"] in ("rx","ry","rz") for g in operations)
        local = all(len(g["q"]) == 1 or abs(g["q"][0]-g["q"][1]) == 1 for g in operations)
        for mode in ACTIVE:
            reject = None
            if mode == "tableau" and not clifford or mode == "mps" and not local:
                reject = (25,0)  # Q_UNSUPPORTED at admission
            if mode == "density" and c["qubits"] > 8:
                reject = (3,0)   # Q_LIMIT on the default density path
            yield name,mode,reject,BUDGET
        if not local:
            yield name,"routed",None,BUDGET
        if name in ("ghz4","product4","spread6","low12"):
            for mode in ("blocks-to-sparse","sparse-to-blocks"):
                yield name,mode,None,BUDGET
        if name in ("ghz4","product4"):
            for mode in ("blocks-to-mps","blocks-to-density","lindblad","trajectory"):
                yield name,mode,None,BUDGET
        if name == "ghz4":
            yield name,"invalid",(1,0),BUDGET
            yield name,"mps-cap1",(3,1),BUDGET
            yield name,"blocks-to-tableau",(25,2),BUDGET
        if name == "product4":
            yield name,"sparse-budget",(3,0),128
            yield name,"density-to-blocks",(25,2),BUDGET


def expected(c):
    amplitudes = simulate(c)
    p = sum(abs(v)**2 for v in amplitudes[1::2])
    x = sum(2*(u.conjugate()*v).real for u,v in zip(amplitudes[::2],amplitudes[1::2]))
    return amplitudes,x,p


def describe(inputs, mode, budget, shots):
    c, (ket, _, _), _ = inputs
    gates = c["gates"]
    spans = [abs(g["q"][0]-g["q"][1]) for g in gates if len(g["q"]) == 2]
    return dict(qubits=c["qubits"], gates=len(gates), two_wire=len(spans),
                nonlocal_gates=sum(v > 1 for v in spans), max_span=max(spans,default=0),
                tableau_gate_set=not any(g["op"] in ("rx","ry","rz") for g in gates),
                reference_nonzero=sum(v != 0 for v in ket), budget_bytes=budget,
                noisy=mode in ("trajectory","lindblad"), shots=shots if mode == "trajectory" else 0)


def channel(ket):
    """Exact single-bin matrix from the two amplitude-damping Kraus paths
    followed by independent Z and ZZ dephasing factors. No stochastic input.
    """
    out = []
    survive = math.exp(-0.42*0.5)
    for i,u in enumerate(ket):
        for j,v in enumerate(ket):
            z = u*v.conjugate()*math.sqrt(survive)**((i&1)+(j&1))
            if not (i|j)&1:
                z += (1-survive)*ket[i+1]*ket[j+1].conjugate()
            if (i^j)&1:
                z *= math.exp(-0.12*0.5)
            if ((i^j)&3) in (1,2):
                z *= math.exp(-2*0.10*0.5)
            out.append(z)
    return out


def verify(mode, data, obs, want, shots, cells):
    ket,x,p = want
    if mode in ("lindblad","trajectory"):
        x *= math.exp(-0.5*(0.42/2+0.12+2*0.10))
        p *= math.exp(-0.42*0.5)
    if mode == "trajectory":
        assert not data and obs["draws"] == 5*shots and obs["m2"] >= 0
        checks = {}
        for key, target in (("true_ones",p), ("reported",0.03*(1-p)+0.96*p)):
            k = obs[key]
            assert 0 <= k <= shots
            record = sample_error([math.sqrt(1-target),math.sqrt(target)],
                                  struct.pack("<QQ",shots-k,k),shots,cells)
            assert record["maximum"] <= record["tolerance"], record
            checks[key] = record
        diff = abs(obs["x"]-x)
        # A trajectory Pauli value has range [-1,1]. The bin tail uses [0,1].
        limit = 2*checks["true_ones"]["tolerance"]
        assert diff <= limit and abs(obs["z"]-(1-2*obs["true_ones"]/shots)) <= TOL
        checks.update(x_abs=diff,x_limit=limit,x_standard_error=math.sqrt(obs["m2"]/((shots-1)*shots)))
        return checks

    err = max(abs(obs["x"]-x),abs(obs["z"]-(1-2*p)))
    assert math.isfinite(err) and err <= TOL, (mode,obs,x,p)
    output = state(data)
    if mode == "lindblad":
        rho = channel(ket)
        assert len(output) == len(rho) and all(math.isfinite(abs(v)) for v in output)
        error = dict(maximum=max(abs(a-b) for a,b in zip(rho,output)),
                     trace_error=abs(sum(output[::len(ket)+1])-1))
        assert error["trace_error"] <= TOL
    elif mode == "density":
        error = density_error(ket,output)
        assert all(error[k] <= TOL for k in ("trace_error","purity_error","hermiticity"))
    else:
        error = phase_error(ket,output)
        assert error["norm_error"] <= TOL
        error["absolute_phase_max"] = max(abs(a-b) for a,b in zip(ket,output))
        if mode in ("dense","blocks","sparse"):
            assert error["absolute_phase_max"] <= TOL
    assert error["maximum"] <= TOL, (mode,error)
    error["observable_max"] = err
    return error


def build(args, directory, env):
    cc = Path(env.get("CC", args.frozen/"aether-cc")).absolute()
    if not cc.is_file():
        raise ValueError("CC must point to a compiler driver")
    env["CC"] = str(cc)
    timer = directory/"timer.o"
    subprocess.run([cc, "-std=c11", "-O2", "-c", HERE/"timer.c", "-o", timer],
                   env=env, cwd=directory, check=True, timeout=60)
    binaries = {}
    for arm, (compiler, root, ident) in cpu.candidates(args).items():
        exe = directory/arm
        subprocess.run([compiler, "build", HERE/"representations.aeth", "--sysroot", root,
                        "--backend", args.backend, "-O2", "--link-object", timer, "-o", exe],
                       env=env, cwd=directory, check=True, timeout=180)
        libs = cpu.libid(root)
        for name in ("quantum_tableau","quantum_sparse","quantum_mps","quantum_mps_route",
                     "quantum_density","quantum_open","vq_migrate"):
            libs[name+".aeth"] = cpu.checksum(root/"stdlib"/(name+".aeth"))
        binaries[arm] = dict(compiler=ident, library=libs, exe=cpu.checksum(exe), bytes=exe.stat().st_size)
    driver = subprocess.check_output([cc,"--version"],env=env,text=True).splitlines()[0]
    return dict(binaries=binaries, driver=driver, driver_sha256=cpu.checksum(cc))


def invoke(directory, arm, circuit_name, inputs, spec, seed, args, cells, env):
    mode, rejection, budget = spec
    source, _, dest = mode.removesuffix("-budget").partition("-to-")
    c, want, gates = inputs[circuit_name]
    measured = args.measure and rejection is None
    iterations = args.samples if measured else 0
    output = directory/"verification.bin"
    assert not output.exists()
    cmd = [directory/arm,gates,c["qubits"],NAMES[source],NAMES[dest] if dest else 0,seed,
           args.shots,budget,iterations,output]
    if args.batch > 1:
        cmd.append(args.batch)
    if measured:
        buf, process = cpu.sample(cmd,cwd=directory,env=env,timeout=240)
    else:
        buf = subprocess.check_output(list(map(str,cmd)),cwd=directory,env=env,timeout=60)
    lines = buf.decode("ascii").splitlines()
    if rejection is not None:
        assert lines == ["rejected %d %d"%rejection] and not output.exists(), (spec,lines[:3])
        return dict(status="rejected",error=rejection[0],stage=("prepare","execute","convert")[rejection[1]])
    assert len(lines) == 3+iterations, (arm,circuit_name,mode,lines[:3])
    def fields(line, name, keys, real=()):
        key,*vals = line.split()
        assert key == name and len(keys) == len(vals)
        return {k:float(v) if k in real else int(v) for k,v in zip(keys,vals)}
    route = fields(lines[0],"route",ROUTE)
    selected = MODE[route["selected"]]
    if source == "auto":
        assert selected in ("blocks","tableau","sparse","mps")
    else:
        assert selected == (dest or source), (mode,selected)
    if selected == "routed":
        assert route["swaps"] > 0
    if selected == "mps" and circuit_name == "crossed6":
        assert route["peak_bond"] == 8
    pool = fields(lines[1],"pool",POOL)
    assert 0 < pool["before_conversion"] <= pool["peak_execute"] <= pool["peak_conversion"]
    assert 0 < pool["after_conversion"] <= pool["peak_conversion"] <= pool["peak_final"] <= budget
    obs = fields(lines[2],"result",RESULT,{"x","z","m2"})
    assert all(math.isfinite(v) for v in obs.values())
    if selected == "trajectory":
        assert not output.exists()
        data = b""
    else:
        data = output.read_bytes()
        output.unlink()
    errors = verify(selected,data,obs,want,args.shots,cells)
    result = dict(status="ok",selected=selected,route=route,pool_bytes=pool,observation=obs,
                  output_bytes=len(data),error=errors,output_sha256=hashlib.sha256(data).hexdigest(),
                  semantic_sha256=hashlib.sha256(lines[2].encode()+data).hexdigest())
    if measured and args.batch > 1:
        blocks = [fields(line,"block",("wall","cpu")) for line in lines[3:]]
        assert all(b["wall"] > 0 and b["cpu"] >= 0 for b in blocks)
        result.update(blocks_ns=blocks, wall_ns=[b["wall"]/args.batch for b in blocks],
                      process_rss_bytes=process["rss_bytes"],
                      stages_ns={"cpu":[b["cpu"]/args.batch for b in blocks]})
    elif measured:
        times = [fields(line,"ns",STAGES) for line in lines[3:]]
        totals = [sum(t[k] for k in STAGES[:-1]) for t in times]
        assert all(total > 0 for total in totals)
        active = ["prepare","execute","release","cpu"]
        if selected != "trajectory":
            active.append("observe")
        if dest or selected == "lindblad":
            active.append("convert")
        if selected in ("trajectory","lindblad"):
            active.append("noise")
        if selected in ("blocks","tableau","sparse","mps","routed"):
            active.append("export")
        result.update(wall_ns=totals,process_rss_bytes=process["rss_bytes"],
                      stages_ns={k:[t[k] for t in times] for k in active})
        # Time to the two local observables excludes full-state extraction
        # and disposal. It is not the cost of a separate completed request.
        result["stages_ns"]["through_observation"] = [sum(t[k] for k in STAGES[:5]) for t in times]
    return result


def summarize(rows, arms, measured):
    result = {}
    for arm in arms:
        values = [r["results"][arm] for r in rows]
        first = values[0]
        if first["status"] == "rejected":
            result[arm] = first
            continue
        assert all((v["selected"],v["route"]) == (first["selected"],first["route"]) for v in values)
        rec = result[arm] = dict(status="ok",selected=first["selected"],route=first["route"],
                                 output_bytes=first["output_bytes"],pool_bytes=first["pool_bytes"])
        assert all(v["pool_bytes"] == first["pool_bytes"] for v in values)
        if first["selected"] == "trajectory":
            rec["output_kind"] = "sampled_moments"
            rec["max_x_error"] = max(v["error"]["x_abs"] for v in values)
            rec["max_bin_error"] = max(v["error"][k]["maximum"] for v in values
                                       for k in ("true_ones","reported"))
        else:
            rec["output_kind"] = "density_matrix" if first["selected"] in ("density","lindblad") else "state"
            rec["max_error"] = max(v["error"]["maximum"] for v in values)
            rec["max_observable_error"] = max(v["error"]["observable_max"] for v in values)
        if measured:
            peaks = [v["process_rss_bytes"] for v in values if v["process_rss_bytes"] is not None]
            rec.update(ns=cpu.stats([t for v in values for t in v["wall_ns"]]),
                       means=[sum(v["wall_ns"])/len(v["wall_ns"]) for v in values],
                       peak_bytes=cpu.stats(peaks) if peaks else None,
                       stages={stage:cpu.stats([t for v in values for t in v["stages_ns"][stage]])
                               for stage in first["stages_ns"]})
    pairs = None
    if measured and len(arms) == 2 and result["C"]["status"] == "ok":
        if result["C"]["selected"] == result["D"]["selected"]:
            pairs = cpu.compare(result,"C","D")
    return dict(arms=result,comparable_costs=pairs)


def table(path, summary):
    keys = ["circuit","mode","arm","status","selected","error","stage","output_kind","output_bytes",
            *next(iter(summary.values()))["inputs"],"max_error","max_observable_error","max_x_error",
            "max_bin_error",*ROUTE[1:],*POOL,"samples","rss_max_bytes","wall_median_ns",
            "wall_p95_ns","wall_p99_ns","through_observation_median_ns",*(k+"_median_ns" for k in STAGES)]
    with path.open("w",newline="") as f:
        writer = csv.DictWriter(f,fieldnames=keys)
        writer.writeheader()
        for key,records in summary.items():
            name,route = key.split("/")
            for arm,item in records["arms"].items():
                row = dict(circuit=name,mode=route,arm=arm,**records["inputs"])
                row.update({k:item[k] for k in keys if k in item})
                row.update(item.get("pool_bytes",{}))
                row.update({k:v for k,v in item.get("route",{}).items() if k!="selected"})
                if "ns" in item:
                    row["samples"] = item["ns"]["n"]
                    row["rss_max_bytes"] = (item["peak_bytes"] or {}).get("max")
                    for k in ("median","p95","p99"):
                        row["wall_"+k+"_ns"] = item["ns"].get(k)
                    row.update({k+"_median_ns":v["median"] for k,v in item["stages"].items()})
                writer.writerow(row)


def pair_order(matrix, rounds, rotate):
    """Rotate the first workload independently of the C/D order inside each pair."""
    if not rotate:
        for i, (_, _, error, _) in enumerate(matrix):
            for r in range(1 if error else rounds):
                yield i, r
        return
    # One CD and one DC at each launch position. Start away from case zero.
    for r in range(rounds):
        for pos in range(len(matrix)):
            yield (pos + 1 + r//2) % len(matrix), r


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--frozen",type=Path,required=True)
    p.add_argument("--candidate",type=Path)
    p.add_argument("--runtime",type=Path,help="optional candidate stdlib root")
    p.add_argument("--work-dir",type=Path,required=True)
    p.add_argument("--backend",choices=("llvm","c"),default="llvm")
    p.add_argument("--suite",choices=("smoke","full"),default="smoke")
    p.add_argument("--only",choices=list(families()),nargs="+")
    p.add_argument("--modes",choices=sorted({r for _,r,_,_ in jobs("full")}),nargs="+")
    p.add_argument("--rotate", action="store_true",
                   help="balance a focused sample across process launch positions and arm order")
    p.add_argument("--measure",action="store_true",help="enable timed repeats and process RSS")
    p.add_argument("--pairs",type=int,default=cpu.PROTOCOL["target_pairs"])
    p.add_argument("--samples",type=int,default=24)
    p.add_argument("--batch",type=int,default=1,help="1..256 complete trials per clock interval")
    p.add_argument("--shots",type=int)
    p.add_argument("--seed",type=int,default=53)
    p.add_argument("--alternate-kits",action="store_true")
    args = p.parse_args()
    args.historical = None
    args.arms = ["C","D"] if args.candidate else ["C"]
    if args.shots is None:
        args.shots = 4096 if args.measure else 128
    if (not __debug__ or sys.byteorder!="little" or not 2 <= args.shots <= 1048576
            or not 1 <= args.batch <= 256 or (args.batch != 1 and not args.measure)
            or not 1 <= args.samples <= 1024 or not 1 <= args.pairs <= 40
            or not 0 <= args.seed <= 900000 or (args.runtime and not args.candidate)):
        p.error("use assertions on a little-endian host, valid bounds and --candidate with --runtime")
    rounds = args.pairs if args.measure else 1
    matrix = [(name,mode,err,cap) for name,mode,err,cap in jobs(args.suite)
              if (not args.only or name in args.only) and (not args.modes or mode in args.modes)]
    if not matrix:
        p.error("empty suite after filtering")
    if args.rotate and (not args.measure or len(args.arms) != 2 or
                        any(case[2] for case in matrix) or rounds % (2*len(matrix)) or
                        args.samples * rounds * len(matrix) > 65536):
        p.error("--rotate requires two timed arms, successful cases, complete cycles of "
                "2 x case count pairs and at most 65536 observations per arm")
    # Two true bins, two reported bins, and one Pauli mean, across the full family.
    cells = 5*rounds*len(args.arms)*sum(mode=="trajectory" for _,mode,_,_ in matrix)
    args.work_dir.mkdir(parents=True,exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix="representations-",dir=args.work_dir.resolve()))
    print(dest,flush=True)
    env = dict(os.environ,TMPDIR=str(dest))
    for k in ("AETHC","AETHER_PATH","AETHER_SYSROOT","AETHER_BACKEND"):
        env.pop(k,None)
    context = dict(schema=1,platform=platform.platform(),backend=args.backend,optimization=2,
                   suite=args.suite,seed=args.seed,shots=args.shots,rounds=rounds,measured=args.measure,
                   samples=args.samples if args.measure else 0,sampling_cells=cells,matrix=matrix,batch=args.batch,rotate=args.rotate,
                   sources={n:cpu.checksum(HERE/n) for n in
                            ("representations.py","representations.aeth","timer.c","protocol.json","cpu.py")},
                   references={n:cpu.checksum(HERE.parent/n) for n in ("quantum_measure.py","quantum_reference.py")},
                   workload="Circuit built before trials. Task setup includes QISA generation and validation. "
                   "Export is in-memory dense materialization only. Payload I/O is untimed. "
                   "Task release includes cancellation. Pool peaks are cumulative charges, not process RSS. "
                   "Trajectory sampling and exact matrix evolution have different output contracts.",
                   builds=build(args,dest,env))
    cases = {name:c for name,c in families().items() if any(name == row[0] for row in matrix)}
    cpu.dump(dest/"fixtures.json",cases)
    inputs = {}
    for name,c in cases.items():
        gates = dest/(name+".gates")
        gates.write_bytes(b"".join(GATE.pack(k,q,control,0,a) for k,q,control,a in pack_gates(c)))
        inputs[name] = (c,expected(c),gates)
    context["fixtures_sha256"] = cpu.checksum(dest/"fixtures.json")
    cpu.dump(dest/"context.json",context)
    summary = {}
    with (dest/"raw.jsonl").open("w") as f:
        pending = {}
        for index, r in pair_order(matrix, rounds, args.rotate):
            name,mode,err,cap = matrix[index]
            key = name+"/"+mode
            seed = args.seed+101*r
            order = args.arms if (index+r)%2 == 0 else args.arms[::-1]
            results = {arm:invoke(dest,arm,name,inputs,(mode,err,cap),seed,args,cells,env)
                       for arm in order}
            row = dict(key=key,pair=r,seed=seed,order=order,results=results)
            f.write(json.dumps(row,separators=(",",":"),allow_nan=False)+"\n")
            f.flush()
            if not err and len(results)==2:
                c,d = results["C"],results["D"]
                if c["selected"] == d["selected"]:
                    assert c["semantic_sha256"] == d["semantic_sha256"],(key,r,"bitwise drift")
            rows = pending.setdefault(key, [])
            rows.append(row)
            if not err and len(rows) != rounds:
                continue
            del pending[key]
            summary[key] = summarize(rows,args.arms,args.measure)
            summary[key]["inputs"] = dict(describe(inputs[name],mode,cap,args.shots),
                                          trials_per_sample=args.batch)
            cpu.dump(dest/"summary.json",summary)
            print(key,summary[key]["arms"]["C"]["status"],flush=True)
    assert not pending and len(summary) == len(matrix)
    table(dest/"cost.csv",summary)


if __name__=="__main__":
    main()
