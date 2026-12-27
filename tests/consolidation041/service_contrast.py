"""Matched loopback residency. One client rotates among three otherwise idle servers.

Only generated identities and the public model fixtures are accepted. Admission
is measured separately from inference. A cold service authenticates once,
whereas security_cost.py requires a fresh authorization on every dispatch.
"""
import argparse
from contextlib import ExitStack
import gzip
import hashlib
import json
import os
from pathlib import Path
import platform
import tempfile
import time

import psutil

from lifetime import ROOT, public_store, reference_forward
from service import Local, BATCH
from measure import checksum, sample
from cpu import stats, identity


ORDERS = ("CDG","GDC","DCG","GCD","CGD","DGC")
ARMS = ORDERS[0]
OPS = ("infer","simulate")
NAMES = ("mlp","hybrid")


def write(path, data):
    path.write_text(json.dumps(data,ensure_ascii=False,allow_nan=False,indent=2)+"\n")


def build(kits, lib, root, rounds, report):
    # Both releases include this application, shim and build script. Keep
    # the exact call sites fixed, change only the kit and the loading mode.
    inputs = ("scripts/build_inference.sh","runtime/tasks/platform.c","examples/inference/server.aeth",
              "examples/inference/reactor.aeth","examples/inference/protocol.aeth",
              "examples/inference/workers.aeth","examples/web/hybrid/models.mjs")
    report["common_sources"] = {f:checksum(kits["C"]/f) for f in inputs}
    assert all(checksum(kits["D"]/f)==h for f,h in report["common_sources"].items())
    assert checksum(ROOT/inputs[-1])==report["common_sources"][inputs[-1]]
    report["builds"] = {}
    exes = {}
    for name in ARMS:
        where = root/name
        where.mkdir()
        exes[name] = where/"server"
        report["builds"][name] = dict(tool=identity(kits[name]/"aethc-native"),runs=[])
    for i in range(rounds+1):
        for name in ORDERS[(i-1)%len(ORDERS)]:
            kit,exe = kits[name],exes[name]
            meta = report["builds"][name]
            env = {k:v for k,v in os.environ.items() if not k.startswith(("AETHER_","DYLD_"))}
            env.update(AETHC=str(kit/"aethc-native"),CC=str(kit/"aether-cc"),AETHER_BACKEND="llvm",
                       AETHER_PATH=str(kit/"stdlib"),PATH=str(kit)+os.pathsep+env["PATH"])
            cmd = ["sh",kit/"scripts/build_inference.sh"]
            if name=="G":
                cmd.extend(["--protected",lib])
            _,ob = sample([*cmd,exe],cwd=exe.parent,env=env)
            ob.pop("warnings",None)
            assert meta.setdefault("binary",checksum(exe))==checksum(exe)
            meta["bytes"] = exe.stat().st_size
            meta["runs"].append(dict(round=i,**ob))
    return exes


def request(server, op, expected):
    start = time.perf_counter_ns()
    answer = server.exchange({"op":op,"x":BATCH})
    elapsed = time.perf_counter_ns()-start
    assert answer["status"]=="ok"
    value = (answer["p"],answer["z"])
    # Both the probability and every hidden feature must still agree.
    assert all(len(a)==len(b) and all(abs(x-y)<2e-12 for x,y in zip(a,b))
               for a,b in zip(value,expected[op]))
    return elapsed,value


def admit(args,root,kits,exes,stack,report):
    servers = {}
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        w = Path(tmp)
        kit = kits["D"]
        _,db,recipient,report["store"] = public_store(w,kit/"aethc-native",kit,args.openssl,args.libcrypto)
        files = [w/(kind+".anm") for kind in NAMES]
        expected = {}
        for op,path in zip(OPS,files):
            rows = [reference_forward(path,x,y) for x,y in BATCH]
            expected[op] = ([v for v,_ in rows],[z for _,features in rows for z in features])
        ref = {}
        report["admission"] = []
        # One warmup, balanced restarts and then one independent long run.
        for i in range(args.pairs+2):
            for name in ORDERS[(i-1)%len(ORDERS)]:
                protected = name=="G"
                start = time.perf_counter_ns()
                if protected:
                    child = Local(exes[name],[db,w/"issuer.pub","15","1","12","1"],identity=recipient)
                else:
                    child = Local(exes[name],files)
                elapsed = time.perf_counter_ns()-start
                try:
                    host = psutil.Process(child.p.pid)
                    obs = dict(round=i,arm=name,ready_ns=elapsed,rss_bytes=host.memory_info().rss)
                    for op in OPS:
                        dt,val = request(child,op,expected)
                        assert ref.setdefault(op,val)==val
                        obs[op+"_ns"] = dt
                    report["admission"].append(obs)
                    if i==args.pairs+1:
                        servers[name] = child
                        stack.callback(child.kill)
                    else:
                        assert child.stop()["submitted"]==2
                finally:
                    if name not in servers:
                        child.kill()
        report["output_sha256"] = hashlib.sha256(json.dumps(ref,sort_keys=True).encode()).hexdigest()
    # The fixture, test identity and all its files are out of scope before
    # the resident phase. A worker can use only its private decoded model.
    return servers,ref


def observe(server, expected):
    counters = server.status()
    assert counters["submitted"]==counters["reaped"]==expected
    assert counters["errors"]==counters["active"]==counters["bytes"]==0
    host = psutil.Process(server.p.pid)
    return dict(pid=host.pid,rss=host.memory_info().rss,handles=host.num_fds(),counters=counters)


def hold(root,seconds,servers,ref,report):
    samples = {k:{op:[] for op in OPS} for k in ARMS}
    frames = []
    counts = 2
    def snapshot():
        current = {k:observe(server,counts) for k,server in servers.items()}
        row = dict(elapsed_s=(time.monotonic_ns()-start)/1e9,arms=current)
        frames.append(row)
        with (root/"observations.jsonl").open("a") as out:
            out.write(json.dumps(row,separators=(",",":"))+"\n")
        print(round(row["elapsed_s"],2),counts,[current[k]["rss"] for k in ARMS],flush=True)
    start = time.monotonic_ns()
    snapshot()
    steps,failures,last = 0,0,start
    while time.monotonic_ns()-start < seconds*10**9:
        # Use the same order distribution for both operations. Rotate
        # consecutive requests and the once-per-120 cancellation probes.
        op = OPS[steps%2]
        for k in ORDERS[(steps//2+steps%2)%6]:
            dt,values = request(servers[k],op,ref)
            assert values==ref[op]
            samples[k][op].append(dt)
        counts += 1
        if steps%120==0:
            for k in ORDERS[failures%6]:
                serv = servers[k]
                job = serv.submit(delay_ms=500)
                assert serv.cancel(job[2])=="cancelling"
                serv.finish(job,"cancelled")
                serv.finish(serv.submit(timeout_ms=4,delay_ms=50),"timeout")
                assert serv.cancel(job[2])=="stale"
                assert serv.exchange({"op":"infer","x":[[0]]})["status"]=="invalid"
            counts += 2
            failures += 1
        steps += 1
        now = time.monotonic_ns()
        if now-last>=60*10**9:
            snapshot()
            last = now
        remaining = seconds-(now-start)/1e9
        if remaining>0:
            time.sleep(min(0.05,remaining))
    snapshot()
    elapsed = frames[-1]["elapsed_s"]
    assert elapsed>=seconds and steps>=2 and failures>0
    data = dict(seconds=elapsed,requests_per_arm=counts,rounds=steps,cancel_cycles=failures,arms={})
    (root/"requests.json.gz").write_bytes(gzip.compress(json.dumps(samples).encode(),mtime=0))
    for k in ARMS:
        final = servers[k].stop()
        assert final["submitted"]==counts
        last = frames[-1]["arms"][k]["counters"]
        assert last["cancelled"]==last["timeouts"]==failures
        assert last["ok"]==steps+2
        rss = [f["arms"][k]["rss"] for f in frames]
        fds = [f["arms"][k]["handles"] for f in frames]
        assert len({f["arms"][k]["pid"] for f in frames})==1
        assert rss[-1]-rss[0]<8*1024**2 and fds[-1]<=fds[0]+1
        data["arms"][k] = dict(latency_ns={op:stats(samples[k][op]) for op in OPS},
            rss=dict(initial=rss[0],end=rss[-1],maximum_sampled=max(rss)),
            handles=[min(fds),max(fds)],final=final)
    report["residency"] = data


def run(args):
    root = Path(tempfile.mkdtemp(prefix="loopback-",dir=args.work_dir.resolve()))
    print(root,flush=True)
    kits = dict(C=args.frozen.resolve(strict=True),D=args.candidate.resolve(strict=True))
    kits["G"] = kits["D"]
    for key in ("AETHER_PATH","AETHER_BACKEND","AETHER_SYSROOT"):
        os.environ.pop(key,None)
    report = dict(platform=platform.platform(),schema="aether.loopback-comparison/1",
        source=checksum(Path(__file__)),pairs=args.pairs,orders=ORDERS,passed=False,
        labels=dict(C="frozen-plain",D="candidate-plain",G="candidate-verified"),
        measurement="Build round 0 and admission round 0 warm up. Last admission holds resident. Times include host transport.")
    with ExitStack() as stack:
        exes = build(kits,args.libcrypto,root,args.pairs,report)
        servers,ref = admit(args,root,kits,exes,stack,report)
        write(root/"startup.json",report)
        hold(root,args.seconds,servers,ref,report)
        report["passed"] = True
        write(root/"report.json",report)
        print("passed",report["residency"]["requests_per_arm"],"accepted per arm",flush=True)


if __name__=="__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("frozen","candidate","openssl","libcrypto","work-dir"):
        p.add_argument("--"+name,type=Path,required=True)
    p.add_argument("--pairs",type=int,default=6)
    p.add_argument("--seconds",type=int,default=60)
    a = p.parse_args()
    if a.pairs<1 or a.seconds<1:
        p.error("positive --pairs and --seconds required")
    a.libcrypto = a.libcrypto.resolve(strict=True)
    a.openssl = a.openssl.resolve(strict=True)
    a.work_dir.mkdir(parents=True,exist_ok=True)
    run(a)
