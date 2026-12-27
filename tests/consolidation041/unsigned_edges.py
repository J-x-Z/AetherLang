"""Check modular subtraction, logical shifts and ACX memory semantics on all host backends."""
import argparse
from array import array
from collections import Counter
import ctypes as ct
import itertools
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from direct import HOST, Runtime, digest, exercise, inspect, validate_graph

SOURCE = Path(__file__).with_suffix(".aeth")
EDGES = (0, 1, 2, 3, 0x55555555, 0x7ffffffe, 0x7fffffff,
         0x80000000, 0x80000001, 0xaaaaaaaa, 0xfffffffe, 0xffffffff)
NAMES = ["difference", "mask_delta"]


def cases(names):
    pairs = list(itertools.product(EDGES, repeat=2))

    def oracle(x, y):
        # Unbounded arithmetic with an explicit modulus at each node.
        for name in names:
            delta = (x - y) % 2**32
            mask = x | int(y >= 2**31)
            x = delta & mask if name == "mask_delta" else delta
        return x

    # Put the whole product before the last 1..7 words for every tail.
    for n in (1, 3, 4, 7, 8, *range(len(pairs), len(pairs)+8)):
        words = (pairs + pairs[::-1])[:n]
        x, y = (array("I", lane) for lane in zip(*words))
        for offset, target, same in ((0, 2, False), (1, 2, False), (1, 0, False),
                                     (1, 1, False), (1, 0, True)):
            want = array("I", (oracle(a, b) for a, b in zip(x, x if same else y)))
            yield x, y, offset, target, same, want


def check(out, kit, rt, opt):
    work = out / opt
    cmd = [kit / "composite/bin/aether-opt", "verify", SOURCE, "--functions", ",".join(NAMES),
           "--compiler", kit / "aethc-native", "--sysroot", kit, "--require-all",
           "--symbol", "edges", "--level", opt, "--backends", ",".join(HOST), "-o", work]
    subprocess.run(cmd, check=True, timeout=300)
    doc = json.loads((work/"report.json").read_bytes())
    inspect(work, rt, doc, SOURCE)
    graph = validate_graph(NAMES)
    assert doc["graph"] == graph and doc["precision"]["dtype"] == "u32" and not doc["rejections"]
    kernels = ct.CDLL(str(work/("kernels.dylib" if sys.platform == "darwin" else "kernels.so")))
    vectors = {names: list(cases(names)) for names in ((NAMES[0],), (NAMES[1],), tuple(NAMES))}
    plans = []
    baseline = {}
    for c in doc["candidates"]:
        names = tuple(c["functions"])
        plans.append(exercise(rt.lib, kernels, 2, validate_graph(["difference"]), [c], vectors[names]))
        if not c["rewritten"] and len(names) == 1:
            baseline.setdefault((names[0], c["backend"]), c)
    # Check all mixed pairs as well as the same-domain and fused candidates.
    for a, b in itertools.product(HOST, repeat=2):
        pair = [baseline[NAMES[0], a], baseline[NAMES[1], b]]
        plans.append(exercise(rt.lib, kernels, 2, graph, pair, vectors[tuple(NAMES)]))
    return dict(verified=Counter(c["backend"] for c in doc["candidates"]), plans=plans,
                runs=sum(p["runs"] for p in plans), words=sum(p["words"] for p in plans),
                report_sha256=digest(work/"report.json"))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kit", type=Path, required=True)
    p.add_argument("--work-dir", type=Path, required=True)
    a = p.parse_args()
    if not __debug__:
        p.error("run without Python -O")
    kit = a.kit.resolve(strict=True)
    lib = "libaether_composite." + ("dylib" if sys.platform == "darwin" else "so")
    rt = Runtime(kit/"composite/lib"/lib)
    a.work_dir.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="unsigned-", dir=a.work_dir.resolve()))
    print(out, flush=True)
    report = dict(source=digest(SOURCE), kit=digest(kit/"manifest.json"), product=len(EDGES)**2, checks={})
    for opt in ("O0", "O3"):
        check_result = check(out, kit, rt, opt)
        report["checks"][opt] = check_result
        print(opt, check_result["verified"], check_result["runs"], "runs", check_result["words"], "words")
    (out/"checks.json").write_text(json.dumps(report, indent=2)+"\n")


if __name__ == "__main__":
    main()
