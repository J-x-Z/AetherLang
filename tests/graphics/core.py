"""Check independent lane lowering to hosted Core, C and LLVM."""
import argparse
import ctypes as ct
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from device_support import Runner, options

p = argparse.ArgumentParser(description=__doc__)
options(p)
args = p.parse_args()
t = Runner(args)
dc = args.devicec or t.out/"devicec"
if not args.devicec:
    t.run([args.compiler, "build", "src_aether/core/devicec.aeth", "--backend", "llvm", "-O2", "-o", dc])
source, dest = t.out/"kernel.aeth", t.out/"lowered.aeth"
dest.write_text("previous")
for body, msg in [
    ("barrier();", "workgroup"),
    ("let q:SharedU32=shared(); q[lane()]=i;", "shared storage"),
    ("let q:u32=broadcast(1);", "broadcast"),
    ("let q:f32=i as f32;", "u32 or bool"),
]:
    source.write_text("fn kernel(x:WriteU32){let i:u32=global_id();"+body+"}")
    t.run([dc, "core", source, dest], 1, msg)
    assert dest.read_text()=="previous"
source.write_text("""
const OFFSET:u32=167;
fn kernel(a:ReadU32,d:WriteU32) {
    let i:u32=global_id();
    if i<len(d) {
        let mut r:u32=0;
        let valid:bool=lane()<width();
        for j in 0..3 {
            if valid {r=r+udiv0(a[i],j);}
        }
        d[i]=(r^special_u32(2,2147483648))+group_id()+OFFSET+(1<<lane());
    }
}
""")
report=json.loads(t.run([dc,"core",source,dest]))
assert report["target"]==5 and report["buffers"]==2
u=ct.c_uint32
xs=(u*151)(*((i*1847361179)&0xffffffff for i in range(151)))
for backend in args.backends:
    obj,lib=t.out/(backend+".o"),t.out/(backend+".so")
    t.run([args.compiler,"build",dest,"--emit-obj","--backend",backend,"-O2","-o",obj])
    t.run([os.getenv("CC","clang"),"-shared",obj,"-o",lib])
    run=ct.CDLL(str(lib)).aether_map_v1
    run.argtypes=[ct.POINTER(ct.c_void_p),ct.POINTER(u),u,u,u]
    ys=(u*151)()
    buffers=(ct.c_void_p*2)(ct.addressof(xs),ct.addressof(ys))
    sizes=(u*2)(151,151)
    assert run(buffers,sizes,2,4,153)==0
    assert not any(ys[:4])
    for i,x in enumerate(xs):
        if i>=4:
            expected=((x+x//2)^0x80000000)+i//64+167+(1<<(i&31))
            assert ys[i]==expected&0xffffffff,(backend,i,x,ys[i],expected)
    assert run(buffers,sizes,1,0,1)==1
    assert run(buffers,sizes,2,4294967295,1)==1
    assert run(None,sizes,2,0,1)==1
    sizes[0]-=1
    assert run(buffers,sizes,2,0,151)==5
    print(backend,"map: all 147 results and error cases passed")
