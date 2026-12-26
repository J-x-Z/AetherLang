#!/usr/bin/env python3
"""Compile the constrained HLSL frontend, check command lowering, optionally run real GPUs."""
import argparse
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
EXAMPLE = ROOT / "examples/systems/dx"
EXTRA = HERE / "dx_extra.hlsl"
FIELDS = "device trial specialized optimized commands logical_submits physical_submits dispatches wall_ns gpu_ns checksum".split()


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def fallback_tests(run, tool, work, mix):
    src = mix.read_text()
    # No output should be replaced when a shader must remain on its original backend.
    bad = [
        ("64, 1, 1", "32, 2, 1"), ("register(b0)", "register(b1)"),
        ("register(t0)", "register(t1)"), ("register(u0)", "register(u1)"),
        ("uint count;", "float count;"), ("tid.x", "tid.y"),
        ("SV_DispatchThreadID", "SV_GroupIndex"), ("i < count", "i <= count"),
        ("i < count", "i < gain"), ("foreground[i]", "foreground[i+1]"),
        ("foreground[i]", "result[i]"), ("result[i] =", "result[0] ="),
        ("uint value", "uint tid"), ("^ background", "^ unknown"),
        (">> shift", ">> 32u"), (">> shift", ">> gain"),
        ("* gain", "/ 0u"), ("* gain", "/ bias"),
        ("* gain", "* 4294967296u"), ("* gain", "* 017u"),
        ("* gain", "* (0 - 1)"), ("* gain", "* " + "(" * 36 + "1" + ")" * 36),
        ("uint gain;", "uint gain[2];"), ("uint gain;", "uint " + "c" * 64 + ";"),
        ("cbuffer", "#include <dummy>\ncbuffer"), ("// Linear", "// \\\n Linear"),
        ("// Linear", "// \x00Linear"), ("// Linear", "/* Linear"),
    ]
    data = [(src.replace(a, b).encode(), []) for a, b in bad]
    assert all(a in src for a, _ in bad)
    data += [(src.encode(), ["--specialize", f, "1"]) for f in ("count", "missing")]
    blob = b"DXBC" + bytes(16) + struct.pack("<IIII", 1, 44, 1, 36) + b"DXIL" + bytes(4)
    containers = [(b"DXBC", "malformed-DXBC"), (blob, "DXIL"),
                  (blob[:-8]+b"SHEX"+bytes(4), "DXBC"), (b"DXIL", "DXIL"),
                  (blob[:32]+bytes([255])*4+blob[36:], "malformed-DXBC")]
    data += [(v, []) for v, _ in containers]
    source, output = work / "unsupported.in", work / "preserve.out"
    output.write_bytes(b"keep")
    for i, (v, flags) in enumerate(data):
        source.write_bytes(v)
        result = json.loads(run(tool, "metal", source, output, *flags, status=3))
        assert result["status"] == "fallback" and result["backend"] == "original"
        if i >= len(data) - len(containers):
            assert result["kind"] == containers[i-len(data)][1]
        assert output.read_bytes() == b"keep" and source.read_bytes() == v
    source.write_text(src)
    run(tool, "metal", source, source, status=1)
    assert source.read_text() == src
    return len(data)


def gpu_summary(rows, trials):
    results = []
    for spec in (0, 1):
        for opt in (0, 1):
            group = [r for r in rows if (r["specialized"], r["optimized"]) == (spec, opt)]
            assert [r["trial"] for r in group] == list(range(trials))
            data = dict(specialized=spec, optimized=opt, physical_submits=group[0]["physical_submits"])
            for field in ("wall_ns", "gpu_ns"):
                values = sorted(r[field] for r in group if r[field] > 0)
                data[field+"_n"] = len(values)
                for p in (50, 95, 99):
                    data[f"{field}_p{p}"] = values[(p*len(values)-1)//100] if values else None
            results.append(data)
    return results


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler", default=os.environ.get("AETHC", "aethc-native"))
    p.add_argument("--cc", default=os.environ.get("CC", "clang"))
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--graphics-sdk", "--sdk", type=Path)
    p.add_argument("--systems-sdk",type=Path,help="exercise the packaged DirectX translator and archive")
    p.add_argument("--hardware", choices=["none", "metal", "vulkan", "both"], default="none")
    p.add_argument("--vk-include", "--vulkan-include", type=Path, default=Path("/opt/homebrew/include") if sys.platform=="darwin" else None)
    p.add_argument("--quick", action="store_true")
    a = p.parse_args()
    systems=a.systems_sdk.resolve(strict=True) if a.systems_sdk else None
    example=systems/"examples/dx" if systems else EXAMPLE
    mix,clamp=example/"mix.hlsl",example/"clamp.hlsl"
    programs=[("mix",mix,[]),("spec",mix,["--specialize","gain","3"]),("clamp",clamp,[]),("extra",EXTRA,[])]
    if not __debug__:
        p.error("checks require assertions")
    shaderc, validator = shutil.which("glslc"), shutil.which("spirv-val")
    if a.hardware != "none" and not a.graphics_sdk:
        p.error("--hardware requires --graphics-sdk")
    if a.hardware in ("vulkan", "both") and not shaderc:
        p.error("Vulkan requires glslc")
    out = a.work_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        p.error("use an empty work directory")
    env = dict(os.environ, TMPDIR=str(out))
    trials = 2 if a.quick else 31
    report = dict(commands=[], backends={}, hardware={}, hlsl_validation={}, trials=trials,
                  spirv_val=bool(validator), count=65543, warmups=1,
                  timing="resident four-dispatch plan; expand/encode/submit/wait; nearest rank; zero GPU samples omitted")
    def run(*args, status=0, diagnostics=None):
        report["commands"].append(list(map(str,args)))
        r = subprocess.run(args, env=env, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           text=True, timeout=120)
        if r.returncode != status:
            raise RuntimeError((args, r.returncode, r.stdout[-500:], r.stderr[-1200:]))
        if diagnostics is not None:
            diagnostics.write_text(r.stderr)
        return r.stdout.strip()

    compiler = shutil.which(a.compiler)
    if not compiler:
        p.error("missing compiler")
    report["compiler"] = run(compiler, "--version")
    report["compiler_sha256"] = sha(Path(compiler))
    sdk = a.graphics_sdk.resolve() if a.graphics_sdk else None
    if sdk:
        report["graphics_sdk"] = sha(sdk/"sdk.json")
    cc = [a.cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2",
          "-I", systems/"include" if systems else ROOT/"runtime/systems", "-I", example]
    if shaderc:
        report["glslc"] = run(shaderc, "--version")
        for path in (mix,clamp,EXTRA):
            # Compile the original HLSL independently. These bindings use a
            # normal uniform buffer and are not submitted through the AG ABI.
            result = out / (path.stem+".reference.spv")
            run(shaderc, "-x", "hlsl", "-fshader-stage=compute", "-fentry-point=main",
                "--target-env=vulkan1.0", "-O", "-fresource-set-binding",
                "b0","0","0","t0","0","1","t1","0","2","u0","0","3",path,"-o",result)
            report["hlsl_validation"][path.name] = sha(result)
    reference = None
    for backend in (("sdk",) if systems else ("llvm","c")):
        work = out/backend
        work.mkdir()
        flags = ["--sysroot", ROOT, "--backend", "llvm" if systems else backend, "-O2"]
        if systems:
            tool,obj=systems/"bin/aether-dx",systems/"lib/libaether_dx.a"
            report["systems_sdk"]=sha(systems/"sdk.json")
        else:
            tool, obj = work/"aether-dx", work/"sys_dx.o"
            run(compiler, "build", ROOT/"tools/dx/main.aeth", *flags, "-I", ROOT/"src_aether/core", "-o", tool)
            run(compiler, "build", ROOT/"stdlib/sys_dx.aeth", *flags, "--emit-obj", "-o", obj)
        run(*cc, HERE/"dx_commands.c", obj, "-o", work/"states")
        checks = dict(commands=run(work/"states"), fallbacks=fallback_tests(run, tool, work,mix), programs={})
        for i,(name,src,special) in enumerate(programs):
            meta = json.loads(run(tool,"check",src,*special))
            assert meta["group"]==[64,1,1] and meta["layout"]==17203
            assert meta["specialized_word"]==(1 if i==1 else -1)
            if i<2:
                assert meta["folded"]==2 and meta["b0"]==["count","gain","bias","mask"]
            outputs = {}
            for mode,extension in (("kernel","kernel.aeth"),("core","aeth"),("vulkan","comp"),("metal","metal")):
                target=work/(name+"."+extension)
                run(tool,mode,src,target,*special)
                outputs[mode]=sha(target)
                if sdk and mode!="kernel":
                    independent=work/"devicec.out"
                    run(sdk/"bin/devicec",mode,work/(name+".kernel.aeth"),independent)
                    assert independent.read_bytes()==target.read_bytes(),(backend,name,mode)
            run(compiler,"build",work/(name+".aeth"),*flags,"--emit-obj","-o",work/"map.o")
            run(*cc,HERE/"dx_map.c",work/"map.o","-o",work/"test-map")
            result=run(work/"test-map",str(i))
            if shaderc:
                args=[shaderc,"-fshader-stage=compute","--target-env=vulkan1.0",work/(name+".comp")]
                spv=work/(name+".spv")
                run(*args,"-O","-o",spv)
                run(*args,"-O","-S","-o",work/(name+".spvasm"))
                asm=(work/(name+".spvasm")).read_text()
                assert "LocalSize 64 1 1" in asm and ("SpecId 0" in asm)==(i==1)
                if validator:
                    run(validator,"--target-env","vulkan1.0",spv)
                outputs["spv"]=sha(spv)
            checks["programs"][name]=dict(meta=meta,outputs=outputs,cpu=result)
        if reference is not None:
            assert reference==checks, "C and LLVM results differ"
        reference=checks
        report["backends"][backend]=checks
        print(backend,checks["commands"],"fallbacks",checks["fallbacks"],flush=True)
    # The shader sources and SPIR-V are byte-identical across the two tools.
    # Execute one copy of the pair on each selected physical backend.
    work=out/("sdk" if systems else "llvm")
    samples=[]
    digests={}
    for device,ext in (("metal","metal"),("vulkan","spv")):
        if a.hardware not in (device,"both"):
            continue
        binary=out/("run-"+device)
        extra=["-I",a.vk_include] if device=="vulkan" and a.vk_include else []
        if device=="metal":
            extra=["-DDX_COMPARE_DRAIN"]
        runtime=systems/"lib/libaether_dx.a" if systems else work/"sys_dx.o"
        run(*cc,"-DDX_"+device.upper(),"-I",sdk/"include",*extra,example/"run.c",runtime,
            "-L",sdk/"lib","-laether_graphics","-Wl,-rpath,"+str(sdk/"lib"),"-o",binary)
        log=out/(device+".log")
        text=run(binary,*(work/(n+"."+ext) for n in ("mix","spec","clamp")),str(trials),diagnostics=log)
        lines=log.read_text().splitlines()
        # Older packaged examples predate the encoding marker and always drain.
        markers=[s.split("|",1)[1] for s in lines if s.startswith("metal-encoding|")]
        assert not markers or (device=="metal" and markers in (["drain"],["segmented"]))
        encoding=markers[0] if markers else "drain"
        rows,drains=[],[]
        for values in csv.reader(io.StringIO(text)):
            assert len(values)==len(FIELDS)
            row={k:v if k in ("device","checksum") else int(v) for k,v in zip(FIELDS,values)}
            paired=row["device"]=="metal-drain"
            assert (paired and encoding=="segmented") or row["device"]==device
            assert row["dispatches"]==4 and row["wall_ns"]>0 and row["gpu_ns"]>=0
            opt=row["optimized"]
            assert opt in (0,1) and row["specialized"] in (0,1)
            assert row["logical_submits"]==(1 if opt else 3) and row["commands"]==(11 if opt else 13)
            drain=paired or (device=="metal" and encoding=="drain")
            assert row["physical_submits"]==(4 if drain else row["logical_submits"])
            assert digests.setdefault(row["trial"],row["checksum"])==row["checksum"]
            (drains if paired else rows).append(row)
        assert len(rows)==4*trials
        samples.extend(rows)
        info,=[s for s in lines if s.startswith(device+"|")]
        _,gpu,build,pipelines,hits,plans=info.split("|")
        report["hardware"][device]=dict(gpu=gpu,prepare_ns=int(build),pipeline_builds=int(pipelines),
            pipeline_hits=int(hits),plan_hits=int(plans),summary=gpu_summary(rows,trials))
        if device=="metal":
            report["hardware"][device]["encoding"]=encoding
        if encoding=="segmented":
            assert len(drains)==len(rows)
            report["hardware"][device]["drain_summary"]=gpu_summary(drains,trials)
            with (out/"metal-drain.csv").open("w",newline="") as f:
                writer=csv.DictWriter(f,fieldnames=FIELDS)
                writer.writeheader()
                writer.writerows(drains)
            probe=out/"metal-barrier"
            run(*cc,"-fobjc-arc","-I",sdk/"include",HERE.parent/"graphics/metal_barrier.m",
                "-L",sdk/"lib","-laether_graphics","-Wl,-rpath,"+str(sdk/"lib"),
                "-framework","Metal","-framework","Foundation","-framework","IOSurface","-o",probe)
            report["hardware"][device]["barrier_checks"]=run(probe,sdk/"kernels/example.metal")
            print("metal-drain",gpu,len(drains),"verified controls",flush=True)
        print(device,gpu,len(rows),"verified plans",flush=True)
    if samples:
        with (out/"samples.csv").open("w",newline="") as f:
            writer=csv.DictWriter(f,fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(samples)
    (out/"dx.json").write_text(json.dumps(report,indent=2)+"\n")


if __name__=="__main__":
    main()
