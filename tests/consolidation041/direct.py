"""Compare AC1 graphs at O2. Default to functional checks on the host and Node."""
import argparse
from array import array
from collections import Counter
import ctypes as ct
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
from statistics import median
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SOURCE = HERE/"direct.aeth"
sys.path.insert(0, str(ROOT/"tools/composite"))
from ac_abi import Runtime, Step, Stats, I, P, V, X, Y, plain
from ac_bench import cpu_buffers
from ac_reference import validate_graph, inputs, f32, as_float, bits, compare
from direct_device import labels


GRAPHS = {
    "hadamard": ["h_plus", {"function": "h_minus", "x": "x"},
                 {"function": "probability", "x": 0, "y": 1}],
    "scale": ["scale_add"],
    "labels": ["remap_bits", "imag_lane"],
}
HOST = ("llvm", "c", "direct-llvm", "isa")
DEVICE = ("metal", "vulkan")
LENGTHS = (1, 3, 4, 5, 15, 16, 17, 63, 64, 65, 257, 4097)
KERNEL = ct.CFUNCTYPE(None, P, P, P, V)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def oracle(name, a, b):
    # Independent of the checked-tree evaluator. Round every binary32 operation.
    if name == "labels":
        rotated = (a * 2) % (1 << 32) + (a // (1 << 31))
        return ((rotated ^ b)*2 + 1) % (1 << 32)
    x, y = as_float(a), as_float(b)
    if name == "scale":
        return bits(f32(f32(x*y) + x))
    if name in ("hadamard", "h_plus", "h_minus"):
        factor = f32(2**-0.5)
        x, y = f32(f32(x+y)*factor), f32(f32(x-y)*factor)
        if name != "hadamard":
            return bits(x if name == "h_plus" else y)
    else:
        assert name == "probability"
    return bits(f32(f32(x*x) + f32(y*y)))


def cases(name):
    for n in LENGTHS:
        x, y = inputs(n, 41593+n, name != "labels")
        if name != "labels":
            # The first pair distinguishes a fused multiply-add from two operations.
            x[0], y[0] = 0x3f800001, 0xbf7fffff
            if n >= 15:
                x[1:6] = array("I", map(bits, (0., -0., 1., .6, -.8)))
                y[1:6] = array("I", map(bits, (-0., 0., 0., .8, -.6)))
        for offset, target, same in ((0, 2, False), (1, 2, False), (1, 0, False),
                                      (1, 1, False), (1, 0, True)):
            want = array("I", (oracle(name, a, b) for a, b in zip(x, x if same else y)))
            yield x, y, offset, target, same, want


def check_prepare(lib, steps, kind, n):
    # Mirror tests/composite/run.c against these exact kernels.
    error = I()
    results = {}

    def reject(label, code, size=n, count=len(steps), budget=1 << 20, **edit):
        ops = type(steps).from_buffer_copy(steps)
        for field, value in edit.items():
            setattr(ops[0], field, value)
        assert not lib.acx_prepare(ops, count, kind, size, budget, None, None, ct.byref(error))
        assert error.value == code, (label, error.value)
        results[label] = code

    reject("feature", -102, features=0x80000000)
    reject("unverified", -107, flags=1)
    reject("forward", -101, x=0)
    reject("null", -101, cpu=None)
    reject("size_overflow", -101, size=2**64-1)
    reject("nodes", -101, count=129)
    if len(steps) > 1:
        reject("budget", -103, budget=4*n-1)
    return results


def exercise(lib, kernels, kind, graph, selected, vectors):
    # Count calls at the ABI boundary. These trampolines never enter timing.
    seen = []

    def counted(c):
        fn = getattr(kernels, c["symbol"])

        @KERNEL
        def invoke(x, y, out, n):
            lib.ac_host_invoke(fn, x, y, out, n)
            seen.append((c["id"], n))
        return invoke

    trampolines = [counted(c) for c in selected]
    steps = (Step*len(graph))(*(Step(node["x"], node["y"], 0, c["features"], 0, 3,
                                       ct.cast(fn, P).value)
                                for node, c, fn in zip(graph, selected, trampolines)))
    invalid = check_prepare(lib, steps, kind, 17)
    ids = [c["id"] for c in selected]
    runs = words = nan_payloads = 0
    stats = Stats()
    session = None
    try:
        for x, y, offset, target, same, want in vectors:
            n = len(x)
            new = not offset
            if new:
                lib.acx_close(session)
                error = I()
                session = lib.acx_prepare(steps, len(steps), kind, n, 1 << 20, None, None, ct.byref(error))
                assert session and not error.value
            memory, addr = cpu_buffers(x, y, offset)
            start, end = addr[:2]
            dst = addr[target]
            before = [m.raw for m in memory]
            pos = len(seen)
            if new:
                run = lib.acx_run
                assert not run(session, None, None, None, 0)
                assert run(session, start, end, dst, n+1) == -101
                assert run(session, None, end, dst, n) == -101
                assert run(session, start, 2**64-2, dst, n) == -101
                assert run(session, start, end, start+1, n) == -106
                assert run(session, start, end, end-1, n) == -106
                assert before == [m.raw for m in memory] and pos == len(seen)
            assert not lib.acx_run(session, start, start if same else end, dst, n)
            assert seen[pos:] == [(i, n) for i in ids]
            got = ct.string_at(dst, 4*n)
            diff = compare(want, array("I", got), kind == 1, 0)
            p = dst - ct.addressof(memory[target])
            before[target] = before[target][:p] + got + before[target][p+4*n:]
            assert before == [m.raw for m in memory]
            words += n
            nan_payloads += diff["nan_payloads"]
            runs += 1
            assert not lib.acx_stats(session, ct.byref(stats))
            assert stats.runs == (runs-1) % 5 + 1 and stats.commands == stats.calls == len(steps)
            assert not (stats.error or stats.dispatches or stats.uploaded or stats.downloaded)
    finally:
        lib.acx_close(session)
    return dict(ids=ids, hits=Counter(i for i, _ in seen), runs=runs, words=words,
                nan_payloads=nan_payloads, max_ulp=0, last_session=plain(stats), rejected=invalid,
                rejected_run=dict(length=-101, null=-101, address_overflow=-101, overlap_x=-106, overlap_y=-106))


def inspect(work, rt, report, source=SOURCE):
    assert report["source_sha256"] == digest(source) and not report["precision"]["max_device_ulp"]
    assert report["toolchain"]["runtime_sha256"] == digest(rt.path)
    candidates = report["candidates"]
    for c in candidates:
        assert c["verified"] and not c["verification"]["max_ulp"], c
        assert digest(work/c["object"]) == c["sha256"]
        if c["backend"] == "direct-llvm":
            ir = (work/c["source"]).read_text()
            assert not re.search(r"\b(nsw|nuw|fast|contract|inbounds|noalias|reassoc|nsz|nnan|ninf)\b", ir)
            assert all("align 1" in s for s in ir.splitlines() if "load " in s or "store " in s)
        if c["backend"] == "isa" and rt.hardware["architecture"] == "arm64":
            assert not re.search(r"\b([vdsq](8|9|1[0-5])|[xw]18)\b", (work/c["source"]).read_text())
        if c["backend"] in HOST and report["precision"]["dtype"] == "f32":
            asm = (work/(c["symbol"]+".asm")).read_text()
            assert not re.search(r"\b(fmla|fmls|fn?m(add|sub)|vfn?m(add|sub)\w*)\b", asm)


def complex_gate(lib, kernels, group):
    # Split complex pairs into real/imaginary arrays for the two-input ABI.
    # This is a host composition, not a lowered complex type or a QISA gate.
    pairs = [(1+0j, 0j), (0j, 1+0j), (1+0j, 1j), (1j, -1j)]
    pairs += [(complex(i-4, 2*i-5), complex(1-i, 3-i)) for i in range(13)]
    scale = [math.sqrt(abs(a)**2 + abs(b)**2) for a, b in pairs]
    x, y = zip(*((a/s, b/s) for (a, b), s in zip(pairs, scale)))
    hits = []

    def call(fn, a, b):
        c = group[(fn,)]
        data = [array("f", v) for v in (a, b, [0.]*len(x))]
        lib.ac_host_invoke(getattr(kernels, c["symbol"]), *(q.buffer_info()[0] for q in data), len(x))
        hits.append(c["id"])
        assert all(map(math.isfinite, data[2]))
        return data[2]

    probabilities = []
    amp = prob = 0.
    for sign, fn in ((1, "h_plus"), (-1, "h_minus")):
        re = call(fn, [v.real for v in x], [v.real for v in y])
        im = call(fn, [v.imag for v in x], [v.imag for v in y])
        probabilities.append(call("probability", re, im))
        for a, b, r, j, p in zip(x, y, re, im, probabilities[-1]):
            ref = (a + sign*b)/math.sqrt(2)
            amp = max(amp, abs(complex(r, j)-ref))
            prob = max(prob, abs(p-abs(ref)**2))
    norm = max(abs(a+b-1) for a, b in zip(*probabilities))
    assert max(amp, prob, norm) < 2e-6
    return dict(ids=hits, pairs=len(x), amplitude_abs=amp, probability_abs=prob, norm_abs=norm)


def replay(name, rt, work, report):
    graph = report["graph"]
    assert graph == validate_graph(GRAPHS[name])
    kind = 2 if name == "labels" else 1
    assert report["precision"]["dtype"] == ("u32" if kind == 2 else "f32")
    kernels = ct.CDLL(str(work/("kernels.dylib" if sys.platform == "darwin" else "kernels.so")))
    vectors = list(cases(name))
    plans = []
    groups = {}
    for c in report["candidates"]:
        if c["backend"] in HOST:
            key = c["backend"], c["lanes"], c["rewritten"]
            groups.setdefault(key, {})[tuple(c["functions"])] = c
    assert {(b, 4 if b == "isa" else 1, False) for b in HOST} <= groups.keys()
    assert ("direct-llvm", 4, False) in groups
    for group in groups.values():
        separate = [group[(node["function"],)] for node in graph]
        plans.append(exercise(rt.lib, kernels, kind, graph, separate, vectors))
        if name == "labels":
            fused = group[tuple(GRAPHS[name])]
            plans.append(exercise(rt.lib, kernels, kind, [dict(x=X, y=Y)], [fused], vectors))
    if len(graph) > 1:
        mixed = [groups[key][(node["function"],)] for key, node in zip(
            (("direct-llvm", 4, False), ("isa", 4, False), ("c", 1, False)), graph)]
        plans.append(exercise(rt.lib, kernels, kind, graph, mixed, vectors))
    if name == "hadamard":
        # Squaring can hide a wrong sign. Also observe the individual branches
        # and the complex probability kernel on independent real/imag arrays.
        for node in graph:
            fn = node["function"]
            data = list(cases(fn))
            for group in groups.values():
                plans.append(exercise(rt.lib, kernels, 1, [dict(x=X, y=Y)], [group[(fn,)]], data))
    expected = {c["id"] for c in report["candidates"] if c["backend"] in HOST}
    assert {i for plan in plans for i in plan["hits"]} == expected
    gates = [complex_gate(rt.lib, kernels, g) for g in groups.values()] if name == "hadamard" else []
    return plans, gates


def negative(out, tool, flags):
    path = out/"unsupported.aeth"
    path.write_text("pub fn float64(a:f64,b:f64)->f64 { a*a+b*b }\n"
                    "pub fn shift(a:u32,b:u32)->u32 { a << b }\n"
                    "pub fn wide(a:u32,b:u32)->u32 { a >> 32 }\n")
    results = {}

    def reject(label, text, *options, source=SOURCE):
        work = out/label
        cmd = [tool, "inspect-ir", source, *flags, "--output", work, *options]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        assert p.returncode == 2 and text in p.stderr and not (work/"report.json").exists(), (cmd, p.stderr)
        results[label] = p.stderr.strip()

    for name in ("float64", "shift", "wide"):
        reject(name, "shared element type" if name == "float64" else "checked pure, two-input",
               "--functions", name, source=path)
    reject("mixed", "shared element type", "--functions", "probability,remap_bits")
    for name in ("cuda", "webgpu"):
        reject(name, "unknown backend", "--functions", "probability", "--backends", name)
    for name, graph, text in (("forward", [{"function": "h_plus", "x": 0}], "graph reference"),
                              ("orphan", ["h_plus", {"function": "h_minus", "x": "x"}], "unreachable")):
        file = out/(name+".json")
        file.write_text(json.dumps(graph))
        reject(name, text, "--graph", file)
    return results


def paired_labels(tool, flags, out, rt, devices):
    # AC1 shuffles both arms within each round and checks a separate input
    # after calibration. Cache only local objects, never trial measurements.
    rows = []
    backends = [*HOST, *(DEVICE if devices else ())]
    if shutil.which("node") and shutil.which("wasm-ld"):
        backends.append("wasm")
    for i in range(5):
        work = out/("pair-%d" % i)
        cmd = [tool, "tune", SOURCE, *flags, "--functions", ",".join(GRAPHS["labels"]),
               "--level", "O2", "--symbol", "labels", "--backends", ",".join(backends),
               "--cache", out/"objects", "--sizes", "4097", "--warmup", "5", "--rounds", "101",
               "--seed", str(7129+i), "--require-all", "-o", work]
        subprocess.run(cmd, check=True, timeout=90)
        doc = json.loads((work/"report.json").read_bytes())
        inspect(work, rt, doc)
        assert doc["graph"] == validate_graph(GRAPHS["labels"]) and not doc["rejections"]
        assert doc["validation"]["refused_without_fallback"] and doc["validation"]["reason"] == -201
        shape = doc["shapes"]["4097"]
        assert shape["profile_source"] == "measured" and shape["seed"] == 7129+i
        linked = shape["execution"]
        assert linked["selected"]["selection"] == 1 and linked["portable"]["selection"] == 0
        for arm in linked.values():
            assert arm["verification"]["bitwise"] and len(arm["timing"]["samples_ns"]) == 101
        ids = [step["id"] for step in shape["plan"]["steps"] if step["id"]]
        by_id = {c["id"]: c for c in doc["candidates"]}
        assert sum(len(by_id[j]["functions"]) for j in ids) == 2
        selected = linked["selected"]["runtime"]
        assert selected["calls"] == sum(by_id[j]["domain"] == 0 for j in ids)
        assert selected["dispatches"] + selected["calls"] == len(ids)
        assert linked["portable"]["runtime"]["calls"] == 2
        fused = {j: shape["measurements"][str(j)]["p50_ns"] for j, c in by_id.items()
                 if c["backend"] in HOST and len(c["functions"]) == 2}
        # Never divide an end-to-end linked measurement by a raw kernel time.
        gap = (fused[ids[0]] / min(fused.values()) - 1 if len(ids) == 1 and ids[0] in fused else None)
        timing = {k: {m: v["timing"][m] for m in ("p50_ns", "p95_ns")} for k, v in linked.items()}
        ratio = {m: timing["selected"][m]/timing["portable"][m] for m in timing["selected"]}
        rows.append(dict(seed=shape["seed"], selected=[by_id[j]["backend"] for j in ids], ids=ids,
                         report_sha256=digest(work/"report.json"), fused_cpu_ns=fused,
                         raw_fused_gap=gap, linked_ns=timing, selected_over_portable=ratio))
    ratios = {m: [row["selected_over_portable"][m] for row in rows] for m in ("p50_ns", "p95_ns")}
    result = dict(rows=rows, metrics="selected over portable, one shape, paired within each AC1 process",
                  scope="linked u32 labels, no program-wide or energy inference", elements=4097,
                  ratios={m: dict(median=median(v), low=min(v), high=max(v)) for m, v in ratios.items()})
    (out/"pairs.json").write_text(json.dumps(result, indent=2)+"\n")
    print(result["ratios"])


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--sdk", type=Path, required=True, help="SDK containing composite/")
    cli.add_argument("--work-dir", type=Path, required=True)
    cli.add_argument("--compiler", type=Path)
    cli.add_argument("--sysroot", type=Path)
    cli.add_argument("--devices", action="store_true", help="exercise available u32 Metal/Vulkan providers")
    cli.add_argument("--calibrate-labels", action="store_true", help="run only five paired local 4097-label trials")
    a = cli.parse_args()
    if not __debug__:
        cli.error("run without Python -O")
    sdk = a.sdk.resolve(strict=True)
    kit = sdk/"composite"
    tool = kit/"bin/aether-opt"
    rt = Runtime(kit/"lib"/("libaether_composite.dylib" if sys.platform == "darwin" else "libaether_composite.so"))
    flags = []
    for key in ("compiler", "sysroot"):
        path = getattr(a, key)
        if path:
            flags.extend(["--"+key, path.resolve(strict=True)])
    a.work_dir.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="direct-", dir=a.work_dir.resolve()))
    print(out, flush=True)
    if a.calibrate_labels:
        return paired_labels(tool, flags, out, rt, a.devices)
    result = dict(sdk=str(sdk), source_sha256=digest(SOURCE), lengths=LENGTHS, abi=1,
                  scope="pointwise f32 and u32 only, no full QISA or binary64 lowering",
                  energy="uncalibrated", rejected=negative(out, tool, flags), graphs={})
    for name, raw in GRAPHS.items():
        work = out/name
        graph = out/(name+".json")
        graph.write_text(json.dumps(raw))
        backends = list(HOST)
        if a.devices or name != "labels":
            backends.extend(DEVICE)
        if shutil.which("node") and shutil.which("wasm-ld"):
            backends.append("wasm")
        cmd = [tool, "verify", SOURCE, *flags, "--graph", graph,
               "--level", "O2", "--symbol", name, "--backends", ",".join(backends), "-o", work]
        subprocess.run(cmd, check=True, timeout=360)
        doc = json.loads((work/"report.json").read_bytes())
        inspect(work, rt, doc)
        for rejection in doc["rejections"]:
            assert rejection["backend"] in DEVICE, rejection
            assert rejection["reason"] == ("provider or device compiler unavailable" if name == "labels"
                                            else "strict float GPU contract unavailable"), rejection
        if name != "labels":
            assert len(doc["rejections"]) == 2*len(raw) and not any(c["domain"] for c in doc["candidates"])
        host, gates = replay(name, rt, work, doc)
        device = labels(rt, sdk, work, doc) if a.devices and name == "labels" else []
        item = dict(toolchain=doc["toolchain"], graph=doc["graph"], report_sha256=digest(work/"report.json"),
                    attempted=backends, rejections=doc["rejections"], host=host, device=device, split_complex=gates,
                    hit_scope="fixed ACX steps, CPU symbols counted at invocation, device passes from runtime",
                    verified=Counter(c["backend"] for c in doc["candidates"]),
                    wasm="Node separate from ACX" if "wasm" in backends else "node or wasm-ld unavailable")
        result["graphs"][name] = item
        print(name, item["verified"], "host plans", len(host), "device plans", len(device), flush=True)
    (out/"result.json").write_text(json.dumps(result, indent=2)+"\n")


if __name__ == "__main__":
    main()
