#!/usr/bin/env python3
"""Validate standalone Surface plans and optionally borrow a real macOS Metal command buffer."""
import csv
import hashlib
import json
import os
from pathlib import Path
import platform
import sys

TESTS=Path(__file__).resolve().parent
sys.path.insert(0,str(TESTS.parent/"systems"))
from support import Check, ROOT, options


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def library(t, unit, backend):
    obj=t.library(unit,unit,backend)
    if t.sdk:
        return obj
    archive=t.out/f"libaether_{unit}-{backend}.a"
    t.run(os.environ.get("AR","ar"),"rcs",archive,obj,env={"ZERO_AR_DATE":"1"})
    return archive


def exports(t, plan):
    lines=t.run(os.environ.get("NM","nm"),"-g",plan).splitlines()
    defined={x[-1].lstrip("_") for line in lines if len(x:=line.split())>=3 and x[-2]=="T"}
    expected={"asurf_plan_"+name for name in ("abi","new","drop","stage","check","unstage","abort","ack")}
    assert defined==expected,defined
    return sorted(defined)


def percentiles(values):
    samples=sorted(values)
    return {f"p{p}":samples[(p*len(samples)-1)//100] for p in (50,95,99)}


def summarize(path,rounds):
    with path.open() as f:
        rows=list(csv.DictReader(f))
    assert len(rows)==12*(rounds+6)
    names={"xrgb","twice","fractional","down"}|{f"transform{i}" for i in range(8)}
    assert {r["scene"] for r in rows}==names
    summary=dict(checked_pixels=0,draw_pixels=0,borrowed_commands=0,skipped=0,
                 callbacks=len(rows),releases=0,specialized=0,pointwise=0,draws=0)
    for name in names:
        scene=[r for r in rows if r["scene"]==name]
        assert [int(r["frame"]) for r in scene]==list(range(rounds+6))
        for i,r in enumerate(scene):
            area=int(r["width"])*int(r["height"])
            n=int(r["pixels"])
            assert int(r["released"])==(i!=0)
            if i:
                summary["checked_pixels"]+=area
            if i in (0,3):
                assert not n and not int(r["draws"]) and not int(r["paired_wall_ns"])
                assert int(r["action"])==(4 if not i else 2)
                summary["skipped"]+=1
            else:
                assert int(r["draws"]) in (1,2) and int(r["paired_wall_ns"])>0
                assert n==area if i in (1,5) else 0<n<area
                summary["borrowed_commands"]+=1
            summary["draw_pixels"]+=n
            for key in ("specialized","pointwise","draws"):
                summary[key]+=int(r[key])
            summary["releases"]+=int(r["released"])
    # Exclude cold setup, epoch reset and idle frames from the hot partial sample.
    hot=[r for r in rows if int(r["frame"])>=6]
    summary["hot_frames"]=len(hot)
    summary["hot_ns"]={key:percentiles(int(r[key]) for r in hot)
                       for key in ("plan_ns","encode_ns","full_encode_ns","paired_wall_ns","paired_gpu_ns")}
    summary["per_scene"]={name:dict(encode_ns=percentiles(int(r["encode_ns"]) for r in hot if r["scene"]==name),
                                selected_pixels=sum(int(r["pixels"]) for r in hot if r["scene"]==name))
                       for name in sorted(names)}
    return summary


def metal(t, kit, backend, plan, surface, rounds):
    sys.path.insert(0,str(TESTS.parent/"graphics"))
    from sdk_manifest import verify_sdk
    verify_sdk(kit,"metal")
    graphics=kit/"lib/libaether_graphics.a"
    shader=kit/"kernels/gfx_present.metal"
    binary=t.out/"offscreen"
    csv_file=t.out/"metal.csv"
    include=t.sdk/"include" if t.sdk else ROOT/"runtime/surface"
    flags=["-Wall","-Wextra","-Werror","-O2","-I",include,"-I",kit/"include"]
    smoke=t.out/"headers.cpp"
    smoke.write_text('#include "asurface_plan_graphics.h"\n')
    t.run(os.environ.get("CXX","clang++"),"-std=c++17",*flags,"-fsyntax-only",smoke)
    t.run(t.cc[0],"-std=c11","-fobjc-arc","-fblocks",*flags,TESTS/"plan_metal.m",
          plan,surface,graphics,"-framework","Metal","-framework","Foundation",
          "-framework","IOSurface","-o",binary)
    info=json.loads(t.run(binary,shader,csv_file,rounds,timeout=180))
    assert info["scenes"]==12 and info["in_flight"]==0 and info["frames_per_scene"]==rounds+6
    return dict(backend=backend,**info,**summarize(csv_file,rounds),
                shader_sha256=sha(shader),graphics_sha256=sha(graphics),csv_sha256=sha(csv_file))


def main():
    parser=options(__doc__)
    parser.add_argument("--graphics-sdk",type=Path,help="run borrowed Metal checks with this Graphics SDK")
    parser.add_argument("--rounds",type=int,default=6,help="additional partial frames per scene (1..64)")
    args=parser.parse_args()
    if not 1<=args.rounds<=64:
        parser.error("--rounds must be in [1,64]")
    if args.graphics_sdk and sys.platform!="darwin":
        parser.error("--graphics-sdk requires macOS and Metal")
    kit=args.graphics_sdk.resolve(strict=True) if args.graphics_sdk else None
    if kit and (kit==args.work_dir.resolve() or kit in args.work_dir.resolve().parents):
        parser.error("work directory must be outside both SDKs")
    t=Check(args)
    report=dict(host=platform.platform(),cc=t.run(t.cc[0],"--version").splitlines()[0],
                backends={},metal="not requested")
    if t.sdk:
        example=t.sdk/"examples/plan.c"
        if not example.is_file():
            example=t.sdk/"examples/surface/plan.c"
    else:
        t.cc+=["-I",ROOT/"runtime/surface"]
        report.update(compiler=t.run(t.compiler,"--version").strip(),compiler_sha256=sha(t.compiler))
        example=ROOT/"examples/surface/plan.c"
    minos="MACOSX_DEPLOYMENT_TARGET"
    if sys.platform=="darwin":
        t.env.setdefault(minos,"12.0")
    for backend in t.backends:
        plan=library(t,"surface_plan",backend)
        surface=library(t,"surface",backend)
        names=exports(t,plan)
        test=t.out/(backend+"-test")
        client=t.out/(backend+"-client")
        t.run(*t.cc,TESTS/"plan.c",plan,surface,"-o",test)
        checks=json.loads(t.run(test))["checks"]
        t.run(*t.cc,example,plan,surface,"-o",client)
        sample=t.run(client).strip()
        assert sample=="pixels=130 callbacks=3 releases=3"
        report["backends"][backend]=dict(checks=checks,sample=sample,plan_sha256=sha(plan),
                                         surface_sha256=sha(surface),exports=names)
    if kit:
        # The companion graphics kit may require a newer OS than the pure plans.
        if minos not in os.environ:
            t.env.pop(minos,None)
        report["metal"]=metal(t,kit,backend,plan,surface,args.rounds)
    t.save("plan",report)


if __name__=="__main__":
    main()
