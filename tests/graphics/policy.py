"""Native profile selection, guarded persistence, pressure and transfer costs."""
import argparse
import ctypes as c
import hashlib
import json
from pathlib import Path
import random
import struct
from image import U,I,Q,P,Desc

by = c.byref

def fields(kind,names):
    return [(n,kind) for n in names.split()]

class Part(c.Structure):
    _fields_ = [("data",c.c_char_p), ("bytes",Q)]

class Recipe(c.Structure):
    _fields_ = fields(U,"id backend fusion group path vector layout buffers batch depth") + fields(Q,"bytes traffic")

class Request(c.Structure):
    _fields_ = fields(U,"goal devices max_depth min_samples") + fields(Q,"max_bytes deadline_ns")

class Choice(c.Structure):
    _fields_ = [("recipe",Recipe)]+fields(U,"samples eligible")+fields(Q,"p50 p95 p99 mean_interval mean_uj score")

class Hardware(c.Structure):
    _fields_ = fields(U,"backend group max_group simd shared_bytes live_stages bytes_per_us op_pixels_per_us dispatch_ns sync_ns")+fields(Q,"staging_bytes")

class Guide(c.Structure):
    _fields_ = fields(U,"candidate backend group fusion path steps")+fields(Q,"scratch traffic io_ns compute_ns predicted_ns")

def open_policy(path):
    lib=c.CDLL(str(path.resolve()))
    def bind(name,ret,*args):
        method=getattr(lib,"ag_"+name)
        method.restype=ret
        method.argtypes=args
        setattr(lib,name,method)
    bind("tune_key",I,P,P)
    bind("tune_new",P,P)
    bind("tune_drop",None,P)
    bind("tune_add",I,P,P)
    bind("tune_record",I,P,U,Q,Q,Q)
    bind("tune_reject",I,P,U)
    bind("tune_choose",I,P,P,P)
    bind("tune_save",Q,P,P,Q)
    bind("tune_load",I,P,P,Q)
    bind("image_guide",I,P,P,U,Q,P,P)
    bind("image_init",I,P,U,U,U,U)
    bind("image_drop",None,P)
    bind("image_steps",U,P)
    bind("image_bytes",Q,P)
    return lib

def make_key(lib,parts):
    assert len(parts)==7
    key=c.create_string_buffer(32)
    assert not lib.tune_key((Part*7)(*(Part(p,len(p)) for p in parts)),key)
    assert key.raw==hashlib.sha256(b"AGK\x01"+b"".join(struct.pack("<I",len(p))+p for p in parts)).digest()
    return key.raw

def save(lib,t):
    size=lib.tune_save(t,None,0)
    assert 72<=size<=75336
    block=c.create_string_buffer(size)
    assert lib.tune_save(t,block,size-1)==size and not any(block.raw)
    assert lib.tune_save(t,block,size)==size
    assert hashlib.sha256(block.raw[:-32]).digest()==block.raw[-32:]
    return block.raw

def tune(lib):
    parts=[b"checked\0ir",b"llvm2",b"gpu",b"caps",b"driver",b"rgba8-exact",b"layout"]
    keys=[make_key(lib,parts)]
    for i in range(7):
        keys.append(make_key(lib,parts[:i]+[parts[i]+b"x"]+parts[i+1:]))
    assert len(set(keys))==8
    assert lib.tune_key((Part*7)(),c.create_string_buffer(32))==-1
    t=lib.tune_new(keys[0])
    q=Request(0,14,0,4,0,0)
    pick=Choice()
    choose=lambda: lib.tune_choose(t,by(q),by(pick))
    rs=[Recipe(1,1,1,0,0,4,1,2,1,1,100,200),Recipe(2,2,1,64,1,1,1,3,1,3,300,150),
        Recipe(3,3,0,64,0,1,1,4,2,2,400,600)]
    for r in rs:
        assert not lib.tune_add(t,by(r))
        assert lib.tune_add(t,by(r))==-1
    bad=Recipe.from_buffer_copy(rs[2])
    bad.id,bad.group=4,128
    assert lib.tune_add(t,by(bad))==-1
    assert choose()==-9
    assert lib.tune_record(t,1,0,0,0)==-1 and lib.tune_record(t,2,60100000000,1,1)==-1
    for n in range(150):
        for recipe,ns,interval,energy in ((1,160,160,50),(2,90,80,0),(3,100,43,120)):
            if n<22: ns=50000
            elif recipe==2 and n%16==0: ns=300
            assert not lib.tune_record(t,recipe,ns,interval,energy)
    for goal,expected in enumerate([3,3,1,2,1,3,2]):
        q.goal=goal
        assert not choose() and pick.recipe.id==expected and pick.samples==128
    assert (pick.p50,pick.p95,pick.p99)==(90,300,300)
    q.deadline_ns=200
    assert not choose() and pick.recipe.id==3 and pick.eligible==2
    q.max_depth=1
    assert not choose() and pick.recipe.id==1
    q.max_bytes=99
    assert choose()==-9
    q=Request(4,4,0,4,0,0)
    assert choose()==-9
    blob=save(lib,t)
    # Cross-boot restore requires identical trusted registration. Changing
    # even one key field or the compiler-approved candidates invalidates it.
    for i,k in enumerate([*keys,keys[0]]):
        fresh=lib.tune_new(k)
        for r in rs:
            copy=Recipe.from_buffer_copy(r)
            if i==8: copy.bytes+=1
            assert not lib.tune_add(fresh,by(copy))
        assert lib.tune_load(fresh,blob,len(blob))==(-10 if i else 0)
        if not i: assert save(lib,fresh)==blob
        lib.tune_drop(fresh)
    broken=[blob[:70],blob[:-1],blob+b"x",blob[:100]+b"x"+blob[101:]]
    for idx,val in [(96,129),(100,2),(104,0),(len(blob)-40,2**63)]:
        b=bytearray(blob[:-32])
        struct.pack_into("<Q" if idx>=104 else "<I",b,idx,val)
        broken.append(bytes(b)+hashlib.sha256(b).digest())
    for b in broken:
        assert lib.tune_load(t,b,len(b))<0
        assert save(lib,t)==blob
    assert not lib.tune_reject(t,2)
    assert not lib.tune_load(t,blob,len(blob))
    assert lib.tune_record(t,2,1,1,0)==-9
    q=Request(6,14,0,1,0,0)
    assert not choose() and pick.recipe.id==3 and pick.eligible==2
    for i in range(4,26):
        rs[0].id=i
        assert lib.tune_add(t,by(rs[0]))==(-2 if i>24 else 0)
    lib.tune_drop(t)
    return dict(choices=7,stale=8,corrupt=len(broken),bytes=len(blob),sha256=hashlib.sha256(blob).hexdigest())

def guide(lib):
    d=Desc()
    assert not lib.image_init(by(d),960,540,1920,1080)
    d.ops=617
    cpu=Hardware(1,0,0,4,0,0,30000,2000,100,50,0)
    gpu=Hardware(2,64,1024,32,32768,0,77000,24000,10000,180000,0)
    def run(items,budget=0,rc=0):
        out=Guide()
        p=P(17)
        assert lib.image_guide(by(d),(Hardware*len(items))(*items),len(items),budget,by(out),by(p))==rc
        if rc:
            assert not p
            return out
        assert out.scratch==lib.image_bytes(p)
        assert not out.steps or out.steps==lib.image_steps(p)
        lib.image_drop(p)
        return out
    full=run([cpu,gpu])
    assert full.backend==2 and full.fusion==1 and full.steps==1 and full.traffic==1920*1080*12
    d.width=d.height=16
    assert run([cpu,gpu]).backend==1
    d.width=d.height=0
    assert run([cpu,gpu]).predicted_ns==0
    d.width,d.height=1920,1080
    gpu.live_stages=1
    gpu.bytes_per_us=300000
    split=run([gpu])
    assert split.fusion==0 and split.steps==5 and split.scratch==1920*1080*8
    assert run([gpu],split.scratch-1).fusion==1
    gpu.live_stages=0
    gpu.staging_bytes=8*2**30
    assert run([cpu,gpu]).backend==1
    gpu.staging_bytes=0
    gpu.bytes_per_us=1000
    assert not lib.image_init(by(d),500,400,500,400)
    d.ops=128
    assert run([gpu]).path==2
    gpu.shared_bytes=128
    assert run([gpu]).path==0
    gpu.group=2048
    run([gpu],rc=-1)
    run([],rc=-1)
    return dict(cases=10,full_ns=full.predicted_ns,split_ns=split.predicted_ns)

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("lib",type=Path)
    lib=open_policy(p.parse_args().lib)
    print(json.dumps(dict(policy=tune(lib),model=guide(lib))))
