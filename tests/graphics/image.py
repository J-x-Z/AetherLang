"""Independent packed-byte oracle, including clipping, row padding and alpha."""
import argparse
import ctypes as ct
import hashlib
import json
from pathlib import Path
import random

U,I,Q,P = ct.c_uint32,ct.c_int32,ct.c_uint64,ct.c_void_p
class Desc(ct.Structure):
    _fields_=[(n,U) for n in "ops sw sh src_stride dw dh dst_stride base_stride x y width height opacity".split()]+[
        (n,I) for n in "xx xy tx yx yy ty".split()]

class Pixels(ct.Structure):
    _fields_=[("data",P),("bytes",Q)]

def rgba(x):
    return list(x.to_bytes(4,"little"))

def oracle(d,src,bg,dst):
    def clamp(x,hi=255):
        return min(hi,max(0,x))
    def read(x,y):
        return src[clamp(y,d.sh-1)*d.src_stride+clamp(x,d.sw-1)]
    mask=d.ops
    out=dst[:]
    for y in range(d.y,d.y+d.height):
        for x in range(d.x,d.x+d.width):
            if mask&256:
                sx=(x*d.xx+y*d.xy+d.tx)//65536
                sy=(x*d.yx+y*d.yy+d.ty)//65536
                sx,sy=clamp(sx,d.sw-1),clamp(sy,d.sh-1)
            elif mask&512:
                sx=((2*x+1)*d.sw)//(2*d.dw)
                sy=((2*y+1)*d.sh)//(2*d.dh)
            else:
                sx,sy=x,y
            pixel=read(sx,sy)
            r,g,b,a=rgba(pixel)
            if mask&128:
                box=[rgba(read(sx+i,sy+j)) for j in (-1,0,1) for i in (-1,0,1)]
                r,g,b,a=[(sum(c)+4)//9 for c in zip(*box)]
            if mask&1:
                r,b=b,r
            if mask&4096:
                a=255
            if mask&16:
                raw=[(pixel>>shift)&1023 for shift in (0,10,20)]
                r,g,b=[int(255*v/(255+v)+0.5) for v in raw]
                a=85*(pixel>>30)
            if mask&2:
                u,v=g-128,b-128
                r,g,b=[clamp((256*r+term+128)//256) for term in (403*v,-48*u-120*v,475*u)]
            if mask&8:
                r,g,b=[round(c*c/255) for c in (r,g,b)]
            if mask&32:
                r,g,b=[round(c*a/255) for c in (r,g,b)]
            if mask&2048:
                r,g,b,a=[round(c*d.opacity/255) for c in (r,g,b,a)]
            if mask&64:
                bottom=rgba(bg[y*d.base_stride+x])
                r,g,b,a=[clamp(c+round(back*(1-a/255))) for c,back in zip((r,g,b,a),bottom)]
            if mask&4:
                r,g,b=[clamp((w+128)//256) for w in
                       (54*r+183*g+19*b,32768-29*r-99*g+128*b,32768+128*r-116*g-12*b)]
            if mask&1024:
                r,b=b,r
            out[y*d.dst_stride+x]=int.from_bytes(bytes((r,g,b,a)),"little")
    return out

def fixture(seed,i):
    rng=random.Random(seed*1000+i)
    w,h=rng.randint(1,41),rng.randint(1,35)
    op=i%3
    sw,sh=(w,h) if op==0 else (rng.randint(1,31),rng.randint(1,27))
    mode=[0,512,256][op]
    load=rng.choice([0,1,2,16])
    mask=mode|load|rng.choice([0,4,1024])|(rng.randrange(8)<<3 & (8|32))
    if load!=16 and i%5==0: mask|=128
    if i%4: mask|=64
    if i%7: mask|=2048
    if i<12:
        w,h,sw,sh=37,19,37,19
        mask=[0,1,32,64,128,256,1|1024,512,8|32|64|2048,16,2,4][i]
    if i in (12,13):
        sw,sh,w,h,mask=17,19,34,38,512|1|8|32|64
    if i in (14,15,16):
        sw,sh,mask=w,h,32|64
    if i==17:
        sw,sh,w,h,mask=23,27,46,54,512|1|8|32|64|2048
    if i in (18,19,20,21):
        sw,sh,w,h=25,23,50,46
        mask=512|[32|64,32|8|64|2048|1024,1|64,0][i-18]
    if 128<=i<136:
        sw,sh,w,h=37,19,37,19
        mask=4096|[0,1,1|32|64|1024,1|8|32|64|2048,1|128,1024,256|1,1|512|2048|64][i-128]
        if mask&512: w,h=2*sw,2*sh
    x,y=rng.randrange(w),rng.randrange(h)
    rw,rh=rng.randint(1,w-x),rng.randint(1,h-y)
    if i%3==0 or i<14: x,y,rw,rh=0,0,w,h
    if i==17: x,y,rw,rh=1,3,w-3,h-5
    if i in (18,19,20,21): x,y,rw,rh=i%2,(i//2)%2,47,43
    if i%29==28: rw=0
    affine=[(0,65536,0,-65536,0,(sh-1)*65536),
            (65536,-32001,5000,32768,65536,-70000),
            (-65536,0,(sw-1)*65536,0,-65536,(sh-1)*65536)]
    d=Desc(mask,sw,sh,sw+i%4,w,h,w+i%7,w+i%3,x,y,rw,rh,rng.choice((0,1,23,127,254,255)),*affine[(i//3)%len(affine)])
    def pixels(n):
        return [rng.getrandbits(32) for _ in range(n)]
    src=pixels(sh*d.src_stride)
    src[:min(5,len(src))]=[0,0xffffffff,0xff007f01,0x80020304,0x0000ffff][:min(5,len(src))]
    bg=pixels(h*d.base_stride)
    dst=pixels(h*d.dst_stride+4)
    return d,src,bg,dst

def openlib(path):
    lib=ct.CDLL(str(path.resolve()))
    def sig(fn,ret,*types):
        f=getattr(lib,"ag_image_"+fn)
        f.argtypes=list(types)
        f.restype=ret
    sig("init",I,P,U,U,U,U)
    sig("compile",I,P,U,Q,P)
    sig("drop",None,P)
    sig("bytes",Q,P)
    sig("steps",U,P)
    sig("passes",U,P)
    sig("cpu",I,P,P,P)
    sig("cpu_reference",I,P,P,P)
    assert lib.ag_graphics_abi()==1
    return lib

def owned(words):
    data=(U*len(words))(*words)
    return Pixels(ct.addressof(data),ct.sizeof(data)),data

def invalid(lib):
    d=Desc()
    ref=ct.byref
    assert lib.ag_image_init(ref(d),1,1,1,0)==-1
    assert lib.ag_image_init(ref(d),16385,1,1,1)==-1
    plan=P(1)
    assert lib.ag_image_init(ref(d),10,10,20,20)==0
    for attr,value,expected in (("ops",0,-1),("ops",768,-1),("ops",512|16|128,-13),
                                ("ops",512|4096|2,-13),("ops",512|4096|16,-13),("ops",512|8192,-1),
                                ("x",2,-8),("src_stride",9,-6),("src_stride",0xffffffff,-6)):
        bad=Desc.from_buffer_copy(d)
        setattr(bad,attr,value)
        assert lib.ag_image_compile(ref(bad),1,0,ref(plan))==expected and not plan.value
    d.ops,d.xx=256,2**31-1
    assert lib.ag_image_compile(ref(d),1,0,ref(plan))==-6
    d.ops=512|32|1
    assert lib.ag_image_compile(ref(d),0,100,ref(plan))==-7 and not plan.value
    assert lib.ag_image_compile(ref(d),1,100,ref(plan))==0
    src,a=owned([7]*400)
    dst,b=owned([0x11223344]*400)
    views=(Pixels*4)(src,Pixels(),dst,Pixels())
    views[2].bytes-=1
    assert lib.ag_image_cpu(plan,None,views)==-8 and all(x==0x11223344 for x in b)
    views[2]=src
    assert lib.ag_image_cpu(plan,None,views)==-11 and all(x==7 for x in a)
    d.ops=512
    assert lib.ag_image_cpu(plan,ref(d),views)==-10
    lib.ag_image_drop(plan)

def check(lib,n,seed,execute=None):
    pixels=calls=0
    digest=hashlib.sha256()
    for i in range(n):
        d,src,bg,initial=fixture(seed,i)
        expected=oracle(d,src,bg,initial)
        digest.update(bytes((U*len(expected))(*expected)))
        for mode in (0,1,2):
            plan=P()
            full=Desc.from_buffer_copy(d)
            full.x=full.y=0
            full.width,full.height=d.dw,d.dh
            assert lib.ag_image_compile(ct.byref(full),mode,0,ct.byref(plan))==0
            needed=lib.ag_image_bytes(plan)
            count=lib.ag_image_steps(plan)
            if mode==1: assert count==1 and needed==0,(i,d.ops,count,needed)
            elif mode==0: assert count==lib.ag_image_passes(plan)
            if execute is None:
                arrays=[owned(x) for x in (src,bg,initial,[0xa5a5a5a5]*(needed//4))]
                views=(Pixels*4)(*(v for v,a in arrays))
                assert lib.ag_image_cpu(plan,ct.byref(d),views)==0,(i,mode)
                assert arrays[0][1][:]==src and arrays[1][1][:]==bg
                got=arrays[2][1][:]
                arrays[2][1][:]=initial
                assert lib.ag_image_cpu_reference(plan,ct.byref(d),views)==0
                assert arrays[2][1][:]==expected,(i,mode,"lowered map")
            else:
                got=execute(plan,d,src,bg,initial,needed,mode)
            if got!=expected:
                j=next(k for k,v in enumerate(got) if v!=expected[k])
                raise AssertionError((i,mode,d.ops,j,hex(got[j]),hex(expected[j])))
            pixels+=len(got)
            calls+=count if d.width*d.height else 0
            lib.ag_image_drop(plan)
    return dict(cases=n,seed=seed,words=pixels,steps=calls,reference=digest.hexdigest())

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("lib",type=Path)
    p.add_argument("--cases",type=int,default=136)
    a=p.parse_args()
    lib=openlib(a.lib)
    invalid(lib)
    print(json.dumps(check(lib,a.cases,4217)))
