#!/usr/bin/env python3
"""Validate the numerical ASX1 fixtures, decoded cache and offline AOT."""
import csv
import hashlib
import json
import platform
from pathlib import Path
import statistics
import sys

from support import Check, ROOT, EXAMPLES, TESTS, options


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def reference(t, fixtures):
    host = platform.machine()
    apple = sys.platform == "darwin"
    if host not in ("arm64", "x86_64") or (host != "x86_64" and not apple):
        raise ValueError("--x86 requires a native x86-64 host or macOS with Rosetta already installed")
    binary = t.out/"reference-x86"
    t.run(*t.cc, *(["-arch", "x86_64"] if apple else []), TESTS/"blocks_x86.c", TESTS/"blocks_x86.S", "-o", binary)
    record = json.loads(t.run(binary))
    for name in ("words","float"):
        assert bytes.fromhex(record[name]) == fixtures[name], "assembler bytes differ from " + name
    record.update(execution="Rosetta" if host == "arm64" else "native-x86_64", sha256=digest(binary))
    return record


def main():
    p = options(__doc__)
    p.add_argument("--x86", action="store_true", help="also run the two handwritten x86-64 assembly fixtures")
    args = p.parse_args()
    t = Check(args)
    samples = (t.sdk/"examples" if t.sdk else EXAMPLES)/"blocks"
    if t.sdk and not samples.exists():
        samples = t.sdk/"examples/systems/blocks"
    inputs = {}
    header = t.out/"blocks_fixture.h"
    with header.open("w") as f:
        for name in ("words", "float", "divide"):
            text = (samples/(name+".asx")).read_text().splitlines()
            assert text[0] == "ASX1"
            raw = bytes.fromhex(" ".join(line.split("#")[0] for line in text[1:]))
            inputs[name] = raw
            f.write("static const uint8_t code_"+name+"[]={"+",".join(map(str,raw))+"};\n")
    report = dict(platform=platform.platform(), machine=platform.machine(), backends={},
                  input_sha256={name:hashlib.sha256(code).hexdigest() for name,code in inputs.items()},
                  x86=reference(t,inputs) if args.x86 else {"skipped":"--x86 not requested"})
    if not t.sdk:
        report["compiler"] = t.run(t.compiler, "--version").strip()
    invalid = t.out/"invalid.asx"
    malformed = ("ASX1\nxx", "ASX1\n1", "ASX1\n90c3", "ASX1\nebff", "ASX1\n"+"c3"*513, "other\nc3")
    for backend in t.backends:
        lib = t.library("blocks","sys_blocks",backend)
        tool = t.sdk/"bin/aether-blocks" if t.sdk else t.build(ROOT/"tools/blocks/main.aeth",backend,"aether-blocks",False)
        assert t.run(tool,"--version").strip()=="aether-blocks 1 (ASX1)"
        for text in malformed:
            invalid.write_text(text)
            t.run(tool,"inspect",invalid,expect=1)
        meta = {}
        objects = []
        for name in inputs:
            src = samples/(name+".asx")
            graph = json.loads(t.run(tool,"inspect",src))
            assert graph["bytes"]==len(inputs[name]) and graph["abi"]==1
            if name=="words":
                assert (graph["blocks"],graph["edges"],graph["instructions"])==(3,4,11)
                assert [b["start"] for b in graph["cfg"]]==[0,9,26] and graph["cfg"][1]["taken"]==9
            unit = t.out/f"{name}-{backend}.aeth"
            assert json.loads(t.run(tool,"emit",src,"--name",name,"--out",unit)) == graph
            saved = digest(unit)
            t.run(tool,"emit",src,"--name",name,"--out",unit,expect=1)
            assert saved==digest(unit)
            graph["generated_sha256"]=saved
            if not t.sdk:
                obj = t.build(unit,backend,"aot-"+name)
                objects.append(obj)
                graph["object_bytes"]=obj.stat().st_size
                graph["object_sha256"]=digest(obj)
            meta[name] = graph
        client = t.out/("example-"+backend)
        t.run(*t.cc,samples/"host.c",lib,"-o",client)
        assert t.run(client).strip()=="result=2147483648 overflow=1 steps=3"
        binary = t.out/("blocks-"+backend)
        t.run(*t.cc, "-ffp-contract=off","-I",t.out,*(["-DAB_SDK_ONLY"] if t.sdk else []),
              TESTS/"blocks.c",lib,*objects,"-o",binary)
        raw = t.out/("timing-"+backend+".csv")
        result = json.loads(t.run(binary,raw))
        assert (result["feedback"],result["hash"],result["float_hash"])==(2802394583,2340984683,3347447808)
        if args.x86:
            assert all(result[name]==report["x86"][name] for name in ("feedback","hash","float_hash"))
        with raw.open() as f:
            rows = list(csv.DictReader(f))
        variants = ("interpreter","cached","native") if t.sdk else ("interpreter","cached","aot","native")
        assert len(rows)==len(variants)*9
        for trial in range(1,10):
            records=[row for row in rows if int(row["trial"])==trial]
            assert set(row["mode"] for row in records)==set(variants) and len({row["checksum"] for row in records})==1
        ns = {mode:statistics.median(int(row["elapsed_ns"])/(int(row["words"])*int(row["rounds"]))
                                     for row in rows if row["mode"]==mode) for mode in variants}
        info = dict(checks=result, fixtures=meta, library_sha256=digest(lib), cli_sha256=digest(tool),
                    median_ns_per_word=ns, samples=raw.name)
        if t.sdk:
            info["aot_skipped"] = "standalone SDK checks source emission only, no Aether compiler required"
        report["backends"][backend]=info
    if not t.sdk:
        c, llvm = (report["backends"][key] for key in ("c","llvm"))
        assert c["checks"]==llvm["checks"]
        for name in inputs:
            assert c["fixtures"][name]["generated_sha256"] == llvm["fixtures"][name]["generated_sha256"]
    report["status"]="passed"
    t.save("blocks",report)


if __name__=="__main__":
    main()
