#!/usr/bin/env python3
"""Compile AIN1, exercise the public dispatcher and record queue latency per CPU backend."""
import csv
import hashlib
import json
import os
from pathlib import Path
import platform
import sys

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent / "systems"))
from support import Check, ROOT, options


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def generate(t, backend, tool, examples):
    assert t.run(tool,"--version").strip()=="aether-input 1 (AIN1)"
    src=examples/"input.aip"
    expected=dict(schema="AIN1",abi=1,kinds=14,sinks=7,window_ns=1500000)
    assert json.loads(t.run(tool,"check",src))==expected
    directory=t.out/backend
    directory.mkdir()
    header=directory/"input.generated.h"
    cmd=(tool,"emit",src,"--name","demo","--out",header)
    assert json.loads(t.run(*cmd))==expected
    original=sha(header)
    t.run(*cmd,expect=1)
    assert sha(header)==original
    text=src.read_text()
    keep=directory/"keep.aip"
    keep.write_text(text.replace("sum","keep").replace("latest","keep"))
    t.run(tool,"emit",keep,"--name","raw","--out",directory/"raw.generated.h")
    bad=directory/"invalid.aip"
    refuse=directory/"refuse.h"
    for sample in (
        text.replace("AIN1","AIN2"), text.replace("1500000","1000000001"),
        text.replace("1500000","-3"), text.replace("motion","relative"),
        text.replace("motion","mystery"), text.replace("pointer","x)"),
        text.replace("latest","sum"), text.replace("keep","latest"),
        text.replace("sum","latest"), text.replace("keep","sum"),
        text.split("frame")[0], text+"extra", text+"#"+("a"*16384), text+"\x00",
    ):
        bad.write_text(sample)
        t.run(tool,"emit",bad,"--name","demo","--out",refuse,expect=1)
        assert not refuse.exists()
    t.run(tool,"emit",src,"--name","bad-name","--out",refuse,expect=2)
    assert not refuse.exists()
    return directory,original


def measure(t, binary, mode, count, policy, path):
    result=json.loads(t.run(binary,mode,count,policy,path))
    assert result["events"]==count*result["devices"]
    with path.open() as f:
        rows=csv.DictReader(f)
        samples=sorted(int(row["delivered_ns"])-int(row["before_ns"]) for row in rows)
    assert len(samples)==result["events"]//128 and samples[0]>=0
    result["samples"]=len(samples)
    result["source_to_callback_ns"]={f"p{p}":samples[(len(samples)*p-1)//100] for p in (50,95,99,100)}
    result["events_per_second"]=result["events"]*10**9/result["elapsed_ns"]
    result["merged"]=result["events"]-result["packets"]
    return result


def main():
    parser=options(__doc__)
    parser.add_argument("--events",type=int,default=524288,help="events per producer, multiple of 128")
    parser.add_argument("--quick",action="store_true",help="4096 events per producer")
    args=parser.parse_args()
    if not 4096<=args.events<=16777216 or args.events%128:
        parser.error("--events must be a multiple of 128 in [4096, 16777216]")
    count=4096 if args.quick else args.events
    t=Check(args)
    if sys.platform=="darwin":
        t.env.setdefault("MACOSX_DEPLOYMENT_TARGET","12.0")
    report=dict(host=platform.platform(),cc=t.run(t.cc[0],"--version").splitlines()[0],
                per_producer=count,backends={},
                clock='CLOCK_UPTIME_RAW' if sys.platform=='darwin' else 'CLOCK_MONOTONIC')
    if t.sdk:
        examples=t.sdk/"examples"
        if not (examples/"input.aip").is_file():
            examples=examples/"surface"
    else:
        t.cc+=["-I",ROOT/"runtime/surface"]
        examples=ROOT/"examples/surface"
        report.update(compiler=t.run(t.compiler,"--version").strip(),compiler_sha256=sha(t.compiler))
    for backend in t.backends:
        library=t.library("input","sys_input",backend)
        if t.sdk:
            tool=t.sdk/"bin/aether-input"
        else:
            obj=library
            library=t.out/("libaether_input-"+backend+".a")
            t.run(os.environ.get("AR","ar"),"rcs",library,obj,env={"ZERO_AR_DATE":"1"})
            tool=t.build(ROOT/"tools/input/main.aeth",backend,"aether-input",obj=False)
        work,digest=generate(t,backend,tool,examples)
        compiler=[*t.cc,"-I",work]
        cpp=[flag for flag in compiler[1:] if flag!="-std=c11"]
        (work/"client.cpp").write_text('''
#include "input.generated.h"
static void count(void *ctx, const AINPacket *, uint32_t n) {
    *static_cast<uint32_t *>(ctx) += n;
}
int main() {
    AINQueue *q=ain_new(1, AIN_SERIAL);
    AINEvent e{};
    e.kind=AIN_MOTION;
    AINBatch b{};
    AINPacket out{};
    uint32_t accepted=0, seen=0;
    const ain_demo_handlers h={count,count,count,count,count,count,count};
    if (!q || ain_push(q,&e,1,&accepted) || accepted!=1) return 1;
    if (ain_demo_dispatch(q,1,&out,1,&h,&seen,&b)) return 2;
    return ain_drop(q) || seen!=1;
}
''')
        t.run(os.environ.get("CXX","clang++"),"-std=c++17",*cpp,
              work/"client.cpp",library,"-o",work/"cpp")
        t.run(work/"cpp")
        t.run(*compiler,examples/"input.c",library,"-o",work/"sample")
        sample=t.run(work/"sample").strip()
        assert sample=="focus=77 dx=7 key_down=0 packets=5 calls=4"
        t.run(*compiler,TESTS/"input.c",library,"-o",work/"check")
        checks=json.loads(t.run(work/"check"))["checks"]
        stress=work/"stress"
        t.run(*compiler,"-pthread",TESTS/"input_stress.c",library,"-o",stress)
        results={}
        for mode,name in enumerate(("serial","spsc","mpsc"),1):
            results[name]={}
            for policy in ("raw","reduced"):
                path=work/f"{name}-{policy}.csv"
                results[name][policy]=measure(t,stress,mode,count,policy,path)
        report["backends"][backend]=dict(checks=checks,sample=sample,header_sha256=digest,
            lib_sha256=sha(library),tool_sha256=sha(tool),stress=results)
    assert len({b["header_sha256"] for b in report["backends"].values()})==1
    t.save("input",report)


if __name__=="__main__":
    main()
