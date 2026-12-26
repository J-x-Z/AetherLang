"""Exercise the optional local encrypted release consumer end to end.
No private fixtures, external services, non-loopback network or SDK keys.
"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import base64
import json
import math
import os
from pathlib import Path
import re
import select
import sqlite3
import subprocess
import tempfile
import time
from measure import ROOT, build, checksum, sample, sdk_environment
from provider import Rig, options, prepare, vectors
from training import reference_forward
from service import Local, soak_running


def predict(path):
    return reference_forward(path,.375,-.25)[0]


def inputs(a,w,r):
    paths={}
    if a.models:
        paths.update(mlp=a.models/"1-mlp-11.public",hybrid=a.models/"1-hybrid-11.public",
                     checkpoint=a.models/"1-hybrid-11.anm")
    else:
        trainer=w/"train"
        build(a.compiler,ROOT/"examples/learning/train.aeth",trainer,a.backend)
        for kind,name in [(1,"mlp"),(3,"hybrid")]:
            state=w/(name+".anm")
            paths[name]=w/(name+".public")
            r.call(trainer,"fit",1,kind,11,32,state)
            r.call(trainer,"export",state,1,paths[name])
            if kind==3: paths["checkpoint"]=state
    paths["file"]=w/"document"
    paths["file"].write_bytes(b"public disposable fixture \0\n"*4096)
    paths["circuit"]=w/"task.aqi"
    r.call(a.jxz.resolve(),"qisa","build",ROOT/"examples/vqpu/two_spin.aeth",paths["circuit"],math.pi/3,.7)
    return {k:v.resolve() for k,v in paths.items()}


def exercise(r,a,exe,peer,server):
    w=r.w
    data=inputs(a,w,r)
    signer=r.generate("ED25519","issuer.pub")
    signer2=r.generate("ML-DSA-65","issuer2.pub")
    private=r.recipient("local")
    private2=r.recipient("next")
    db=w/"publications.sqlite"
    calls=[]
    report=dict(peer=r.call(peer,"version").decode().strip(),loads=[],rejections=calls,store="SQLite",
                runtime=r.op("version").decode().strip())
    assert report["runtime"] in r.tool("version").decode()
    def locker(*cmd,key=b"",code=0):
        result=r.call(exe,*cmd,data=key,code=code)
        if code: assert not result
        return result
    def reject(reason,rc,*cmd,key=private):
        locker(*cmd,key=key,code=rc)
        calls.append([reason,rc])
    def signed(i,kind,gen,path,new=False,other=False):
        recip="next" if new else "local"
        ident="issuer2.pub" if new else "issuer.pub"
        cms=w/"content.cms"
        if other:
            cms.write_bytes(r.call(peer,"cms","-encrypt","-binary","-outform","DER","-aes-256-gcm",
                                  "-aes256-wrap","-in",path,"-recip",recip+".der"))
        else:
            r.op("seal",recip+".der",path,cms)
            actual=r.call(peer,"cms","-decrypt","-inform","DER","-binary","-in",cms,"-inkey",
                          "/dev/stdin","-keyform","DER",data=private2 if new else private)
            assert actual==path.read_bytes()
        assert path.read_bytes() not in cms.read_bytes()
        locker("inventory",i,kind,gen,recip+".pub",cms,"inventory.json")
        r.op("sign","inventory.json","sig",data=signer2 if new else signer)
        return ("install",i,kind,gen,ident,db,"inventory.json","sig",cms)
    def read(i,kind,gen=1,new=False):
        return ("read",i,kind,gen,"issuer2.pub" if new else "issuer.pub",db)
    for ident,(name,kind) in enumerate([("file",1),("hybrid",2),("checkpoint",3),("circuit",4),("mlp",2)],11):
        path=data[name]
        cmd=signed(ident,kind,1,path,other=ident%2==0)
        actual=json.loads(locker(*cmd,key=private))
        expected=0 if kind in (1,4) else predict(path)
        assert abs(actual["probability"]-expected)<2e-12
        assert actual["bytes"]==path.stat().st_size
        assert actual["epoch"]==(32 if kind==3 else 0)
        if kind==4: assert actual["entries"]>1
        reject("repeat "+name,67,*cmd)
        timing=[]
        for _ in range(6):
            out,meta=sample([exe,*read(ident,kind)],cwd=w,stdin=private)
            timing.append(meta)
            assert json.loads(out)==actual
        report["loads"].append(dict(asset=name,plaintext_sha256=checksum(path),
                                  cipher_bytes=cmd[-1].stat().st_size,decoded=actual,
                                  abs_error=abs(actual["probability"]-expected),first=timing[0],
                                  process_and_load=timing[1:]))
    # Reuse only the public fixture from the UI, never export local models
    # or provider identities to the Web host. Match hybrid_web case zero.
    text=(ROOT/"examples/web/hybrid/models.mjs").read_text()
    public=w/"public.anm"
    public.write_bytes(base64.b64decode(re.search(r'export const hybrid="([^"]+)"',text)[1],validate=True))
    public_db=w/"public.sqlite"
    install=list(signed(12,2,1,public))
    install[5]=public_db
    locker(*install,key=private)
    expected=reference_forward(public,.37,-.25)[0]
    report["async"]=[]
    for opt in (0,2):
        task=w/f"async-{opt}"
        build_info=build(a.compiler,ROOT/"examples/security/async_infer.aeth",task,a.backend,opt,
                         extra=("--link-object",a.libcrypto.resolve(),"-l","sqlite3"))
        cases=[]
        def request(label,code,*,path=db,id=12,floor=1,polls=3,ns=5000000000,row=(370,-250),key=private):
            out=r.call(task,path,"issuer.pub",id,floor,ns,polls,*row,data=key,code=code)
            cases.append([label,code])
            if code:
                assert not out,label
                return
            result=json.loads(out)
            assert result["generation"]==1 and result["polls"]==3 and result["released"]==1
            return result["probability"]
        p=request("public model",0,path=public_db)
        assert abs(p-expected)<2e-12
        assert abs(request("local model",0,row=(375,-250))-predict(data["hybrid"]))<2e-12
        request("immediate deadline",75,ns=0)
        for i in range(3):
            request("cancel after %d polls"%i,75,polls=i)
        request("early return from nn_predict",42,row=(370,))
        request("wrong schema after decode",40,id=15)
        request("checkpoint as deployment",67,id=13)
        request("below floor",67,floor=2)
        request("wrong recipient",65,key=private2)
        request("outside domain",64,row=(4001,0))
        report["async"].append(dict(build=build_info,cases=cases,public_sha256=checksum(public),
                                    xy=[.37,-.25],probability=p,reference=expected))
    checks=[]
    boots=[]
    def startup(new=False,ids=("15","1","12","1")):
        return [db,w/("issuer2.pub" if new else "issuer.pub"),*ids]
    def denied(label,code,*,key=private,cmd=None,env=None):
        args=startup() if cmd is None else cmd
        # No listener, ticket, decoded result or success message on failure.
        assert r.call(server,*args,data=key,code=code,env=env)==b""
        checks.append(dict(reason=label,exit=code))
    def run_service(new,key):
        generation="2" if new else "1"
        start=time.perf_counter()
        ready=Local(server,startup(new,("15",generation,"12",generation)),workers=4,identity=key)
        try:
            elapsed=(time.perf_counter()-start)*1000
            assert ready.info["generations"]==[int(generation)]*2
            def infer(version):
                sample={"op":"infer" if version==1 else "simulate","x":[[.375,-.25]]*8}
                reply=ready.exchange(sample)
                assert reply["status"]=="ok" and reply["version"]==version
                return max(abs(p-expect[version]) for p in reply["p"])
            expect={1:predict(data["mlp"]),2:predict(data["hybrid"])}
            with ThreadPoolExecutor(max_workers=6) as pool:
                errors=list(pool.map(infer,[1,2]*12))
            assert max(errors)<2e-12
            assert ready.exchange({"op":"switch","version":2})["status"]=="switched"
            reply=ready.exchange({"op":"infer","x":[[.375,-.25]]})
            assert reply["version"]==2 and abs(reply["p"][0]-expect[2])<2e-12
            pending=ready.submit(delay_ms=500)
            assert ready.cancel(pending[2])=="cancelling"
            ready.finish(pending,"cancelled")
            boots.append(dict(generations=ready.info["generations"],start_ms=elapsed,workers=4,
                              max_abs=max(errors),closed=ready.stop()))
        finally:
            ready.kill()
    report["protected_loopback"]={"boots":boots,"denied":checks}
    run_service(False,private)
    denied("no identity",61,key=b"")
    denied("wrong recipient",65,key=private2)
    denied("wrong issuer",64,cmd=startup(True))
    denied("second below floor",67,cmd=startup(ids=("15","1","12","2")))
    denied("second is a checkpoint",67,cmd=startup(ids=("15","1","13","1")))
    denied("second absent",66,cmd=startup(ids=("15","1","100","1")))
    denied("same identity twice",65,cmd=startup(ids=("15","1","15","1")))
    denied("swapped model schema",44,cmd=startup(ids=("12","1","15","1")))
    denied("raw file",66,cmd=[data["mlp"],*startup()[1:]])
    with sqlite3.connect(db) as con:
        sig_before=con.execute("SELECT sig FROM installed WHERE id=12").fetchone()[0]
        con.execute("UPDATE installed SET sig=? WHERE id=12",(sig_before[:-1],))
    con.close()
    denied("second signature",64)
    with sqlite3.connect(db) as con:
        con.execute("UPDATE installed SET sig=? WHERE id=12",(sig_before,))
    con.close()
    # The first consumer pauses while a separate writer commits a valid
    # new generation. Both callbacks must see generation 1. A fresh reader
    # must then get generation 2. This also detects two independent reads.
    other=w/"pair.sqlite"
    with sqlite3.connect(db) as src,sqlite3.connect(other) as dst:
        src.backup(dst)
        assert dst.execute("pragma journal_mode=wal").fetchone()[0]=="wal"
    src.close()
    # Keep a WAL-aware writer handle open, also supporting SQLite hosts
    # that require pre-existing -wal and -shm files for read-only clients.
    assert dst.execute("select generation from installed where id=15").fetchone()==(1,)
    assert json.loads(locker("read",15,2,1,"issuer.pub",other,key=private))["generation"]==1
    reader=w/"pair"
    build(a.compiler,ROOT/"tests/regressions/security04/pair_snapshot.aeth",reader,a.backend,
          extra=("-I",ROOT/"examples/security","--link-object",a.libcrypto.resolve(),"-l","sqlite3"))
    command=list(signed(12,2,2,data["hybrid"]))
    command[5]=other
    pipe=w/"resume"
    os.mkfifo(pipe)
    child=subprocess.Popen([reader],cwd=w,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL)
    try:
        child.stdin.write(private)
        child.stdin.close()
        assert select.select([child.stdout],[],[],10)[0], "pair reader did not reach barrier"
        line=child.stdout.readline()
        assert line==b"ready\n",(child.poll(),len(line))
        assert json.loads(locker(*command,key=private))["generation"]==2
        deadline=time.monotonic()+5
        while True:
            try:
                fd=os.open(pipe,os.O_WRONLY|os.O_NONBLOCK)
                break
            except OSError:
                if time.monotonic()>=deadline or child.poll() is not None:raise
                time.sleep(.01)
        with os.fdopen(fd,"wb") as stream:stream.write(bytes([1]))
        assert child.wait(timeout=5)==0
        newer=json.loads(locker("read",12,2,1,"issuer.pub",other,key=private))
    finally:
        if child.poll() is None:child.kill()
        child.wait()
        dst.close()
    assert newer["generation"]==2
    # After the last Python connection closes, an Aether writer alone must
    # leave a WAL-mode store readable by the read-only process on macOS.
    second=list(signed(15,2,2,data["mlp"]))
    second[5]=other
    assert json.loads(locker(*second,key=private))["generation"]==2
    assert json.loads(locker("read",15,2,2,"issuer.pub",other,key=private))["generation"]==2
    restarted=Local(server,[other,w/"issuer.pub","15","2","12","2"],identity=private)
    try:
        assert restarted.info["generations"]==[2,2]
        assert restarted.exchange({"op":"simulate","x":[[0.0,0.5]]})["status"]=="ok"
        restarted.stop()
    finally:
        restarted.kill()
    report["snapshot"]={"pair":[1,1],"subsequent_read":newer["generation"],"wal_restart":[2,2]}
    old=locker(*read(12,2),key=private)
    reject("wrong recipient",65,*read(12,2),key=private2)
    reject("wrong publisher",64,*read(12,2,new=True))
    reject("minimum version",67,*read(12,2,2))
    reject("kind mismatch",67,*read(12,4))
    reject("missing key",61,*read(12,2),key=b"")
    reject("in-memory db",66,"read",12,2,1,"issuer.pub",":memory:")
    reject("model as checkpoint",44,*signed(13,3,2,data["hybrid"]))
    reject("checkpoint as deployment",44,*signed(12,2,2,data["checkpoint"]))
    reject("unrecognized model",44,*signed(12,2,2,data["file"]))
    reject("unrecognized circuit",68,*signed(14,4,2,data["file"]))
    cmd=signed(12,2,2,data["hybrid"])
    sig=w/"sig"
    cms=w/"content.cms"
    manifest=w/"inventory.json"
    good=sig.read_bytes()
    sig.write_bytes(bytes([good[0]^1])+good[1:])
    reject("signature",64,*cmd)
    sig.write_bytes(good)
    doc=manifest.read_bytes()
    original=cms.read_bytes()
    cms.write_bytes(original[:-1])
    reject("truncated",65,*cmd)
    cms.write_bytes(original[:-1]+bytes([original[-1]^1]))
    reject("envelope digest",65,*cmd)
    def resign(raw):
        manifest.write_bytes(raw)
        r.op("sign","inventory.json","sig",data=signer)
    # A publisher signature is not evidence of a successful GCM check.
    resign(json.dumps(dict(json.loads(doc),sha256=checksum(cms))).encode())
    reject("authenticated inventory, damaged tag",23,*cmd)
    cms.write_bytes(original)
    for key,value in [("format",2),("length",1),("kind",4),("id",11),("generation",1),
                      ("sha256",""),("recipient","a"*64),("extra",0)]:
        resign(json.dumps(dict(json.loads(doc),**{key:value})).encode())
        reject("signed invalid "+key,65,*cmd)
    assert locker(*read(12,2),key=private)==old
    # Simulate a real crash after modifying a row in the actual Aether
    # transaction, before COMMIT. The delay is test-only, inside SQLite.
    cmd=signed(12,2,2,data["hybrid"],new=True)
    with sqlite3.connect(db) as con:
        con.execute("PRAGMA journal_mode=DELETE")
        con.execute("""CREATE TRIGGER stall AFTER UPDATE ON installed BEGIN
          SELECT sum(i) FROM (WITH RECURSIVE wait(i) AS
            (VALUES(1) UNION ALL SELECT i+1 FROM wait WHERE i<40000000)
            SELECT i FROM wait);
          END""")
    con.close()
    journal=Path(str(db)+"-journal")
    assert not journal.exists()
    p=subprocess.Popen(list(map(str,[exe,*cmd])),cwd=w,stdin=subprocess.PIPE,
                       stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    try:
        p.stdin.write(private2)
        p.stdin.close()
        until=time.monotonic()+4
        while p.poll() is None and time.monotonic()<until:
            if journal.exists() and journal.stat().st_size>512: break
            time.sleep(.002)
        assert p.poll() is None and journal.stat().st_size>512
    finally:
        if p.poll() is None: p.kill()
        p.wait(timeout=3)
    assert not p.stdout.read()
    assert locker(*read(12,2),key=private)==old
    with sqlite3.connect(db) as con:
        assert con.execute("PRAGMA integrity_check").fetchone()==("ok",)
        con.execute("DROP TRIGGER stall")
    con.close()
    report["crash_before_commit"]="previous signed model loaded, database integrity ok"
    def race(i):
        p=subprocess.run(list(map(str,[exe,*cmd])),input=private2,capture_output=True,cwd=w,timeout=8)
        assert p.returncode in (0,67)
        assert bool(p.stdout)==(p.returncode==0)
        return p.returncode
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(race,range(4)))
    assert sorted(results)==[0,67,67,67]
    report["concurrent_publish"]=results
    assert json.loads(locker(*read(12,2,new=True),key=private2))==dict(json.loads(old),generation=2)
    denied("incomplete publisher rotation",64)
    reject("old issuer after rotation",64,*read(12,2),key=private2)
    reject("old recipient after rotation",65,*read(12,2,new=True))
    reject("signed rollback",67,*signed(12,2,1,data["hybrid"]))
    for i,name,k in [(11,"file",1),(13,"checkpoint",3),(14,"circuit",4),(15,"mlp",2)]:
        result=locker(*signed(i,k,2,data[name],new=True),key=private2)
        assert locker(*read(i,k,2,True),key=private2)==result
    run_service(True,private2)
    denied("old issuer on restart",64,key=private2)
    denied("old recipient on restart",65,key=private,cmd=startup(True))
    for path in w.glob("publications.sqlite*"):
        for f in data.values(): assert f.read_bytes() not in path.read_bytes()
    with sqlite3.connect(db) as con:
        assert con.execute("select count(*) from installed where generation=2").fetchone()==(5,)
        con.execute("update installed set generation=3 where id=12")
    con.close()
    reject("tampered stored generation",65,*read(12,2,new=True),key=private2)
    denied("tampered stored generation",65,key=private2,cmd=startup(True))
    cfg=w/"null.cnf"
    cfg.write_text("openssl_conf=init\n[init]\nproviders=p\n[p]\nnull=n\n[n]\nactivate=1\n")
    env=dict(os.environ,OPENSSL_CONF=str(cfg))
    assert not any(json.loads(r.op("probe",env=env)).values())
    denied("provider unavailable",61,key=private2,cmd=startup(True),env=env)
    r.op("seal","local.der",data["file"],"forbidden",env=env,code=61)
    r.op("sign","inventory.json","forbidden",env=env,code=61,data=signer)
    assert not (w/"forbidden").exists()
    report["disabled"]="null provider, discovery false and no output"
    live=None
    if a.soak_seconds:
        # This store has a complete matching generation, with no open writers.
        report["soak_inputs"]=[checksum(server),checksum(data["mlp"]),checksum(data["hybrid"])]
        live=Local(server,[other,w/"issuer.pub","15","2","12","2"],identity=private)
    return report,live


if __name__=="__main__":
    parser=options()
    parser.add_argument("--jxz",type=Path,required=True)
    parser.add_argument("--peer",type=Path)
    parser.add_argument("--models",type=Path)
    parser.add_argument("--soak-seconds",type=int,default=0)
    args=parser.parse_args()
    if args.soak_seconds<0:
        parser.error("invalid soak duration")
    work,program,meta=prepare(args)
    exe=work/"locker"
    loader=build(args.compiler,ROOT/"examples/security/locker.aeth",exe,args.backend,
                 extra=("--link-object",args.libcrypto.resolve(),"-l","sqlite3"))
    server=work/"secure-infer"
    _,srvmeta=sample(["sh",ROOT/"scripts/build_inference.sh","--protected",args.libcrypto.resolve(),server],
                     env=dict(sdk_environment(),AETHC=str(args.compiler.resolve()),AETHER_BACKEND=args.backend))
    with tempfile.TemporaryDirectory(dir=work) as d:
        rig=Rig(Path(d),args.openssl.resolve(),program)
        vectors(rig)
        report,live=exercise(rig,args,exe,(args.peer or args.openssl).resolve(),server)
        report["protected_loopback"]["build"]=dict(**srvmeta,sha256=checksum(server),bytes=server.stat().st_size)
        report.update(build=loader,provider_build=meta,openssl=rig.tool("version").decode().strip(),
                      library=checksum(args.libcrypto),checks=rig.checks)
        (work/"locker.json").write_text(json.dumps(report,indent=2)+"\n")
        print(len(rig.checks),"provider checks,",len(report["loads"]),"encrypted fixtures,",
              len(report["rejections"]),"rejections,",report["crash_before_commit"],flush=True)
    if live:
        # The transient database, plaintext files and test identities are
        # gone before the first measured request reaches the live server.
        soak_running(live,work,args.soak_seconds,report["soak_inputs"])
