"""Run the reference fixtures on the explicitly selected hardware provider."""
import argparse
import ctypes as c
import json
from pathlib import Path
from image import openlib,check,fixture,oracle,Desc,U,I,Q,P

class View(c.Structure):
    _fields_=[("buffer",P),("offset",U),("count",U)]

class Stats(c.Structure):
    _fields_=[(k,Q) for k in ("plans idle dispatches lookups hits promoted specialized background pending generic "
                "evicted compile_failures guard_rejections input_pixels output_pixels scratch_peak logical_io_bytes "
                "parameter_bytes tiled threadgroup_loads").split()]+[("native_status",I),("group",U)]

class Device:
    def __init__(self,lib,target,src):
        vk=target=="vulkan"
        backend=3 if vk else 2
        def get(name,ret,*args):
            fn=getattr(lib,"ag_"+name)
            fn.argtypes=args
            fn.restype=ret
            return fn
        def provider(name,*args,ret=I):
            return get(("vk_" if vk else "metal_")+name,ret,*args)
        self.ctx=P()
        pp=c.POINTER(P)
        if vk:
            assert provider("open",P,U,U,pp)(None,3,16,c.byref(self.ctx))==0
        else:
            assert provider("open",P,P,U,U,pp)(None,None,32,3,c.byref(self.ctx))==0
        self.alloc=provider("alloc",P,Q,pp)
        self.contents=provider("contents",P,ret=P)
        self.release=provider("release",P,ret=None)
        self.begin=provider("begin",P,pp)
        self.submit=provider("submit",*([P] if vk else [P,P,P]))
        self.submit_args=[] if vk else [None,None]
        self.wait=provider("wait",P,P)
        self.encode=get("renderer_encode",I,P,P,P,P,P)
        self.warm=get("renderer_warm",I,P,P,P)
        self.tile=get("renderer_tile",I,P,P,Q)
        self.destroy=get("renderer_drop",None,P)
        self.stats=get("renderer_stats",I,P,P)
        create=get("renderer_new",I,U,P,P,Q,U,U,U,pp)
        self.renderers=[P() for i in range(3)]
        shader=src.read_bytes()
        for mode,renderer in enumerate(self.renderers):
            rc=create(backend,self.ctx,shader,len(shader),mode,0,3,c.byref(renderer))
            assert rc==0,("shader",rc)
        self.mode=0
        self.test_guards=True
        self.create=create
        self.shader=shader
    def close(self):
        for renderer in self.renderers:
            self.destroy(renderer)
        self.release(self.ctx)
    def report(self):
        rows=[]
        for renderer in self.renderers:
            s=Stats()
            assert not self.stats(renderer,c.byref(s))
            rows.append({k:getattr(s,k) for k,t in s._fields_})
        return rows
    def execute(self,plan,d,src,bg,initial,needed,mode):
        arrays=[src,bg,initial,[0xabcdef01]*(needed//4)]
        data=(View*4)()
        renderer=self.renderers[self.mode]
        frame=P()
        owned=[]
        try:
            for j,a in enumerate(arrays):
                if not a: continue
                buf=P()
                assert not self.alloc(self.ctx,4*(len(a)+64),c.byref(buf))
                owned.append(buf)
                data[j]=View(buf,64,len(a))
                addr=self.contents(buf)
                assert addr
                c.memset(addr,0x5e,256)
                c.memmove(addr+256,(U*len(a))(*a),4*len(a))
            assert not self.begin(self.ctx,c.byref(frame))
            if self.test_guards:
                new=Desc.from_buffer_copy(d)
                new.ops^=32
                assert self.encode(renderer,frame,plan,c.byref(new),data)==-10
                data[2].count=d.dst_stride*(d.dh-1)+d.dw-1
                assert self.encode(renderer,frame,plan,c.byref(d),data)==-8
                data[2].count=len(initial)
                original=data[2].buffer
                data[2].buffer=data[0].buffer
                assert self.encode(renderer,frame,plan,c.byref(d),data)==-11
                data[2].buffer=original
                self.test_guards=False
            rc=self.encode(renderer,frame,plan,c.byref(d),data)
            assert rc==0,(rc,self.report())
            if d.width*d.height:
                assert self.submit(frame,*self.submit_args)==0
                rc=self.wait(frame,None)
                assert rc==0,("completion",rc)
            self.release(frame)
            frame=P()
            for v,a in zip(data,arrays):
                if v.buffer:
                    buf=self.contents(v.buffer)
                    assert buf and c.string_at(buf,256)==b"^"*256
            assert (U*len(src)).from_address(self.contents(data[0].buffer)+256)[:]==src
            assert (U*len(bg)).from_address(self.contents(data[1].buffer)+256)[:]==bg
            return (U*len(initial)).from_address(self.contents(data[2].buffer)+256)[:]
        finally:
            if frame: self.release(frame)
            for b in owned: self.release(b)

def retire_regions(lib,gpu):
    # Fill every renderer slot with a different one-shot asynchronous
    # specialization. Drain the provider without looking up the old keys
    # through the renderer. New shapes must still become eligible.
    d,src,bg,dst=fixture(4217,12)
    plan=P()
    renderer=P()
    saved=gpu.renderers[2]
    assert not lib.ag_image_compile(c.byref(d),1,0,c.byref(plan))
    gpu.mode=2
    try:
        assert not gpu.create(2,gpu.ctx,gpu.shader,len(gpu.shader),2,64,1,c.byref(renderer))
        gpu.renderers[2]=renderer
        for w in range(1,17):
            d.width=w
            assert gpu.execute(plan,d,src,bg,dst,0,1)==oracle(d,src,bg,dst)
        sync=lib.ag_metal_specialize
        sync.argtypes=[P,P,Q,U,P,U,c.POINTER(P)]
        sync.restype=I
        for w in range(1,17):
            pipeline=P()
            assert not sync(gpu.ctx,gpu.shader,len(gpu.shader),0,(U*3)(d.ops,w,2),3,c.byref(pipeline))
            gpu.release(pipeline)
        d.width=17
        assert not gpu.warm(renderer,plan,c.byref(d))
        assert gpu.execute(plan,d,src,bg,dst,0,1)==oracle(d,src,bg,dst)
        stats=gpu.report()[2]
        assert stats["evicted"]==1 and stats["background"]==16 and stats["specialized"]>=1,stats
        return stats
    finally:
        gpu.renderers[2]=saved
        gpu.destroy(renderer)
        lib.ag_image_drop(plan)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("lib",type=Path)
    p.add_argument("target",choices=("metal","vulkan"))
    p.add_argument("shader",type=Path)
    p.add_argument("--tile",type=Path)
    p.add_argument("--cases",type=int,default=136)
    args=p.parse_args()
    lib=openlib(args.lib)
    gpu=Device(lib,args.target,args.shader)
    try:
        result=check(lib,args.cases,4217,gpu.execute)
        # Resolve stable plans ahead of time and independently try adaptive
        # promotion. Change the region width to force a real guard miss.
        for i in [0,1,4,5,8,9,10,11,12,13,15,22,34]:
            d,src,bg,dst=fixture(4217,i)
            plan=P()
            assert not lib.ag_image_compile(c.byref(d),1,0,c.byref(plan))
            try:
                gpu.mode=1
                assert not gpu.warm(gpu.renderers[1],plan,None)
                pixel=gpu.execute(plan,d,src,bg,dst,0,1)
                assert pixel==oracle(d,src,bg,dst)
                if i==12:
                    gpu.mode=2
                    for n in range(16):
                        d.width=34 if n<9 else 21
                        if n in (6,14):
                            assert not gpu.warm(gpu.renderers[2],plan,c.byref(d))
                        assert gpu.execute(plan,d,src,bg,dst,0,1)==oracle(d,src,bg,dst)
            finally:
                lib.ag_image_drop(plan)
        if args.tile:
            gpu.mode=0
            tile=args.tile.read_bytes()
            assert not gpu.tile(gpu.renderers[0],tile,len(tile))
            for i,mask in enumerate((128,129,160,192,225)):
                d,src,bg,dst=fixture(4217,i)
                d.ops=mask
                if i%2: d.x,d.y,d.width,d.height=2,4,17,13
                if i==2: d.width=d.height=1
                plan=P()
                assert not lib.ag_image_compile(c.byref(d),1,0,c.byref(plan))
                try:
                    assert gpu.execute(plan,d,src,bg,dst,0,1)==oracle(d,src,bg,dst)
                finally: lib.ag_image_drop(plan)
            assert gpu.report()[0]["tiled"]==5
            assert not gpu.tile(gpu.renderers[0],None,0)
        rows=gpu.report()
        assert not any(x["compile_failures"] for x in rows)
        assert rows[0]["generic"]==result["steps"] and not rows[0]["specialized"]
        assert rows[1]["specialized"]==13 and not rows[1]["generic"]
        assert rows[2]["specialized"]>=5 and rows[2]["generic"]>=4
        assert rows[2]["background"]==(2 if args.target=="metal" else 0)
        # Same width and operations, different scale guards. Reusing 2x on
        # the middle frame would return the wrong taps or a bounds fault.
        d,src,bg,dst=fixture(4217,12)
        gpu.mode=1
        for d.sw in (17,16,17):
            plan=P()
            assert not lib.ag_image_compile(c.byref(d),1,0,c.byref(plan))
            try:
                assert gpu.execute(plan,d,src,bg,dst,0,1)==oracle(d,src,bg,dst)
            finally: lib.ag_image_drop(plan)
        churn=retire_regions(lib,gpu) if args.target=="metal" else None
        print(json.dumps(dict(target=args.target,reference=result,variants=rows,churn=churn)))
    finally:
        gpu.close()

if __name__=="__main__":
    main()
