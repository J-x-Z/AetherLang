"""Real RY/CX batch tests. The default needs no GPU, provider or Python packages."""
import argparse
import ctypes as c
import json
import math
import os
from pathlib import Path
import platform
import re
import statistics
import sys

from measure import checksum

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from device_support import ROOT, Tools, options

SRC = ROOT / "tests/hetero04"
LAYOUT = 0x422213
TOL = 2e-5
WARMUPS = 1
SAMPLES = 6


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def analytic(image,layout):
    u=c.c_uint32
    f=c.c_float
    run=c.CDLL(str(image)).aether_device_reference_v1
    run.argtypes=[c.POINTER(c.c_void_p),c.POINTER(u),u,u,u]
    run.restype=c.c_int
    # RY(theta)^2 on wire 6, CX 6->0, RY(-phi) RY(chi) on wire 2.
    ops=[64,0,0,0,64,0,0,0,1,64,0,0,4,0,1,1,4,0,2,0]
    params=[]
    expected=[]
    for i,(t,p,x) in enumerate(((0.3,-0.7,1.1),(-0.65,0.25,0.375))):
        for angle in (t,p,x):
            params.extend([math.cos(angle/2),math.sin(angle/2)])
        params.extend([1.,0.,-0.75,0.,0.,0.,0.5])
        z=math.cos(2*t)
        expected.extend([z,1.,math.cos(x-p),1.,1.,1.,z,1.,-3*math.sin(2*t),-0.75*math.sin(x-p),0.75*math.sin(x-p)])
    args=[(u*26)(128,7,3,5,1,85,*ops),(f*26)(*params),(f*256)(),(f*256)(),(f*22)(),(u*2)()]
    ptrs=(c.c_void_p*6)(*map(c.addressof,args))
    sizes=(u*6)(*map(len,args))
    require(run(ptrs,sizes,6,layout,2)==0, "CPU workgroup")
    require(list(args[-1])==[85,84], "incomplete rows")
    values=list(args[4])
    err=max(abs(a-b) for a,b in zip(values,expected))
    require(all(math.isfinite(x) for x in values) and err<2e-6,(expected,values))
    sizes[4]-=1
    require(run(ptrs,sizes,6,layout,2)==5, "output bounds")
    return dict(actual=values,expected=expected,max_abs=err,bounds_fault=5)



def metrics(raw, backend):
    def fields(line):
        return {k: int(v) if v.isdigit() else float(v)
                for k, v in re.findall(r"(\w+)=([\d.+eE-]+)(?: |$)",line)}
    lines = raw.splitlines()
    opened = fields(lines[0])
    require(opened["layout"] == LAYOUT and opened["backend"] == backend, opened)
    report = dict(open=opened, device=lines[0].split("device=")[1], cases=[])
    samples = []
    for line in lines[1:]:
        v = fields(line)
        if line.startswith("case "):
            case = dict(v, trials=[])
            report["cases"].append(case)
            q, r, p, g = v["q"], v["rows"], v["params"], v["gates"]
            words = 6+4*g
            inp = r*(2*p+v["vjp"]*q)
            out = r*(q+1+v["vjp"]*p)
            state = r*(1<<q)
            raw_bytes = 4*(words+inp+state+(state if v["vjp"] else 1)+out+r)
            require(v["charged"]>=v["raw"]==raw_bytes and v["values"]==out and
                    v["initial_up"]==4*(words+r), v)
        elif line.startswith("trial "):
            require(v["iteration"] == len(case["trials"]), line)
            require(v["up"]==4*(inp+1) and v["down"]==4*(out+r) and v["passes"]==1 and
                    v["submits"]==v["syncs"]==1+v["transfers"], line)
            require(v["total_ns"] == v["pack_ns"]+v["submit_ns"]+v["wait_ns"]+v["read_ns"], line)
            require(all(0<=v[k]<=TOL for k in ("cpu32_error","z","norm","grad","rms")), line)
            samples.append(v)
            case["trials"].append(v)
        elif line.startswith("guards "):
            require(v == dict(rollback=1, staged=1, busy=1, stamp=1, norm=1, unchanged=1,
                              reset=1, injected_loss=1, retained=0), line)
            report["guards"] = v
        elif line.startswith("close "):
            require(v["completed"]==v["submissions"]==sum(t["submits"] for t in samples)+2
                    and v["failed"]==0, v)
            report["close"] = v
        else:
            raise AssertionError(line)
    cases = report["cases"]
    require(len(cases)==19 and "guards" in report and "close" in report, "incomplete matrix")
    require({v["q"] for v in cases}=={1,2,4,6,8,10,12}, "widths")
    for case in cases:
        require(len(case["trials"]) == WARMUPS+SAMPLES, case)
        timed = case["trials"][WARMUPS:]
        times = {k:statistics.median(t[k] for t in timed) for k in timed[0] if k.endswith("_ns")}
        case["medians"] = times
        case["cpu32_over_device"] = times["scalar_ns"]/times["total_ns"]
    report["maxima"] = {k:max(t[k] for t in samples) for k in ("cpu32_error","cross","z","norm","grad","rms")}
    report["checked_values"] = sum(c["values"]*len(c["trials"]) for c in cases)
    return report


def host(tools, report):
    source = SRC/"qlayer_cpu.aeth"
    image, info = tools.kernel(tools.sysroot/"runtime/device/qlayer.aeth", "cpu")
    require(info["layout"] == LAYOUT and info["shared"]==1 and info["lanes"]==64, info)
    report["workgroup"] = dict(analytic(image, LAYOUT), source=info["source"], image=checksum(image))
    if "clang" in tools.run([tools.cc,"--version"]).lower():
        tools.run([tools.cc,"-std=c11","-Werror=parentheses-equality","-I",tools.driver.parent,
                   "-fsyntax-only",image.with_suffix(".c")])
    report["host"] = []
    for backend in tools.args.backends:
        for opt in (0,2):
            exe = tools.out/f"rows-{backend}-O{opt}"
            tools.run([tools.compiler,"build",source,"--sysroot",tools.sysroot,"--backend",backend,
                       "-O"+str(opt),"-o",exe])
            answer = tools.run([exe],needle="guards=1")
            blocks = tools.out/f"blocks-{backend}-O{opt}"
            tools.run([tools.compiler,"build",ROOT/"tests/regressions/learning04/rows.aeth",
                       "--sysroot",tools.sysroot,"--backend",backend,"-O"+str(opt),"-o",blocks])
            check = tools.run([blocks],needle="broadcast stride empty ok")
            report["host"].append(dict(backend=backend,opt=opt,output=answer.strip(),
                                       row_derivatives=check.strip(),image=checksum(exe)))
        if tools.args.sanitize:
            src = tools.out/("batch.c" if backend=="c" else "batch.ll")
            tools.run([tools.compiler,"build",source,"--sysroot",tools.sysroot,"--backend",backend,
                       "-O0","--emit-"+backend,"-o",src])
            exe = tools.out/("instrumented-"+backend)
            tools.run([tools.cc,"-O2","-fsanitize=address,undefined","-fno-sanitize-recover=all",
                       src,"-lm","-o",exe])
            report["host"].append(dict(backend=backend,instrumented=True,output=tools.run([exe],needle="guards=1").strip()))


def device(tools, report):
    image = tools.quantum_kernel("qlayer")
    timing = tools.out/"timing.o"
    cmd = [tools.cc,"-std=c11","-O2","-DVQB_FAULT_TEST"]
    if tools.sysroot!=ROOT:
        cmd += ["-DAETHER_INSTALLED_LOADER","-I",tools.sysroot]
    tools.run([*cmd,"-c",SRC/"timing.c","-o",timing])
    link = ["--link-object",timing,*tools.link[2:]]
    if os.name=="nt":
        link += ["-l","psapi"]
    report["provider"] = checksum(tools.provider)
    report["kernel"] = checksum(image)
    report["runs"] = {}
    for backend in tools.args.backends:
        exe = tools.out/("qlayer-"+backend)
        tools.run([tools.compiler,"build",SRC/"qlayer.aeth","--sysroot",tools.sysroot,"--backend",backend,
                   "-O2",*link,"-o",exe])
        kind = 2 if tools.device=="metal" else 3
        text = tools.run([exe,tools.provider,image,kind],needle="injected_loss=1")
        entry = metrics(text,kind)
        report["runs"][backend] = dict(entry,program=checksum(exe))
        print(tools.device,backend,entry["device"],entry["checked_values"],entry["maxima"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    options(parser)
    parser.add_argument("--bin-dir",type=Path,help="use only the SDK tool, sysroot and packaged device image")
    parser.add_argument("--sanitize",action="store_true",help="instrument CPU code with Clang")
    args = parser.parse_args()
    tools = Tools(args)
    report = dict(profile="layer04-v1",system=platform.platform(),compiler=checksum(tools.compiler),
                  device=args.device,precision="FP32",reference="complex FP64",host_threads=1,
                  tolerance=TOL,warmups=WARMUPS,samples=SAMPLES,
                  timing="alternating CPU/device; GPU includes pack/upload/submit/wait/read/validate; host includes pack/validate")
    if args.device:
        device(tools, report)
    else:
        host(tools, report)
    (tools.out/"layer.json").write_text(json.dumps(report,indent=2,allow_nan=False)+"\n")
    print("layer04 passed",tools.out/"layer.json")


if __name__=="__main__":
    main()
