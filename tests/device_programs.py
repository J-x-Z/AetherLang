#!/usr/bin/env python3
"""Cross-check generated device kernels, invalid programs and resource lifetimes."""
import argparse
import ctypes as c
import json
from pathlib import Path
from device_support import ROOT, Tools, options

p = argparse.ArgumentParser(description=__doc__)
options(p)
p.add_argument("--jxz", type=Path)
args = p.parse_args()
t = Tools(args)
if args.device == "vulkan" and not args.provider:
    # The native provider build already requires a matching SDK and glslc.
    probe = t.out / "vulkan-discovery"
    t.run(["glslc", "--target-env=vulkan1.0", "-O", "-mfmt=c", ROOT / "runtime/vulkan/gemm.comp",
           "-o", t.out / "gemm_spv.h"])
    t.run([t.cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", t.out,
           ROOT / "tests/regressions/compute/vulkan_discovery.c", *t.vulkan_link, "-o", probe])
    t.run([probe], extra_env={"AETHER_VK_VENDOR": "5143"})
bad = t.out / "bad.aeth"
for expr, message in [
    ("barrier();", None),
    ("if lane()==1 { barrier(); }", "uniform"),
    ("if lane()==0 { let r:u32=broadcast(1); }", "uniform"),
    ("while true { a[0]=1; }", "bounded"),
    ("for i in 0..65537 { a[0]=1; }", "bounded"),
    ("for i in 0..64 { if lane()==1 {break;} barrier(); }", "uniform"),
    ("b[0]=1;", "read-only"),
    ("let p:*u32=&a[0];", "unsupported device local"),
    ("a[0]=2.0;", "type mismatch"),
    ("a[0]=1<<32;", "shift"),
    ("a[0]=a[0]/0;", "divisor"),
    ("a[0]=special_u32(32,0);", "literal slot"),
    ("a[0]=special_u32(0,b[0]);", "literal slot"),
    ("a[0]=special_u32(1,7)+special_u32(1,8);", "conflicting defaults"),
    ("a[0]=udiv0(1,2.0);", "u32 operands"),
    ("if udiv0(lane(),1)==0 {barrier();}", "uniform"),
    ("a[0]=special_u32(31,9)+special_u32(31,9);", None),
    ("atomic_add(a,0,1);", "AtomicU32"),
    ("let p:SharedU32=shared(); p[64]=1;", "outside"),
    ("let p:SharedU32=shared(); p[lane()]=1;", None),
    ("let shared:u32=1;", "keyword"),
    ("kernel(a,b);", "recursion"),
    ("malloc(4);", "allocation"),
    ("let p:u32=a;", "cannot be copied"),
    ("let p:u32=0; p=1;", "mutable"),
]:
    bad.write_text("fn kernel(a:WriteU32,b:ReadU32) {\n" + expr + "\n}\n")
    msg = t.run([t.devicec, "metal", bad, t.out/"invalid.metal"], 1 if message else 0, message)
    if message:
        assert f"{bad}:2:" in msg, msg

U, F = c.c_uint32, c.c_float
for name, ty, buffers, groups, expected in [
    ("add", F, [[*range(129)], [*range(129)], [0]*129], 3, [2*i for i in range(129)]),
    ("special", F, [[*range(129)], [*range(129)], [0]*129], 3, [2*i for i in range(129)]),
    ("pair", F, [[1,0,0,0], [0,0,0,-1,0,1,0,0]], 1, [0,0,0,1]),
    ("reduce", U, [[*range(129)], [0]], 3, [128]),
]:
    source = Path("tests/regressions/device/special.aeth" if name=="special" else f"examples/device/{name}.aeth")
    path, info = t.kernel(source, "cpu")
    arrays = [(ty*len(a))(*a) for a in buffers]
    n = len(arrays)
    run = c.CDLL(str(path)).aether_device_reference_v1
    run.argtypes = [c.POINTER(c.c_void_p), c.POINTER(U), U, U, U]
    params = (c.c_void_p*n)(*map(c.addressof, arrays))
    sizes = (U*n)(*map(len,arrays))
    assert run(params, sizes, n, info["layout"], groups) == 0
    assert list(arrays[0 if name=="pair" else -1]) == expected
    if name == "pair":
        sizes[1] -= 1
        assert run(params, sizes, n, info["layout"], groups) == 5
    if args.spirv and args.device != "vulkan":
        t.kernel(source, "vulkan")
    if args.device:
        binary, current = t.kernel(source)
        if name == "pair":
            guard, _ = t.kernel("tests/regressions/device/last_lane.aeth")
        for backend in args.backends:
            exe = t.out / f"dispatch-{backend}"
            if name == "add":
                t.build("tests/regressions/device/dispatch.aeth",exe,backend)
            print(t.run([exe,t.provider,binary,args.device,"add" if name=="special" else name]).strip())
            if name == "pair":
                t.run([exe,t.provider,guard,args.device,"pair"],needle="Y|0>")
                for image in [binary,guard]:
                    t.run([exe,t.provider,image,args.device,"bounds"],needle="fault quarantined retained=0")
            if name == "add":
                print(t.run([exe,t.provider,binary,args.device,"readback"],needle="retained=0").strip())
                broken = t.out/"broken.adk"
                data = bytearray(binary.read_bytes())
                data[-1] ^= 1
                broken.write_bytes(data)
                t.run([exe,t.provider,broken,args.device,name],30)
                incompatible,_ = t.kernel(source,suffix="-foreign",device_id=0xffffffffffffffff)
                t.run([exe,t.provider,incompatible,args.device,name],32)
                t.run([exe,t.provider,binary,"vulkan" if args.device=="metal" else "metal",name],32)

src = t.out / "cache input.aeth"
src.write_bytes((ROOT/"examples/device/add.aeth").read_bytes())
artifact, initial = t.kernel(src,"metal")
_, hit = t.kernel(src,"metal")
assert hit["cache_hit"] and initial["cache_key"]==hit["cache_key"]
src.write_text(src.read_text().replace("a[i] + b[i]", "a[i] - b[i]"))
_, changed = t.kernel(src,"metal")
assert changed["cache_key"]!=initial["cache_key"] and changed["sha256"]!=initial["sha256"]
_, bound = t.kernel(src,"metal",device_id=1)
assert bound["cache_key"]!=changed["cache_key"]
if args.jxz:
    built = t.run([args.jxz.resolve(),"device",src,"--target","metal","-o",artifact],
                  extra_env={"AETHER_DEVICE_BUILD":str(t.driver),"AETHER_DEVICEC":str(t.devicec)})
    assert json.loads(built)["sha256"] == changed["sha256"]
print(f"{len(t.records)} device toolchain checks, execution={args.device or 'CPU reference'}")
