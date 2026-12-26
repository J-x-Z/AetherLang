"""Exercise the optional local encrypted release consumer end to end.
No private fixtures, external services, network, model downloads or SDK keys.
"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time
from measure import ROOT, build, checksum, sample
from provider import Rig, options, prepare, vectors
from training import unpack


def predict(path):
    """Direct real-valued simulator independent of Aether kernels, one input."""
    data=unpack(path)
    w=data["width"]
    p=data["weights"]
    x,y=.375,-.25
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
    return 1/(1+math.exp(-score))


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


def exercise(r,a,exe,peer):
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
    reject("old issuer after rotation",64,*read(12,2),key=private2)
    reject("old recipient after rotation",65,*read(12,2,new=True))
    reject("signed rollback",67,*signed(12,2,1,data["hybrid"]))
    for i,name,k in [(11,"file",1),(13,"checkpoint",3),(14,"circuit",4),(15,"mlp",2)]:
        result=locker(*signed(i,k,2,data[name],new=True),key=private2)
        assert locker(*read(i,k,2,True),key=private2)==result
    for path in w.glob("publications.sqlite*"):
        for f in data.values(): assert f.read_bytes() not in path.read_bytes()
    with sqlite3.connect(db) as con:
        assert con.execute("select count(*) from installed where generation=2").fetchone()==(5,)
        con.execute("update installed set generation=3 where id=12")
    con.close()
    reject("tampered stored generation",65,*read(12,2,new=True),key=private2)
    cfg=w/"null.cnf"
    cfg.write_text("openssl_conf=init\n[init]\nproviders=p\n[p]\nnull=n\n[n]\nactivate=1\n")
    env=dict(os.environ,OPENSSL_CONF=str(cfg))
    assert not any(json.loads(r.op("probe",env=env)).values())
    r.op("seal","local.der",data["file"],"forbidden",env=env,code=61)
    r.op("sign","inventory.json","forbidden",env=env,code=61,data=signer)
    assert not (w/"forbidden").exists()
    report["disabled"]="null provider, discovery false and no output"
    return report


if __name__=="__main__":
    parser=options()
    parser.add_argument("--jxz",type=Path,required=True)
    parser.add_argument("--peer",type=Path)
    parser.add_argument("--models",type=Path)
    args=parser.parse_args()
    work,program,meta=prepare(args)
    exe=work/"locker"
    loader=build(args.compiler,ROOT/"examples/security/locker.aeth",exe,args.backend,
                 extra=("--link-object",args.libcrypto.resolve(),"-l","sqlite3"))
    with tempfile.TemporaryDirectory(dir=work) as d:
        rig=Rig(Path(d),args.openssl.resolve(),program)
        vectors(rig)
        report=exercise(rig,args,exe,(args.peer or args.openssl).resolve())
        report.update(build=loader,provider_build=meta,openssl=rig.tool("version").decode().strip(),
                      library=checksum(args.libcrypto),checks=rig.checks)
        (work/"locker.json").write_text(json.dumps(report,indent=2)+"\n")
        print(len(rig.checks),"provider checks,",len(report["loads"]),"encrypted fixtures,",
              len(report["rejections"]),"rejections,",report["crash_before_commit"])
