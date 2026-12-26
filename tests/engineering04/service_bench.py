"""Matched FP64 loopback request/response benchmark with a minimal POSIX C control."""
import argparse
import gzip
import json
import math
import os
from pathlib import Path
import platform
import random
import select
import shutil
import socket
import struct
import subprocess
import tempfile
import time

from measure import ROOT,checksum
from scale import MIB,modify,traced
from incremental import parse
from service import quantiles
from training import unpack

def build(a,d):
    cc=str(Path(shutil.which(os.environ.get("CC","clang"))).absolute())
    c=d/"c"
    shutil.copytree(Path(__file__).parent/"service_c",c)
    ath=d/"ath"
    shutil.copytree(ROOT/"examples/inference",ath/"src",ignore=shutil.ignore_patterns("target"))
    (ath/"Jxz.toml").write_text("[package]\nname='infer'\n[build]\nmain='src/server.aeth'\nlink_objects=['platform.o']\n")
    env=dict(os.environ,AETHC=str(a.compiler.resolve()),CC=cc,AETHER_PATH=str(ROOT/"stdlib"),AETHER_BACKEND="llvm")
    flags=[cc,"-std=c11","-pthread","-O2","-Wall","-Wextra","-Werror",
           *(ROOT/"stdlib/native_cc.flags").read_text().split()]
    link=[cc,"-O2","-pthread","model.o","server.o","-lm","-o","infer"]
    if platform.system()=="Darwin":link.append("-Wl,-reproducible")
    parts={}
    def stage(name,argv,folder,inc=False):
        stdout,info=traced(argv,folder,env,1024*MIB)
        parts[name]=info
        if inc:info["cache"]=parse(stdout)
    stage("c_model",[*flags,"-c","model.c"],c)
    stage("c_server",[*flags,"-c","server.c"],c)
    stage("c_link",link,c)
    stage("ath_platform",[*flags,"-c",ROOT/"runtime/tasks/platform.c","-o","platform.o"],ath)
    cmd=[a.jxz.resolve(),"build","--release","--frozen"]
    stage("ath_full",cmd,ath)
    shutil.copy2(ath/"target/infer",ath/"baseline")
    shutil.copy2(c/"infer",c/"baseline")
    # Keep the same one-child compiler concurrency for the incremental comparison.
    inc=[*cmd,"--incremental","--jobs=1","--explain"]
    stage("ath_inc_cold",inc,ath,True)
    stage("ath_inc_warm",inc,ath,True)
    assert parts["ath_inc_warm"]["cache"]["compiled"]==0
    stage("c_relink",link,c)
    # Both changes select a different round-trippable 17-digit notation.
    for file in (c/"server.c",ath/"src/protocol.aeth"):modify(file,"%.17g","%.16e")
    stage("c_dirty_server",[*flags,"-c","server.c"],c)
    stage("c_dirty_link",link,c)
    stage("ath_dirty",inc,ath,True)
    state=parts["ath_dirty"]["cache"]
    assert 0<state["compiled"]<state["total"]
    def cost(*steps):return round(sum(parts[x]["ms"] for x in steps),3)
    totals={"c":{"clean":cost("c_model","c_server","c_link"),"relink_only":cost("c_relink"),
                  "edit":cost("c_dirty_server","c_dirty_link")},
            "aether":{"clean":cost("ath_platform","ath_full"),"inc_cold":cost("ath_platform","ath_inc_cold"),
                      "inc_no_change":cost("ath_inc_warm"),"edit":cost("ath_dirty")}}
    return {"parts":parts,"wall_ms":totals,"cc":subprocess.check_output([cc,"--version"],text=True),
            "fp":"binary64, no fast math or contraction, O2, one compilation child",
            "reference_source":{name:checksum(Path(__file__).parent/"service_c"/name) for name in ("server.c","model.c","model.h")}}, {
            "aether":ath/"baseline","c":c/"baseline","aether_edit":ath/"target/infer","c_edit":c/"infer"}


def expected(weights,x):
    features=[];prob=[]
    for r in x:
        z=[math.tanh(r[0]*weights[i]+r[1]*weights[3+i]+weights[6+i]) for i in range(3)]
        score=weights[12]
        for i in range(3):score+=weights[9+i]*z[i]
        prob.append(1/(1+math.exp(-score)))
        features.extend(z)
    return prob,features


def roundtrip(address,data):
    start=time.perf_counter_ns()
    with socket.create_connection(address,timeout=3) as s:
        s.sendall(data)
        chunks=bytearray()
        while True:
            b=s.recv(4096)
            if not b:break
            chunks.extend(b)
            if len(chunks)>8192:raise ValueError("unbounded response")
    elapsed=time.perf_counter_ns()-start
    return elapsed,[json.loads(row) for row in chunks.splitlines()],len(chunks)


def trial(key,cmd,runs,batch,warm,fixtures,raw):
    import psutil
    start=time.perf_counter_ns()
    server=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    try:
        if not select.select([server.stdout],[],[],10)[0]:raise TimeoutError("starting service")
        ready=json.loads(server.stdout.readline())
        startup=(time.perf_counter_ns()-start)/1e6
        assert ready["host"]=="127.0.0.1" and ready["workers"]==1
        address=("127.0.0.1",ready["port"])
        process=psutil.Process(server.pid)
        peak=process.memory_info().rss
        times=[];error=0.;transferred=0
        for i in range(warm+runs):
            request,(prob,features)=fixtures[i%len(fixtures)]
            if i==warm:begin=time.perf_counter_ns()
            elapsed,rows,n=roundtrip(address,request)
            ack,reply=rows
            assert ack["status"]=="queued" and ack["version"]==1 and ack["id"]==reply["id"]
            assert reply["status"]=="ok" and reply["version"]==1 and reply["completed"]==batch and reply["width"]==3
            for field,values in (("p",prob),("z",features)):
                assert len(reply[field])==len(values)
                for x,y in zip(reply[field],values):
                    assert math.isfinite(x) and abs(x-y)<=3e-15,(key,i,field,x,y)
                    error=max(error,abs(x-y))
            if i%64==0:peak=max(peak,process.memory_info().rss)
            if i>=warm:
                times.append(elapsed/1e3)
                transferred+=n+len(request)
        duration=(time.perf_counter_ns()-begin)/1e9
        assert roundtrip(address,b'{"op":"stop"}\n')[1]==[{"status":"draining"}]
        stdout,err=server.communicate(timeout=5)
        assert server.returncode==0 and not err,(server.returncode,err)
        footer=json.loads(stdout)
        if key.startswith("c"):assert footer["completed"]==runs+warm
        else:
            assert footer["submitted"]==footer["released"]==footer["terminal"]==warm+runs and footer["bytes"]==0
        raw.write((json.dumps({"impl":key,"batch":batch,"us":times},separators=(",",":"))+"\n").encode())
        return dict(impl=key,batch=batch,requests=runs,warmup=warm,latency_us=quantiles(times),
                    startup_ms=startup,bytes=transferred,peak_sampled_rss=peak,seconds=duration,
                    requests_s=runs/duration,rows_s=runs*batch/duration,max_abs=error)
    finally:
        if server.poll() is None:
            server.kill();server.wait()


def run(a):
    if a.requests<100 or a.rounds<1:raise ValueError("minimum 100 requests, 1 round")
    out=a.work_dir.resolve();out.mkdir(exist_ok=True,parents=True)
    d=Path(tempfile.mkdtemp(prefix="service-bench-",dir=out))
    models=[a.models.resolve()/f"1-{name}-11.public" for name in ("mlp","hybrid")]
    meta=unpack(models[0])
    assert (meta["kind"],meta["width"],meta["dtype"],meta["inputs"])==(1,3,1,2)
    weights=meta["weights"]
    controls=d/"weights.f64";controls.write_bytes(struct.pack("=13d",*weights))
    data,exes=build(a,d)
    data.update(compiler=checksum(a.compiler),jxz=checksum(a.jxz),host=platform.platform(),workload="1 TCP client + 1 compute worker + 1 I/O thread, loopback, single request per connection",
                seed=7301,model=checksum(models[0]),model_bytes=models[0].stat().st_size,
                timing="latency from connect to EOF, pre-encoded. Throughput includes client parse, validation and RSS sampling. Startup includes model load.",
                scope="C accepts only the canonical fixture and stop, loads extracted doubles. Aether validates ANM1, loads both models, supports arbitrary valid requests and task lifecycle.",
                size={k:f.stat().st_size for k,f in exes.items()},binaries={k:checksum(f) for k,f in exes.items()},samples=[])
    rng=random.Random(data["seed"])
    cmds={key:([exe,controls] if key.startswith("c") else [exe,*models,"0","1","16","65536"]) for key,exe in exes.items()}
    with gzip.open(out/"service-bench.jsonl.gz","wb") as raw:
        for batch in (1,16):
            fixtures=[]
            for j in range(37):
                x=[[round(rng.uniform(-2,2),6),round(rng.uniform(-2,2),6)] for _ in range(batch)]
                request=json.dumps({"op":"infer","x":x},separators=(",",":")).encode()+b"\n"
                fixtures.append((request,expected(weights,x)))
            for key in ("aether_edit","c_edit"):
                data["samples"].append(trial(key,cmds[key],100,batch,10,fixtures,raw))
            for iteration in range(a.rounds):
                for key in (("c","aether") if iteration%2 else ("aether","c")):
                    data["samples"].append(trial(key,cmds[key],a.requests,batch,50,fixtures,raw))
    data["raw_sha256"]=checksum(out/"service-bench.jsonl.gz")
    (out/"service-bench.json").write_text(json.dumps(data,indent=2)+"\n")
    print(data["wall_ms"],flush=True)
    for key in ("aether","c"):
        for batch in (1,16):
            rows=[s for s in data["samples"] if s["impl"]==key and s["batch"]==batch]
            print(key,batch,[round(x["requests_s"]) for x in rows],rows[0]["latency_us"],max(r["max_abs"] for r in rows))

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ["compiler","jxz","models","work-dir"]:parser.add_argument("--"+key,type=Path,required=True)
    parser.add_argument("--requests",type=int,default=500)
    parser.add_argument("--rounds",type=int,default=5)
    run(parser.parse_args())
