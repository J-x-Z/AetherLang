"""Time one prebuilt 200-motion Wayland batch, then 64 batches per timestamp."""
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/"systems"))
from support import Check, ROOT, options


def measure(t,exe,b,repeat):
    text=t.run(exe,*(["--repeat"] if repeat>1 else []))
    file=t.out/f"{b}-{repeat}.csv"
    file.write_text(text)
    rows=list(csv.DictReader(io.StringIO(text)))
    assert len(rows)==200
    for i,r in enumerate(rows):
        assert int(r["trial"])==i and int(r["count"])==200*repeat
        assert min(int(r[k]) for k in ("c_ns","aw_ns"))>0
    result={"samples":file.name,"sha256":hashlib.sha256(file.read_bytes()).hexdigest()}
    for name in ("c_ns","aw_ns"):
        samples=sorted(int(r[name])/(200*repeat) for r in rows)
        result[name]=[round(samples[math.ceil(q*2)-1],5) for q in (50,95,99)]
    return result


def main():
    p=options(__doc__)
    p.add_argument("--schema-sdk",type=Path,help="reuse its generated table while building the current runtime")
    p.add_argument("--compiler-cc",type=Path,help="Clang for the two Aether runtime objects")
    a=p.parse_args()
    if a.sdk and (a.schema_sdk or a.compiler_cc):
        p.error("--sdk runs only the installed SDK")
    t=Check(a)
    base=t.sdk or (a.schema_sdk.resolve(strict=True) if a.schema_sdk else None)
    include=t.sdk/"include" if t.sdk else ROOT/"runtime/surface"
    cc=[t.cc[0],"-std=c11","-O3","-Wall","-Wextra","-Werror","-UNDEBUG","-I",include]
    if not base:
        reader=t.out/"xml.o"
        t.run(*cc,"-c",ROOT/"tools/protocol/xml_reader.c","-o",reader)
        generator=t.build(ROOT/"tools/protocol/driver.aeth","llvm","protocol",False,
                          ["--link-object",reader,"-l","expat"])
        gen=t.out/"protocol"
        t.run(generator,"wayland","generate",ROOT/"examples/surface/xml/wayland.xml","--out",gen)
        table=gen/"protocol.c"
    else:
        gen=base/"protocols/wayland"
        table=base/"lib/libaether_wayland_protocol.a"
    report={"scope":"wl_pointer v4 motion, 200 existing spans, 4000 bytes, one host thread",
            "timing":"16 warmups, 200 alternating paired trials, nearest-rank p50/p95/p99 ns/event",
            "decode":"43,457 verified events per process including edges, last batch per trial",
            "table":hashlib.sha256((gen/"protocol.ir.json").read_bytes()).hexdigest(),
            "cc":t.run(cc[0],"--version").splitlines()[0],"results":{}}
    expected=sum(msg["flags"]==64 for msg in json.loads((gen/"protocol.ir.json").read_bytes())["messages"])
    assert expected
    for b in t.backends:
        if t.sdk:
            runtime=t.sdk/"lib/libaether_wayland.a"
        else:
            flags=["--cc",a.compiler_cc.resolve(strict=True)] if a.compiler_cc else []
            runtime=t.build(ROOT/"stdlib/sys_wayland.aeth",b,flags=flags)
        args=[*cc,"-I",gen]
        check=t.out/(b+"-check")
        t.run(*args,HERE/"motion_cases.c",table,runtime,"-o",check)
        eligible=int(t.run(check))
        assert eligible==expected
        exe=t.out/(b+"-time")
        t.run(*args,HERE/"motion.c",table,runtime,"-o",exe)
        report["results"][b]={"core_messages":eligible,"max_word_extension":32,
                              "batch_rejections":12,"one":measure(t,exe,b,1),
                              "repeated":measure(t,exe,b,64)}
    t.save("motion",report)


if __name__=="__main__":
    main()
