#!/usr/bin/env python3
"""Check the vector ABI, compare implementations and measure resident batches."""
import csv
import hashlib
import json
import os
import platform
import re
import statistics
import sys

from support import Check, EXAMPLES, NATIVE, ROOT, TESTS, options


KINDS = ("be32", "descriptor", "xy16", "metadata", "affine32", "rgba8", "header")
EXPORTS = ["asys_vector_" + item for item in ("abi", "shape", "paths", "run")]
HOST = platform.machine().lower()
APPLE = sys.platform == "darwin"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(t, name, data):
    (t.out/name).write_text(json.dumps(data, indent=2)+"\n")


def check(t, name, libs, expect):
    binary = t.out/("check-"+name)
    t.run(*t.cc, TESTS/"vector.c", *libs, "-o", binary)
    result = json.loads(t.run(binary, *expect))
    assert result["cases"] == 29376 and result["guard_pages"] == 133 and result["rejections"] == 33
    return result


def cross(t, source):
    results = {}
    for cpu in ("aarch64", "x86_64"):
        for os_name in ("pc-windows-msvc", "unknown-linux-gnu"):
            target = cpu+"-"+os_name
            win = "windows" in target
            objects = []
            for unit in (source, NATIVE/"vector_native.c"):
                obj = t.out/(unit.stem+"-"+target+".o")
                t.run(t.cc[0], "-target", target, "-std=c11", "-O3", "-ffreestanding",
                      *([] if win else ["-fPIC"]), "-c", unit, "-o", obj)
                objects.append(obj)
            binary = t.out/(target+(".dll" if win else ".so"))
            if win:
                t.run("lld-link", "/dll", "/noentry", "/nodefaultlib", "/out:"+str(binary),
                      *("/export:"+symbol for symbol in EXPORTS), *objects)
            else:
                t.run("ld.lld", "-shared", "-z", "defs", "-o", binary, *objects)
            info = t.run("llvm-readobj", "--coff-exports" if win else "--dyn-symbols", binary)
            assert "Arch: "+cpu+"\n" in info
            for symbol in EXPORTS:
                assert re.search(r"Name: "+symbol+r"\b", info), symbol
            results[target] = dict(linked=True, ran=False, sha256=sha(binary), exports=EXPORTS)
    return results


def assembly(t, name, library):
    listing = t.run("llvm-objdump", "-d", "--no-show-raw-insn", library)
    if HOST in ("aarch64", "arm64"):
        entry=re.search(r"<_?asv_native_apply>:", listing)
        assert entry, "missing native helper"
        helper=listing[entry.end():].split("\n\n")[0]
        patterns = [r"\brev32\b",r"\b(?:zip2|uzp2)\b",r"\bsaddw2?\b",r"\btbl\b",
                    r"\b(?:mul|mla)[.\s].*(?:4s|v[0-9]+\.4s)",r"\b(?:ldr|ldp)\s+q\d+"]
    else:
        patterns = [r"\b(?:paddd|pmuludq|punpckhqdq|psrlw|psllw|pshufb|movdqu)\b"]
    evidence = {}
    for index, pattern in enumerate(patterns):
        native = HOST in ("aarch64", "arm64") and index<4
        lines = helper if native else listing
        matching = [line.strip() for line in lines.splitlines() if re.search(pattern, line)]
        evidence[pattern] = {"scope":"asv_native_apply" if native else "archive",
                             "count":len(matching), "excerpt":matching[:3]}
    write(t, name+"-instructions.json", evidence)
    return [entry["count"] for entry in evidence.values()]


def measure(t, backend, library):
    binary = t.out/("measure-"+backend)
    t.run(*t.cc, "-O3", TESTS/"vector_bench.c", library, "-o", binary)
    records, summary = [], []
    groups = {}
    for row in csv.reader(t.run(binary).splitlines()):
        k,n,off,trial,mode,path,repeats,ns,checksum = row
        k,n,off,trial,path,repeats,ns,checksum = map(int,(k,n,off,trial,path,repeats,ns,checksum))
        assert 1<=k<=len(KINDS) and ns>0 and repeats==(1048576+n-1)//n
        assert path in {"generic":(1,), "auto":(1,2,4,8), "c_direct":(0,)}[mode]
        records.append(dict(backend=backend, kind=KINDS[k-1], count=n, offset=off, trial=trial,
                            mode=mode, path=path, repeats=repeats, elapsed_ns=ns, checksum=checksum))
        groups.setdefault((k,n,off),[]).append(records[-1])
    assert len(groups)==len(KINDS)*4
    for k,kind in enumerate(KINDS,1):
        for n,off in [(3,0),(31,1),(1024,0),(16383,1)]:
            data=groups[k,n,off]
            assert len({row["checksum"] for row in data})==1
            medians = {}
            for mode in ("generic","auto","c_direct"):
                samples=[row for row in data if row["mode"]==mode]
                assert sorted(r["trial"] for r in samples)==list(range(9))
                medians[mode]=statistics.median(r["elapsed_ns"]/(n*r["repeats"]) for r in samples)
            summary.append(dict(backend=backend,kind=kind,count=n,offset=off,
                                median_ns_per_record=medians,generic_over_auto=medians["generic"]/medians["auto"]))
    return records, summary


def main():
    p = options(__doc__)
    p.add_argument("--quick", action="store_true", help="skip timings")
    p.add_argument("--assembly", action="store_true", help="save llvm-objdump evidence")
    p.add_argument("--cross", action="store_true", help="link ARM64 and x64 Windows/Linux libraries with Clang and LLD")
    p.add_argument("--x86", action="store_true", help="also exercise SSE2 on Apple Silicon with Rosetta installed")
    args = p.parse_args()
    if args.sdk and (args.cross or args.x86):
        p.error("--cross and --x86 require the source tree")
    if args.x86 and not (APPLE and HOST=="arm64"):
        p.error("--x86 needs macOS arm64 and an existing Rosetta installation")
    t = Check(args)
    report = dict(machine=HOST, platform=platform.platform(), cc=t.run(t.cc[0],"--version").splitlines()[0],
                  backends={}, assembly=args.assembly)
    if APPLE:
        report["processor"] = t.run("/usr/sbin/sysctl","-n","machdep.cpu.brand_string").strip()
    example = EXAMPLES/"vector.c"
    if t.sdk:
        example=t.sdk/"examples/vector.c"
        if not example.exists():
            example=t.sdk/"examples/systems/vector.c"
    else:
        report.update(compiler=t.run(t.compiler,"--version").strip(), compiler_sha256=sha(t.compiler))
        helper=t.out/"vector_native.o"
        portable=t.out/"portable.o"
        for obj, flags in ((helper,[]),(portable,["-DASV_PORTABLE=1"])):
            t.run(*t.cc,"-O3","-fPIC",*flags,"-c",NATIVE/"vector_native.c","-o",obj)
    records, summary = [], []
    for backend in t.backends:
        unit=t.library("vector","sys_vector",backend)
        if t.sdk:
            library=unit
        else:
            library=t.out/("libaether_vector-"+backend+".a")
            t.run(os.environ.get("AR","ar"),"rcs",library,unit,helper,env={"ZERO_AR_DATE":"1"})
        expect = {"arm64":["neon"],"aarch64":["neon"],"x86_64":["sse2"],"amd64":["sse2"]}.get(HOST,[])
        test = check(t, backend, [library], expect)
        test["archive_sha256"]=sha(library)
        if not t.sdk:
            test["portable"]=check(t, backend+"-portable", [unit,portable], ["portable"])
        if args.assembly:
            test["instruction_counts"]=assembly(t,backend,library)
        sample=t.out/("example-"+backend)
        t.run(*t.cc, example, library,"-o",sample)
        test["example"]=t.run(sample).strip()
        if not t.sdk:
            aether_sample=t.build(EXAMPLES/"vector.aeth",backend,"client",obj=False,
                                  flags=("--link-object",library))
            t.run(aether_sample)
            test["aether_client"]=True
        report["backends"][backend]=test
        if not args.quick:
            rows, medians=measure(t,backend,library)
            records.extend(rows)
            summary.extend(medians)
    if records:
        with (t.out/"vector.csv").open("w",newline="") as f:
            writer=csv.DictWriter(f,fieldnames=records[0].keys())
            writer.writeheader()
            writer.writerows(records)
        write(t,"vector-raw.json",records)
        write(t,"vector-summary.json",summary)
        report["samples"]=len(records)
    if args.cross or args.x86:
        source = t.out/"vector.c"
        t.run(t.compiler,"build",ROOT/"stdlib/sys_vector.aeth","--sysroot",ROOT,
              "--backend","c","-O2","--emit-c","-o",source)
        if args.cross:
            report["cross"]=cross(t, source)
        if args.x86:
            exe=t.out/"check-rosetta"
            t.run(t.cc[0],"-arch","x86_64","-O3","-std=c11","-I",NATIVE,
                  source,NATIVE/"vector_native.c",TESTS/"vector.c","-o",exe)
            report["rosetta"]=json.loads(t.run(exe,"sse2"))
    t.save("vector",report)


if __name__=="__main__":
    main()
