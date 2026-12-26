#!/usr/bin/env python3
"""Compare all word-byte permutations on both operands, plus non-permutations."""
import argparse
import ctypes as ct
import itertools
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk",type=Path,required=True)
    parser.add_argument("--work-dir",type=Path,required=True)
    a=parser.parse_args()
    if not __debug__: parser.error("use a non-optimized interpreter")
    out=a.work_dir.resolve()
    out.mkdir(parents=True,exist_ok=False)
    kit=a.sdk.resolve(strict=True)
    tools=kit/"bin"
    def run(*cmd):
        return subprocess.run(cmd,cwd=out,check=True,capture_output=True,env=dict(os.environ,TMPDIR=str(out)),
                              timeout=90,text=True).stdout

    lines=[]
    cases={}
    for key in "xy":
        for perm in [*itertools.permutations(range(4)),(1,1,1,1)]:
            name=key+"".join(map(str,perm))
            cases[name]=(key,perm)
            parts=[f"((({key} >> {8*k}) & 255) << {8*i})" for i,k in enumerate(perm)]
            # Two equivalent assemblies of disjoint fields.
            lines.append(f"pub fn {name}(x:u32,y:u32)->u32 {{"+(" | " if key=="x" else " ^ ").join(parts)+"}")
    negative={
        "lost":("x & 4294967294",lambda x,y:x&~1),
        "forced":("x | 16",lambda x,y:x|16),
        "other":("(x & 4294967040) | (y & 255)",lambda x,y:(x&~255)|(y&255)),
        "not_byte":("(x << 1) | (x >> 31)",lambda x,y:(x<<1)|(x>>31)),
        "unknown":("(x + y) ^ (x * y)",lambda x,y:(x+y)^(x*y)),
        "flip":("x ^ 8",lambda x,y:x^8),
        "almost":("((x & 254) << 16) | ((x >> 16) & 255) | (x & 4278255360)",
                  lambda x,y:((x&254)<<16)|((x>>16)&255)|(x&4278255360)),
    }
    for name,(expr,_) in negative.items():
        lines.append(f"pub fn {name}(x:u32,y:u32)->u32 {{ {expr} }}")
    src=out/"words.aeth"
    src.write_text("\n".join(lines)+"\n")
    checked=out/"checked.json"
    checked.write_text(run(tools/"aethc-native","proof-ir",src,"--backend","llvm","-O0","--sysroot",kit))
    system="darwin" if sys.platform=="darwin" else "linux"
    corpus={}
    for j,name in enumerate([*cases,*negative]):
        ir=out/(name+".ll")
        lanes=(2,4,8,16)[j%4]
        run(tools/"aether-codegen","emit","llvm",checked,ir,"p_"+name,str(lanes),system,"original",name)
        code=ir.read_text()
        assert code.count("shufflevector")==2*(name in cases),name
        if name in cases:
            perm=cases[name][1]
            # Both masks must reference the first operand only. Check the
            # opposite DataLayout against memory-order indices independently.
            for flip in (0,3):
                row=next(s for s in code.splitlines() if f"%order{flip} = " in s)
                actual=list(map(int,re.findall(r"i32 (\d+)",row)))
                order=perm if flip==0 else tuple(3-i for i in reversed(perm))
                assert actual==[4*g+i for g in range(lanes) for i in order],row
        corpus[name]=code
    (out/"all.ll").write_text("\n".join(corpus.values()))
    run(tools/"aether-ir","verify","all.ll")
    rng=random.Random(1125)
    values=[[rng.getrandbits(32) for i in range(135)] for k in range(2)]
    values[0][:32]=[1<<i for i in range(32)]
    values[1][:32]=list(reversed(values[0][:32]))
    def words(v): return b"".join((x&0xffffffff).to_bytes(4,sys.byteorder) for x in v)
    x,y=map(words,values)
    counts={}
    for level in (0,2,3):
        dst=out/("group"+str(level)+(".dylib" if system=="darwin" else ".so"))
        run(tools/"aether-cc","-O"+str(level),"-fPIC","-dynamiclib" if system=="darwin" else "-shared",
            "all.ll","-o",dst)
        lib=ct.CDLL(str(dst))
        runs=0
        for name in corpus:
            kernel=getattr(lib,"p_"+name)
            kernel.argtypes=[ct.c_void_p]*3+[ct.c_uint64]
            kernel.restype=None
            if name in cases:
                key,perm=cases[name]
                src=values[0 if key=="x" else 1]
                expected=words(sum(((value>>(8*j))&255)<<(8*i) for i,j in enumerate(perm))
                               for value in src)
            else:
                expected=words(negative[name][1](a,b) for a,b in zip(*values))
            kernel(None,None,None,0)
            for n in [*range(1,19),31,32,33,63,64,65,135]:
                for offset,d in ((0,2),(1,2),(2,0),(3,1)):
                    buffers=[ct.create_string_buffer(len(x)+80) for _ in range(3)]
                    starts=[16+offset*(i+1) for i in range(3)]
                    p=[ct.addressof(buf)+k for k,buf in zip(starts,buffers)]
                    for b in buffers: ct.memset(ct.addressof(b),171,len(b))
                    ct.memmove(p[0],x,len(x))
                    ct.memmove(p[1],y,len(y))
                    before=[b.raw for b in buffers]
                    kernel(p[0],p[1],p[d],n)
                    k=starts[d]
                    before[d]=before[d][:k]+expected[:4*n]+before[d][k+4*n:]
                    assert [b.raw for b in buffers]==before,(level,name,n,offset,d)
                    runs+=1
        counts[level]=runs
    stats=dict(permutations=len(cases)-2,splats=2,negative=len(negative),runs=counts,
               native_endianness=sys.byteorder,verified_masks=["little","big"])
    (out/"permutation.json").write_text(json.dumps(stats,indent=2)+"\n")
    print(stats)


if __name__=="__main__":
    main()
