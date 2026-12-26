"""Differential check and paired timings for ordered, fixed-scalar Wayland messages."""
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/"systems"))
from support import Check, options, ROOT


def measure(text):
    rows=list(csv.DictReader(io.StringIO(text)))
    assert len(rows)==1200
    samples={}
    for row in rows:
        tag=row["operation"]+"-"+("generic","scalar","batch")[int(row["variant"])]
        obs=samples.setdefault(tag,[])
        assert len(obs)==int(row["trial"]) and int(row["iterations"])==256
        obs.append(int(row["total_ns"])/256)
    assert sorted(samples)==["decode-generic","decode-scalar","encode-batch","encode-generic","encode-scalar"]
    return {tag:[round(sorted(data)[math.ceil(len(data)*q/100)-1],3) for q in (50,95,99)]
            for tag,data in samples.items()}


def main():
    p=options(__doc__)
    a=p.parse_args()
    t=Check(a)
    native=t.sdk/"include" if t.sdk else ROOT/"runtime/surface"
    t.cc.extend(["-I",native,"-UNDEBUG"])
    if not t.sdk:
        reader=t.out/"xml.o"
        t.run(*t.cc,"-c",ROOT/"tools/protocol/xml_reader.c","-o",reader)
        io_obj=t.out/"wayland_io.o"
        t.run(*t.cc,"-c",native/"wayland_io.c","-o",io_obj)
    report={"batch":"16 wl_surface.damage_buffer + 1 commit, 392 bytes",
            "measurement":"paired, alternated, 24 warmups, 240 x 256 iterations, ns per list, p50/p95/p99",
            "backends":{}}
    for backend in t.backends:
        if t.sdk:
            gen=t.sdk/"protocols/wayland"
            link=[t.sdk/"lib"/("libaether_"+lib+".a") for lib in ("wayland_protocol","wayland")]
        else:
            tool=t.build(ROOT/"tools/protocol/driver.aeth",backend,"protocol",False,
                         ["--link-object",reader,"-l","expat"])
            gen=t.out/("gen-"+backend)
            t.run(tool,"wayland","generate",ROOT/"examples/surface/xml/wayland.xml","--out",gen)
            link=[gen/"protocol.c",io_obj,t.library("wayland","sys_wayland",backend)]
        msgs=json.loads((gen/"protocol.ir.json").read_text())["messages"]
        scalar=0
        for msg in msgs:
            eligible=(msg["flags"]&63)==0 and all(f["type"] in ("uint","int","fixed") for f in msg["args"])
            assert bool(msg["flags"]&64)==eligible
            scalar+=eligible
        assert 0<scalar<len(msgs)
        exe=t.out/backend
        t.run(*t.cc,"-I",gen,HERE/"words.c",*link,"-o",exe)
        raw=t.run(exe)
        dest=t.out/(backend+".csv")
        dest.write_text(raw)
        report["backends"][backend]=dict(eligible=scalar,total=len(msgs),ns=measure(raw),
                                         samples_sha256=hashlib.sha256(dest.read_bytes()).hexdigest())
    t.save("words",report)


if __name__=="__main__":
    main()
