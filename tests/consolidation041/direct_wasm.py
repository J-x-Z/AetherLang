"""Replay direct.py graphs in Node, then recompile the same emitted C with SIMD128.

Wasm modules have separate memories. No host pointers or ACX selection counts
are shared with this peer.
"""
import argparse
from array import array
import json
from pathlib import Path
import re
import subprocess
import tempfile
from direct import SOURCE, GRAPHS, X, Y, cases, compare, digest, validate_graph


NODE = """
const fs = require("node:fs"), spec = JSON.parse(process.argv[1]);
const src = fs.readFileSync(0), w = src.length/2, n = BigInt(w/4);
const values = new Map([[spec.x,src.subarray(0,w)],[spec.y,src.subarray(w)]]);
for (const [i,step] of spec.steps.entries()) {
    const mod = new WebAssembly.Module(fs.readFileSync(step.file));
    const e = new WebAssembly.Instance(mod,{}).exports;
    const base = 65536 * e.memory.grow(1);
    const page = Buffer.from(e.memory.buffer,base,65536);
    const input = Buffer.concat([values.get(step.x),values.get(step.y)]);
    page.fill(165);
    page.set(input,1);
    e[step.symbol](0,0,0,0n);
    e[step.symbol](base+1,base+1+w,base+1+2*w,n);
    if (!page.subarray(1,1+2*w).equals(input) || page[0]!==165 || page[1+3*w]!==165)
        throw Error("write outside destination");
    values.set(i,Buffer.from(page.subarray(1+2*w,1+3*w)));
}
process.stdout.write(values.get(spec.steps.length-1));
"""


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--results", type=Path, required=True, help="completed direct.py directory")
    p.add_argument("--llvm", type=Path, required=True, help="LLVM prefix")
    a = p.parse_args()
    if not __debug__:
        p.error("run without Python -O")
    llvm = a.llvm.resolve()/"bin"
    root = a.results.resolve()
    index = json.loads((root/"result.json").read_bytes())
    out = Path(tempfile.mkdtemp(prefix="wasm-", dir=root))
    result = dict(node=subprocess.check_output(["node", "--version"], text=True).strip(), graphs={},
                  scope="independent linear memories, scalar AC1 and external SIMD128 peer")
    for name, graph in GRAPHS.items():
        work = root/name
        assert digest(work/"report.json") == index["graphs"][name]["report_sha256"]
        doc = json.loads((work/"report.json").read_bytes())
        assert doc["graph"] == validate_graph(graph) and doc["source_sha256"] == digest(SOURCE)
        assert digest(llvm/"clang") == doc["toolchain"]["clang_sha256"]
        wasm = {tuple(c["functions"]): c for c in doc["candidates"] if c["backend"] == "wasm"}
        x, y, _, _, _, want = next(v for v in cases(name) if len(v[0]) == 4097 and not v[2])
        result["graphs"][name] = {}
        for variant in ("scalar", "simd128"):
            steps = []
            for node in doc["graph"]:
                c = wasm[(node["function"],)]
                symbol, obj = c["symbol"], work/c["object"]
                assert c["verified"] and digest(obj) == c["sha256"]
                if variant == "simd128":
                    obj = out/(symbol+".wasm")
                    subprocess.run([llvm/"clang", "--no-default-config", "--target=wasm32-unknown-unknown",
                                    "-nostdlib", "-Wl,--no-entry", "-Wl,--export="+symbol, "-Wl,--export-memory",
                                    "-fPIC", "-fno-fast-math", "-ffp-contract=off", "-O2", "-msimd128",
                                    work/c["source"], "-o", obj], check=True, timeout=30)
                asm = subprocess.check_output([llvm/"llvm-objdump", "-d", obj], text=True, timeout=30)
                ops = sorted(set(re.findall(r"\b(?:[if]32x4|v128)\.\w+", asm)))
                assert bool(ops) == (variant == "simd128")
                if ops:
                    assert "v128.load" in ops and "v128.store" in ops and any("32x4." in op for op in ops)
                steps.append(dict(**node, file=str(obj), symbol=symbol, sha256=digest(obj), ops=ops))
            data = subprocess.run(["node", "-e", NODE, json.dumps(dict(x=X, y=Y, steps=steps))],
                                  input=x.tobytes()+y.tobytes(), stdout=subprocess.PIPE, check=True, timeout=30)
            diff = compare(want, array("I", data.stdout), name != "labels", 0)
            result["graphs"][name][variant] = dict(steps=steps, verification=diff)
    (out/"result.json").write_text(json.dumps(result, indent=2)+"\n")
    print(out)


if __name__ == "__main__":
    main()
