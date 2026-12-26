"""Validate candidates out of process. Only completed checks can grant admission."""
from array import array
import ctypes as ct
import json
import os
from pathlib import Path
import subprocess
import sys

if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parent))
from ac_abi import I, DeviceStats, Runtime, plain
from ac_reference import Reference, compare, inputs


def check(code, what):
    if code<0: raise ValueError("%s returned %d"%(what,code))
    return code


class Device:
    def __init__(self,rt,backend,provider,path,budget):
        self.lib=lib=rt.lib
        self.ids=[]
        self.session=None
        if not Path(provider).is_file():
            raise ValueError("missing "+str(provider))
        data=Path(path).read_bytes()
        error=I()
        self.session=lib.acd_open(backend,os.fsencode(provider),budget,data,len(data),ct.byref(error))
        if not self.session: raise ValueError("open device failed (%s)"%error.value)

    def __enter__(self): return self

    def __exit__(self,*_):
        self.close()

    def close(self):
        if self.session:
            self.lib.acd_close(self.session)
            self.session=None
            self.ids=[]

    def stats(self):
        out=DeviceStats()
        check(self.lib.acd_stats(self.session,ct.byref(out)),"device stats")
        return plain(out)

    def load(self,path):
        data=Path(path).read_bytes()
        return check(self.lib.acd_load(self.session,data,len(data)),"device pipeline")

    def reset(self):
        while self.ids:
            check(self.lib.acd_free(self.session,self.ids.pop()),"release buffer")

    def bind(self,x,y,kind):
        self.reset()
        self.n=len(x)
        for i in range(3):
            self.ids.append(check(self.lib.acd_alloc(self.session,kind,self.n),"allocate"))
        self.buf=array("I",[0])*self.n
        self.x,self.y=x,y
        self.upload(0)
        self.upload(1)

    def upload(self,j):
        data=self.x if j==0 else self.y
        check(self.lib.acd_upload(self.session,self.ids[j],data.buffer_info()[0],self.n),"upload")

    def submit(self):
        check(self.lib.acd_submit(self.session,0,*self.ids,self.n),"submit")
        check(self.lib.acd_wait(self.session),"wait")

    def read(self):
        check(self.lib.acd_read(self.session,self.ids[2],self.buf.buffer_info()[0],self.n),"read")
        return self.buf


def native_cases(rt,fn,cases,fp):
    rt.lib.ac_host_invoke(fn,None,None,None,0)
    for n,(x,y,expected_out) in cases.items():
        for off,mode in ((0,0),(1,0),(3,1),(7,2),(13,3)):
            length=4*n
            memory=[ct.create_string_buffer(length+80) for _ in range(3)]
            addresses=[ct.addressof(m)+16+off*(j+1) for j,m in enumerate(memory)]
            for m in memory: ct.memset(ct.addressof(m),165,ct.sizeof(m))
            for dst,data in zip(addresses,(x,y)):
                ct.memmove(dst,data.buffer_info()[0],length)
            start,end=addresses[:2]
            target={0:2,1:0,2:1,3:0}[mode]
            saved=[m.raw for m in memory]
            want=expected_out
            if mode==3:
                end=start
                want=cases.alias[n]
            dst=addresses[target]
            rt.lib.ac_host_invoke(fn,start,end,dst,n)
            got=array("I",ct.string_at(dst,length))
            for j,m in enumerate(memory):
                expected=saved[j]
                if j==target:
                    pos=dst-ct.addressof(m)
                    expected=expected[:pos]+got.tobytes()+expected[pos+length:]
                if m.raw!=expected:
                    raise ValueError("out-of-span write at count %d, alias mode %d"%(n,mode))
            yield compare(want,got,fp,0)


def device_cases(rt,c,provider,work,cases,ref,budget,ulp,record):
    with Device(rt,c["domain"],provider,work/c["object"],budget) as d:
        for n in (1,63,64,65,257,4101):
            x,y,want=cases[n]
            d.bind(x,y,ref.kind)
            d.submit()
            yield compare(want,d.read(),ref.fp,ulp)
        d.reset()
        stats=d.stats()
        if stats["buffers"]!=0 or stats["pending"] or stats["passes"]!=6:
            raise ValueError("device did not finish and release resources")
        record["device"]=stats


def wasm_cases(c,work,cases,fp):
    # The guest has its own linear memory. Do not quote V8 timings as
    # host-native latency or interchange its pointers with Step.cpu.
    js="""
    const fs = require('node:fs');
    const mod = new WebAssembly.Module(fs.readFileSync(process.argv[1]));
    const e = new WebAssembly.Instance(mod,{}).exports;
    const n = 4101;
    e.memory.grow(2);
    const base = e.memory.buffer.byteLength - 65536;
    const buf = new Uint8Array(e.memory.buffer,base);
    const src=fs.readFileSync(0);
    if (src.length!==8*n) throw Error("unexpected input length");
    buf.fill(165);
    buf.set(src,1);
    const fn=e[process.argv[2]];
    fn(0,0,0,0n);
    fn(base+1,base+1+4*n,base+1+8*n,BigInt(n));
    if(buf[0]!==165 || buf[1+12*n]!==165 ||
       !Buffer.from(buf.slice(1,1+8*n)).equals(src)) throw Error("bounds");
    process.stdout.write(buf.slice(1+8*n,1+12*n));
    """
    x,y,want=cases[4101]
    p=subprocess.run(["node","-e",js,work/c["object"],c["symbol"]],input=x.tobytes()+y.tobytes(),
                     capture_output=True,timeout=30)
    if p.returncode: raise ValueError(p.stderr.decode(errors="replace")[-512:])
    yield compare(want,array("I",p.stdout),fp,0)


class Cases(dict):
    def __init__(self,ref,names):
        super().__init__()
        self.alias={}
        for n in (*range(1,18),31,32,33,63,64,65,127,257,4101):
            x,y=inputs(n,4868+n,ref.fp)
            self[n]=(x,y,ref.vector(x,y,names))
            self.alias[n]=ref.vector(x,x,names)


def validate_one(rt,native,c,work,cases,ref,spec):
    rec=dict(id=c["id"],words=0,max_ulp=0,nan_payloads=0,bitwise=True)
    if c["features"]&~rt.hardware["feature_bits"]:
        raise ValueError("feature check failed")
    if c["domain"]:
        tests=device_cases(rt,c,spec["providers"][str(c["domain"])],work,cases,ref,spec["memory"],spec["ulp"],rec)
    elif c["backend"]=="wasm":
        tests=wasm_cases(c,work,cases,ref.fp)
    else:
        tests=native_cases(rt,getattr(native,c["symbol"]),cases,ref.fp)
    for q in tests:
        rec["words"]+=q["words"]
        rec["max_ulp"]=max(rec["max_ulp"],q["max_ulp"])
        rec["nan_payloads"]+=q["nan_payloads"]
        rec["bitwise"] &= q["bitwise"]
    if not rec["words"]: raise ValueError("empty verification")
    rec.update(verified=True,status="numerically_bounded" if rec["max_ulp"] else "differentially_tested",
               scope="Wasm VM" if c["backend"]=="wasm" else "local device" if c["domain"] else "native object")
    return rec


def run_probe(spec_file):
    work=spec_file.parent
    spec=json.loads(spec_file.read_bytes())
    rt=Runtime(spec["runtime"])
    native=ct.CDLL(spec["library"])
    ref=Reference(json.loads((work/"checked.json").read_bytes()),spec["graph"])
    for names,group in grouped(spec["candidates"]).items():
        cases=Cases(ref,names)
        for c in group:
            print(json.dumps(dict(id=c["id"],start=True)),flush=True)
            try:
                rec=validate_one(rt,native,c,work,cases,ref,spec)
            except (ValueError,AttributeError,OSError,subprocess.TimeoutExpired) as exc:
                rec=dict(id=c["id"],verified=False,reason=str(exc))
            print(json.dumps(rec),flush=True)


def grouped(candidates):
    groups={}
    for c in candidates:
        groups.setdefault(tuple(c["functions"]),[]).append(c)
    return groups


def verify(build,ref,library):
    work=build.work
    pending={c["id"]:c for c in build.candidates}
    records={}
    errors=0
    while pending:
        spec=dict(runtime=str(build.rt.path),library=str(library),graph=ref.graph,ulp=build.args.ulp,
                  providers={k:str(v) for k,v in build.providers.items()},memory=build.args.memory,
                  candidates=list(pending.values()))
        path=work/"probe.json"
        path.write_text(json.dumps(spec))
        p=subprocess.run([sys.executable,"-I","-B",__file__,path],cwd=work,env=build.env,
                         capture_output=True,text=True,timeout=build.args.timeout)
        active=None
        for line in p.stdout.splitlines():
            v=json.loads(line)
            if v.get("start"): active=v["id"]
            elif v["id"]==active and active in pending:
                records[active]=v
                pending.pop(active)
                active=None
            else: raise ValueError("invalid verifier record")
        if p.returncode and active in pending and errors<3:
            errors+=1
            pending.pop(active)
            records[active]=dict(verified=False,reason="isolated check exited %d"%p.returncode)
        elif p.returncode or pending:
            raise ValueError("incomplete validation: "+p.stderr[-1200:])
    for c in build.candidates:
        rec=records[c["id"]]
        c.update(verified=rec["verified"],verification=rec)
        if not c["verified"]:
            build.reject(c["functions"],c["backend"],rec["reason"])
    return records


if __name__=="__main__":
    run_probe(Path(sys.argv[1]).resolve())
