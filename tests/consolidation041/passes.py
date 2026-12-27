"""Compare CPU state traversals, including every output byte and an independent small oracle."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import random
from statistics import median
import struct
import subprocess
import tempfile

from cpu import HERE, PROTOCOL, checksum, dump, identity, sample, stats

VARIETIES = ("mixed", "repeated", "untouched", "hamiltonian")
# The last two fields specify invocations per sample and samples after one warmup.
SCAN = [(n, k, 17, loops, count) for k in range(3)
        for n,loops,count in ((2,96,32),(4,64,32),(6,32,24),(8,16,24),(12,4,24),
                              (16,1,8),(18,1,4),(20,1,2),(22,1,1))]
PAULI = [(n,3,size,loops,count) for size in (1,2,3,8)
         for n,loops,count in ((6,96,24),(12,8,24),(16,1,8),(20,1,2))]
CHECK = [(n,k,17 if k!=3 else n%8+1,1,0) for k in range(4) for n in range(2,13)]
CHECK += [(7,3,k,1,0) for k in (1,2,3,8,15,16)]


def circuit(n, kind, size):
    if kind!=2:
        for q in range(n):
            yield 6,q,0,0.051*q+0.41
    for j in range(21 if kind==3 else size):
        t=(5*j+1)%n
        r=(t+1+(3*j)%(n-1))%n
        angle=0.124*j-0.461
        if kind==1:
            yield (8,5,6,10)[j%4],t,r,angle
            yield (9,7,7,10)[j%4],t,r,0.4-angle
        elif kind==2:
            yield (5,8,10)[j%3],n-1,0,angle
        else:
            yield 1+j%10,t,r,angle
    yield 1,0,0,0.0


def evolve(n, kind, size, basis):
    # Basis expansion using independent Python complex arithmetic. Visit the
    # entire old state for each gate, including untouched indices.
    psi=[0j]*(1<<n)
    psi[basis%len(psi)]=1
    for k,t,q,theta in circuit(n,kind,size):
        s,c=math.sin(theta/2),math.cos(theta/2)
        out=[0j]*len(psi)
        for i,a in enumerate(psi):
            if a==0:
                continue
            b=(i>>t)&1
            j=i^(1<<t)
            if k==10:
                out[i if (i>>q)&1==b else j^(1<<q)]+=a
            elif k>=8 and not (i>>q)&1:
                out[i]+=a
            elif k in (2,8):
                out[j]+=a
            elif k==3:
                out[j]+=a*(-1j if b else 1j)
            elif k in (4,9):
                out[i]+=-a if b else a
            elif k==1:
                out[i]+=(-a if b else a)/math.sqrt(2)
                out[j]+=a/math.sqrt(2)
            elif k==7:
                out[i]+=a*complex(c,s if b else -s)
            elif k in (5,6):
                out[i]+=a*c
                out[j]+=a*s*(-1j if k==5 else -1 if b else 1)
            else:
                raise ValueError(k)
        psi=out
    return psi


def observables(n, count):
    psi=evolve(n,3,count,0)
    vals=[]
    for k in range(count):
        x=(k*359+1)%(1<<n)
        z=((k+1)*453)%(1<<n)
        # Direct action on each wire in computational basis order.
        result=[]
        for i,a in enumerate(psi):
            dst=i
            for q in range(n):
                mask=1<<q
                if z&mask and i&mask:
                    a=-a
                if x&mask:
                    dst^=mask
                    if z&mask:
                        a*=1j
            result.append(a*psi[dst].conjugate())
        vals.append(math.fsum(v.real for v in result))
        assert abs(math.fsum(v.imag for v in result))<1e-12
    return vals+[math.fsum(a*(0.441*k-1.3) for k,a in enumerate(vals))]


def oracle(payload,n,kind,size,full):
    if kind==3:
        assert len(payload)==8*(size+1)
        actual=struct.unpack(f"={size+1}d",payload)
        assert all(map(math.isfinite,actual))
        if n>12:
            return
        assert max(abs(a-b) for a,b in zip(actual,observables(n,size)))<=1e-12
        return
    count=1<<n
    batch=5 if n<=8 else 1
    stripes=max(1,min(1024,count//128))
    nb=count*batch*8
    assert len(payload)==nb+(0 if full else stripes*8*batch+batch*16)
    for k in range(batch):
        if not full:
            part=struct.unpack_from(f"={2*stripes}f",payload,nb+8*stripes*k)
            assert all(x>=0 and math.isfinite(x) for x in part)
            assert abs(math.fsum(part)-1)<=1e-5
            assert sum(struct.unpack_from("=QQ",payload,nb+stripes*8*batch+k*16))==257
        if n>12:
            continue
        expected=evolve(n,kind,size,k+13)
        pairs=struct.iter_unpack("=ff",memoryview(payload)[k*count*8:(k+1)*count*8])
        assert all(abs(complex(x,y)-v)<=2e-5 for (x,y),v in zip(pairs,expected))
        if full:
            continue
        for b in (0,1):
            exact=math.fsum(abs(v)**2 for i,v in enumerate(expected) if (i>>(n-1))==b)
            assert abs(exact-math.fsum(part[b::2]))<=2e-5


def sources(root):
    return {f:checksum(root/"stdlib"/f) for f in ("statevector.aeth","quantum_pauli.aeth","quantum.aeth")}


def reuse(a,report):
    """Run verified local products again. Preserve the original build and driver in its own receipt."""
    folder=a.reuse.resolve(strict=True)
    receipt=folder/"results.json"
    previous=json.loads(receipt.read_bytes())
    assert all(report[k]==previous[k] for k in ("host","compiler","backend","optimization"))
    # The measuring script may have changed, the compiled inputs must match.
    assert all(previous["source"][k]==report["source"][k] for k in ("passes.aeth","timer.c","emit.c"))
    assert len(a.root)==len(previous["versions"])
    bins={}
    for label,root in a.root:
        assert label.isidentifier() and label not in bins
        data=previous["versions"][label]
        exe=folder/label
        assert not exe.is_symlink() and data["binary"]==checksum(exe)
        assert data["lib"]==sources(Path(root).resolve(strict=True))
        report["versions"][label]={k:data[k] for k in ("binary","lib","size")}
        bins[label]=exe
    report["reused"]=dict(run=folder.name,sha256=checksum(receipt))
    return bins


def compile_all(a,folder,report):
    env=dict(os.environ)
    for key in ("AETHER_PATH","AETHC","AETHER_SYSROOT","AETHER_BACKEND"):
        env.pop(key,None)
    common=[]
    for name in ("timer","emit"):
        obj=folder/f"{name}.o"
        subprocess.run([env.get("CC","clang"),"-O2","-c",HERE/f"{name}.c","-o",obj],check=True)
        common.extend(("--link-object",obj))
    versions={}
    for label,root in a.root:
        if not label.isidentifier() or label in versions:
            raise ValueError("each label must be a unique identifier")
        lib=Path(root).resolve(strict=True)
        exe=folder/label
        command=[a.compiler,"build",HERE/"passes.aeth","--sysroot",lib,
                 "--backend",a.backend,"-O"+a.opt,*common,"-o",exe]
        _,info=sample(command,env=env)
        report[label]=dict(binary=checksum(exe),size=exe.stat().st_size,lib=sources(lib))
        if not a.check:
            report[label]["build"]=info
        versions[label]=exe
    return versions


def main():
    if not __debug__:
        raise SystemExit("run without -O")
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--compiler",required=True,type=Path)
    ap.add_argument("--root",action="append",nargs=2,metavar=("NAME","SYSROOT"),required=True)
    ap.add_argument("--work-dir",type=Path,required=True)
    ap.add_argument("--reuse",type=Path,help="local, previously compiled passes directory")
    ap.add_argument("--backend",default="llvm",choices=("llvm","c"))
    ap.add_argument("--opt",default="2",choices=("0","2","3"))
    ap.add_argument("--pairs",type=int,default=6)
    ap.add_argument("--check",action="store_true",help="correctness only, small exact controls")
    ap.add_argument("--state",action="store_true",help="skip sampling and probability reduction")
    ap.add_argument("--only",choices=VARIETIES,nargs="+",default=VARIETIES)
    ap.add_argument("--widths",nargs="+",type=int,default=range(2,23))
    a=ap.parse_args()
    if not a.check and (a.pairs<PROTOCOL["min_pairs"] or len(a.root)<2):
        ap.error("timing requires paired arms and at least 5 rounds")
    a.work_dir.mkdir(parents=True,exist_ok=True)
    folder=Path(tempfile.mkdtemp(dir=a.work_dir.resolve(),prefix="passes-"))
    a.compiler=a.compiler.resolve(strict=True)
    report=dict(host=platform.platform(),compiler=identity(a.compiler),backend=a.backend,state=a.state,
                optimization=a.opt,source={f:checksum(HERE/f) for f in
                    ("passes.aeth","passes.py","timer.c","emit.c")},versions={},cases={})
    versions=reuse(a,report) if a.reuse else compile_all(a,folder,report["versions"])
    cases=[row for row in (CHECK if a.check else SCAN+PAULI)
           if VARIETIES[row[1]] in a.only and row[0] in a.widths]
    assert cases
    rng=random.Random(7021)
    for row in cases:
        n,kind,size,loops,times=row
        key=f"{VARIETIES[kind]}.{n}.{size}"
        blocks={v:[] for v in versions}
        fingerprint=None
        for rnd in range(1 if a.check else a.pairs):
            if rnd%2==0:
                order=list(versions)
                rng.shuffle(order)
            else:
                order.reverse()
            for label in order:
                cmd=[versions[label],*row,int(a.state)]
                if a.check:
                    output=subprocess.check_output(list(map(str,cmd)),cwd=folder)
                else:
                    output,info=sample(cmd,cwd=folder)
                *lines,body=output.split(b"\n",times+1)
                assert len(lines)==times+1
                digest=hashlib.sha256(body).hexdigest()
                if fingerprint is None:
                    oracle(body,n,kind,size,a.state)
                    fingerprint=digest
                if digest!=fingerprint:
                    raise ValueError((key,label,rnd,"different full binary output",fingerprint,digest))
                if not a.check:
                    blocks[label].append(dict(process=info,warmup_ns=int(lines[0]),
                                         ns=[int(x)/loops for x in lines[1:]],order=order.index(label)))
        entry=dict(row=row,digest=fingerprint)
        if not a.check:
            entry["raw"]=blocks
            entry["stats"]={}
            ref=None
            for label,data in blocks.items():
                med=[median(b["ns"]) for b in data]
                if ref is None:
                    ref=med
                entry["stats"][label]=dict(ns=stats([x for b in data for x in b["ns"]]),
                                paired=stats([v/r for v,r in zip(med,ref)]))
        report["cases"][key]=entry
        dump(folder/"results.json",report)
    print(folder,len(cases),"cases",len(versions),"arms",flush=True)


if __name__=="__main__":
    main()
