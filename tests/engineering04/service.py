"""Loopback checks, worker/backpressure stress and reproducible residency run."""
import argparse
import concurrent.futures
import errno
import gzip
import select
import tempfile
import json
import math
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
from measure import ROOT,build,checksum,sample

ROW=[[0.0,0.5],[0.0,-0.5]]
BATCH=ROW*8


def quantiles(values):
    xs=sorted(values)
    return {f"p{p}":xs[math.ceil(len(xs)*p/100)-1] for p in (50,95,99)}


class Local:
    def __init__(self,exe,models,port=0,workers=2,limit=16,budget=65536,*,identity=None):
        self.p=subprocess.Popen([exe,*models,str(port),str(workers),str(limit),str(budget)],
                                stdin=subprocess.PIPE if identity is not None else None,
                                stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            if identity is not None:
                self.p.stdin.buffer.write(identity)
                self.p.stdin.close()
                self.p.stdin=None
            if os.name=="posix" and not select.select([self.p.stdout],[],[],10)[0]:
                raise TimeoutError("starting loopback service")
            self.info=json.loads(self.p.stdout.readline())
            assert self.info["host"]=="127.0.0.1"
            self.addr=(self.info["host"],self.info["port"])
        except BaseException:
            self.kill()
            raise

    def socket(self):
        return socket.create_connection(self.addr,timeout=6)

    def send(self,msg):
        sock=self.socket()
        try:
            sock.sendall(msg if isinstance(msg,bytes) else json.dumps(msg,separators=(",",":")).encode()+b"\n")
            return sock
        except BaseException:
            sock.close()
            raise

    def exchange(self,msg):
        with self.send(msg) as s, s.makefile("rb") as f:
            first=json.loads(f.readline())
            if first["status"]=="queued":
                result=json.loads(f.readline())
                assert result["id"]==first["id"]
                if result["status"]=="ok":
                    assert result["version"]==first["version"]
                    assert result["completed"]==len(msg["x"])
                    assert len(result["p"])==result["completed"]
                    assert len(result["z"])==result["width"]*result["completed"]
                    assert all(math.isfinite(v) and 0<=v<=1 for v in result["p"])
                first=result
            assert f.read(1)==b""
            return first

    def submit(self,**kwargs):
        sock=self.send({"op":"infer","x":ROW,**kwargs})
        stream=sock.makefile("rb")
        ack=json.loads(stream.readline())
        assert ack["status"]=="queued",ack
        return sock,stream,ack

    def cancel(self,a):
        return self.exchange({"op":"cancel",**{k:a[k] for k in ("epoch","id","slot")}})["status"]

    def finish(self,job,want):
        sock,stream,a=job
        with sock,stream:
            r=json.loads(stream.readline())
            assert r["id"]==a["id"] and r["status"]==want,r
            return r

    def status(self):
        return self.exchange({"op":"status"})

    def stop(self,send=True):
        if send:
            assert self.exchange({"op":"stop"})["status"]=="draining"
        text,err=self.p.communicate(timeout=6)
        assert self.p.returncode==0 and not err,(self.p.returncode,err[:1500])
        result=json.loads(text)
        assert result["submitted"]==result["released"]==result["terminal"] and result["bytes"]==0
        return result

    def kill(self):
        if self.p.poll() is None:
            self.p.kill()
        self.p.wait()


def single_snapshot(exe, models):
    """Remove each name before releasing the first open file to the reader."""
    def publish(pipe, data):
        deadline=time.monotonic()+6
        while True:
            try:
                fd=os.open(pipe,os.O_WRONLY|os.O_NONBLOCK)
                break
            except OSError as err:
                if err.errno!=errno.ENXIO or time.monotonic()>=deadline:raise
                time.sleep(.01)
        with os.fdopen(fd,"wb") as stream:
            pipe.unlink()
            os.set_blocking(fd,True)
            stream.write(data)

    with tempfile.TemporaryDirectory(dir=exe.parent) as d:
        pipes=[Path(d)/f"once{i}" for i in range(2)]
        for pipe in pipes:os.mkfifo(pipe)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            writers=[pool.submit(publish,p,file.read_bytes()) for p,file in zip(pipes,models)]
            srv=Local(exe,pipes,workers=4)
            try:
                for f in writers:f.result(timeout=7)
                for op in ("infer","simulate"):
                    assert srv.exchange({"op":op,"x":ROW})["status"]=="ok"
                assert all(not p.exists() for p in pipes)
                return srv.stop()
            finally:
                srv.kill()


def verify(exe,models):
    a=Local(exe,models,limit=8,budget=8192)
    record={"server":a.info}
    try:
        if os.name=="posix":record["single_snapshot"]=single_snapshot(exe,models)
        # An incomplete producer must not prevent progress on any other peer.
        with a.send(b'{"op":') as slow:
            reference=[a.exchange({"op":op,"x":ROW}) for op in ("infer","simulate")]
            assert all(r["status"]=="ok" for r in reference) and reference[0]["p"]!=reference[1]["p"]
            one=a.submit(delay_ms=100)
            assert a.exchange({"op":"switch","version":2})["status"]=="switched"
            assert a.finish(one,"ok")["p"]==reference[0]["p"]
            assert a.exchange({"op":"infer","x":ROW})["p"]==reference[1]["p"]
            waiting=a.submit(delay_ms=1000)
            old=waiting[2]
            assert a.cancel(old)=="cancelling"
            a.finish(waiting,"cancelled")
            reuse=a.submit(delay_ms=80)
            assert reuse[2]["slot"]==old["slot"]
            assert a.cancel(old)=="stale"
            a.finish(reuse,"ok")
            a.finish(a.submit(timeout_ms=10,delay_ms=600),"timeout")
            held=[a.submit(delay_ms=700) for _ in range(2)]
            assert a.exchange({"op":"infer","x":ROW})["status"]=="busy"
            for job in held:
                assert a.cancel(job[2])=="cancelling"
                a.finish(job,"cancelled")
            assert a.exchange({"op":"switch","version":1})["status"]=="switched"
            held=[a.submit(delay_ms=1000) for _ in range(8)]
            assert a.exchange({"op":"infer","x":ROW})["status"]=="busy"
            for job in held:
                assert a.cancel(job[2])=="cancelling"
                a.finish(job,"cancelled")
            assert slow.recv(10)==b""
        invalid=[b'{"op":"stop","op":"status"}\n',b'{"op":"stop\\u0000"}\n',
                 b'{"op":"\xff"}\n',b'{"op":"infer","x":[[1e3000,1]]}\n',
                 b'['*75+b']'*75+b'\n',{},[],{"op":"infer","x":[]},
                 {"op":"infer","x":[[1]]},{"op":"infer","x":[["bad",2]]},
                 {"op":"infer","x":BATCH+ROW},{"op":"switch","version":0},
                 {"op":"stop","file":"unused"},{"op":"infer","x":ROW,"timeout_ms":0},
                 {"op":"infer","x":ROW,"delay_ms":5001},{"op":"status","unexpected":True}]
        for _ in range(5):
            for item in invalid:
                assert a.exchange(item)["status"]=="invalid",item
        assert a.exchange(b" "*2048)["status"]=="too_large"
        for _ in range(24):
            s,f,_=a.submit(delay_ms=400)
            f.close()
            s.close()
            for _ in range(50):
                if not a.status()["active"]:
                    break
                time.sleep(0.002)
        assert a.status()["abandoned"]==24,a.status()
        def wave(i):
            start=time.perf_counter_ns()
            r=a.exchange({"op":"infer","x":BATCH})
            if r["status"]=="ok":
                assert r["p"]==reference[0]["p"]*8 and r["z"]==reference[0]["z"]*8
            else:
                assert r["status"]=="busy",r
            return (r["status"],(time.perf_counter_ns()-start)/1000)
        with concurrent.futures.ThreadPoolExecutor(max_workers=32) as threads:
            start=time.monotonic()
            stress=list(threads.map(wave,range(512)))
            elapsed=time.monotonic()-start
        valid=[us for status,us in stress if status=="ok"]
        assert len(valid)>0
        record.update(successes=len(valid),rejected=512-len(valid),raw=stress,
                      stress_us=quantiles(valid),requests_per_s=len(valid)/elapsed,
                      reference=reference,stats=a.status())
        q=record["stats"]
        assert q["active"]==q["running"]==q["bytes"]==0 and q["peak"]==8192
        assert q["submitted"]==q["reaped"]==q["ok"]+q["timeouts"]+q["errors"]+q["cancelled"]
        assert q["errors"]==0 and all(c>0 for c in q["workers"][:2])
        pending=a.submit(delay_ms=80)
        a.exchange({"op":"stop"})
        a.finish(pending,"ok")
        record["closed"]=a.stop(False)
    finally:
        a.kill()
    b=Local(exe,models,port=a.addr[1],workers=1,limit=1,budget=1024)
    try:
        job=b.submit(delay_ms=40)
        assert b.info["epoch"]!=a.info["epoch"]
        assert b.cancel(dict(job[2],epoch=a.info["epoch"]))=="stale"
        assert b.exchange({"op":"simulate","x":ROW})["status"]=="busy"
        b.finish(job,"ok")
        if os.name!="nt":
            b.p.send_signal(signal.SIGTERM)
        record["restarted"]=b.stop(os.name=="nt")
    finally:
        b.kill()
    for first,second in [(models[1],models[0]),(exe,models[1])]:
        proc=subprocess.run([exe,first,second],capture_output=True,timeout=3)
        assert proc.returncode==44
    return record


def verify_client(exe,models,client):
    checks=[]
    def call(name,port,msg,status=0,timeout=6000):
        line=msg if isinstance(msg,str) else json.dumps(msg)
        p=subprocess.run([client,str(port),line,str(timeout)],text=True,capture_output=True,timeout=8)
        assert p.returncode==status and not p.stderr,(name,p.returncode,p.stdout,p.stderr)
        checks.append(name)
        return [json.loads(s) for s in p.stdout.splitlines()]

    server=Local(exe,models)
    port=server.info["port"]
    try:
        assert call("stats",port,{"op":"status"})[0]["epoch"]==server.info["epoch"]
        for op in ("infer","simulate"):
            msg={"op":op,"x":BATCH}
            queued,done=call(op,port,msg)
            expected=server.exchange(msg)
            assert queued["id"]==done["id"] and expected["p"]==done["p"] and expected["z"]==done["z"]
        assert call("switch",port,{"op":"switch","version":2})[0]["status"]=="switched"
        assert call("version",port,{"op":"infer","x":ROW})[1]["version"]==2
        job=server.submit(delay_ms=1200)
        ticket={k:job[2][k] for k in ("id","slot","epoch")}
        assert call("cancel",port,{"op":"cancel",**ticket})[0]["status"]=="cancelling"
        server.finish(job,"cancelled")
        assert call("stale",port,{"op":"cancel",**ticket},2)[0]["status"]=="stale"
        assert call("invalid",port,{"op":"infer","x":[]},2)[0]["status"]=="invalid"
        delayed={"op":"infer","x":ROW,"delay_ms":1000}
        assert call("server timeout",port,dict(delayed,timeout_ms=5),2)[1]["status"]=="timeout"
        call("client timeout",port,delayed,75,50)
        assert call("stop",port,{"op":"stop"})[0]["status"]=="draining"
        server.stop(False)
    finally:
        server.kill()
    # Darwin leaves a SYN unanswered on a bound socket before listen().
    # Test the client deadline there and genuine ECONNREFUSED after close.
    with socket.socket() as closed:
        closed.bind(("127.0.0.1",0))
        port=closed.getsockname()[1]
        if sys.platform=="darwin":
            assert not call("connect timeout",port,"{}",75,80)
        for name,msg in [("two requests","{}\n{}"),("missing brace","{"),("array","[]"),
                         ("duplicate key",'{"op":"stop","op":"stop"}'),("oversize"," "*2048)]:
            assert not call(name,port,msg,64)
        assert not call("bad port",65536,"{}",64)
    assert not call("connection refused",port,"{}",69)
    ack=b'{"status":"queued","id":7,"slot":0,"epoch":32,"version":1}\n'
    done=b'{"status":"ok","id":7,"version":1,"width":1,"completed":1,"p":[0.25],"z":[0.5]}\n'
    for name,reply,status in [
        ("fragmented",ack+done,0),("missing result",ack,65),
        ("missing newline",ack+done[:-1],65),("extra frame",ack+done+done,65),
        ("mismatched id",ack+done.replace(b'"id":7',b'"id":8'),65),
        ("mismatched model",ack+done.replace(b'"version":1',b'"version":2'),65),
        ("invalid probability",ack+done.replace(b"0.25",b"1.5"),65),
        ("missing feature",ack+done.replace(b"[0.5]",b"[]"),65),
        ("duplicate ack",ack+ack,65),("bad JSON",b"bad\n",65),
        ("too long",b"x"*4096+b"\n",65),("empty",b"",65)]:
        with socket.socket() as peer:
            peer.bind(("127.0.0.1",0))
            peer.listen()
            peer.settimeout(4)
            with subprocess.Popen([client,str(peer.getsockname()[1]),'{"op":"infer","x":[[0,1]]}'],
                                  stdout=subprocess.PIPE,stderr=subprocess.PIPE) as proc:
                sock,_=peer.accept()
                with sock,sock.makefile("rb") as f:
                    assert f.readline()==b'{"op":"infer","x":[[0,1]]}\n'
                    if name=="fragmented":
                        for j in range(0,len(reply),7):
                            sock.sendall(reply[j:j+7])
                            time.sleep(.001)
                    else:
                        sock.sendall(reply)
                output,error=proc.communicate(timeout=5)
                assert proc.returncode==status and not error,(name,output,error,proc.returncode)
                if status==0:
                    assert output==ack+done
                checks.append(name)
    return checks


def soak(exe,models,out,seconds):
    hashes=list(map(checksum,[exe,*models]))
    return soak_running(Local(exe,models),out,seconds,hashes)


def soak_running(process,out,seconds,hashes):
    try:
        import psutil
        log=out/"resident.jsonl"
        elapsed=0
        child=psutil.Process(process.p.pid)
        timings=[]
        rows=[]
        accepted=0
        reference={op:process.exchange({"op":op,"x":BATCH})["p"] for op in ("infer","simulate")}
        accepted=2
        start=time.monotonic()
        last=-60
        i=0
        with log.open("w") as live:
            while elapsed<seconds:
                op="simulate" if i%2 else "infer"
                begin=time.perf_counter_ns()
                r=process.exchange({"op":op,"x":BATCH})
                timings.append((time.perf_counter_ns()-begin)/1000)
                assert r["status"]=="ok" and r["p"]==reference[op]
                accepted+=1
                if i%120==0:
                    pending=process.submit(delay_ms=500)
                    assert process.cancel(pending[2])=="cancelling"
                    process.finish(pending,"cancelled")
                    process.finish(process.submit(timeout_ms=4,delay_ms=50),"timeout")
                    assert process.exchange({"op":"infer","x":[[0]]})["status"]=="invalid"
                    accepted+=2
                elapsed=time.monotonic()-start
                if elapsed>=seconds or elapsed-last>=60:
                    stats=process.status()
                    assert accepted==stats["submitted"]==stats["reaped"]
                    assert stats["errors"]==stats["active"]==stats["bytes"]==0
                    row=dict(seconds=elapsed,requests=accepted,stats=stats,rss=child.memory_info().rss,
                             handles=child.num_fds() if os.name!="nt" else child.num_handles(),
                             device_bytes=None,latency_us=quantiles(timings[-1200:]))
                    live.write(json.dumps(row)+"\n");live.flush()
                    rows.append(row);last=elapsed
                    print(round(elapsed,2),accepted,row["rss"],row["handles"],flush=True)
                i+=1
                if elapsed<seconds:
                    time.sleep(min(0.05,seconds-elapsed))
        final=process.stop()
    finally:
        process.kill()
    assert final["submitted"]==accepted and elapsed>=seconds
    rss=[r["rss"] for r in rows]
    fds=[r["handles"] for r in rows]
    history=dict(seconds=elapsed,accepted=accepted,omitted=accepted-final["terminal"],
                 hashes=hashes,samples=len(timings),latency_us=quantiles(timings),
                 min_rss=min(rss),max_rss=max(rss),start_rss=rss[0],end_rss=rss[-1],
                 handles=[min(fds),max(fds)],target="CPU FP64, no device allocation",
                 final=final,native=process.info,intervals=rows)
    (out/"latency.json.gz").write_bytes(gzip.compress(json.dumps(timings).encode(),mtime=0))
    (out/"soak.json").write_text(json.dumps(history,indent=2)+"\n")
    assert rss[-1]-rss[0]<8*1024**2 and fds[-1]<=fds[0]+1,history["handles"]


def main(args):
    out=args.work_dir.resolve()
    out.mkdir(parents=True,exist_ok=True)
    compiler=args.compiler.resolve()
    exe=out/"inference"
    meta={}
    if args.models is None:
        trainer=out/"trainer"
        meta["trainer"]=build(compiler,ROOT/"examples/learning/train.aeth",trainer,args.backend)
        models=[]
        for kind in ("1","3"):
            model=out/("model"+kind)
            sample([trainer,"fit","1",kind,"11","32",out/"checkpoint"])
            sample([trainer,"export",out/"checkpoint","1",model])
            models.append(model)
    else:
        models=[args.models.resolve()/f"1-{kind}-11.public" for kind in ("mlp","hybrid")]
    if args.existing:
        assert exe.exists()
    else:
        test=out/"deterministic"
        meta["queue"]=build(compiler,ROOT/"tests/regressions/tasks04/queue.aeth",test,args.backend)
        sample([test])
        _,meta["build"]=sample(["sh",ROOT/"scripts/build_inference.sh",exe],
                               env=dict(os.environ,AETHC=str(compiler),AETHER_BACKEND=args.backend))
        meta.update(sha256=checksum(exe),bytes=exe.stat().st_size,backend=args.backend)
        meta["verification"]=verify(exe,models)
        client=out/"query"
        _,meta["client_build"]=sample(["sh",ROOT/"scripts/build_inference.sh","--client",client],
                                      env=dict(os.environ,AETHC=str(compiler),AETHER_BACKEND=args.backend))
        meta["client_sha256"]=checksum(client)
        meta["client_checks"]=verify_client(exe,models,client)
        (out/"service.json").write_text(json.dumps(meta,indent=2)+"\n")
        print(exe.name,args.backend,"overload, cancellation, timeout, restart passed",flush=True)
    if args.soak_seconds:
        soak(exe,models,out,args.soak_seconds)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler",type=Path,required=True)
    p.add_argument("--work-dir",type=Path,required=True)
    p.add_argument("--backend",choices=["c","llvm"],default="llvm")
    p.add_argument("--models",type=Path)
    p.add_argument("--existing",action="store_true")
    p.add_argument("--soak-seconds",type=int,default=0)
    main(p.parse_args())
