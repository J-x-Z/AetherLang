"""Independent host, instruction and compatibility checks for the LTO example."""
import csv
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"scripts"))
import systems_lto as lto

EX = ROOT/"examples/systems/lto"
LANG = {"c": "c", "cpp": "cpp", "rust": "rs", "swift": "swift"}
MASK = (1 << 32)-1
WORDS = 8191


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def oracle(seed, count, rounds):
    x = seed
    for i in range(count):
        x ^= i
        x = ((((x << 11) | (x >> 21))*1664525) + 1013904223) & MASK
    words = [seed ^ ((i * 2654435761) & MASK) for i in range(WORDS)]
    for r in range(rounds):
        salt = (seed+r) & MASK
        for i, q in enumerate(words):
            v = (q ^ salt).to_bytes(4, "big")
            words[i] = (int.from_bytes(v, "little")+i*33) & MASK
    h = 0
    for q in words:
        h = (h*31 + q) & MASK
    return x, h


def check(run, binary, args, expected, tag=71017):
    line = run(binary, *args, phase="execute")
    build, step, batch, scalar_ns, batch_ns = map(int, line.split())
    require((build, step, batch) == (tag, *expected), f"{binary} output mismatch: {line}")
    return dict(step=step, batch=batch, scalar_ns=scalar_ns, batch_ns=batch_ns)


def config(a, out, *extra):
    return lto.parse([str(EX/"queue.aeth"), "--header", str(EX/"QueueKit.h"), "--name", "QueueKit",
                      "--compiler", a.compiler, "--intrinsics", "--out", str(out), *map(str, extra)])


def integrations(run, out, sdk):
    consumer = out/"consumer"
    shutil.copytree(EX, consumer)
    run.env.update(AETHER_LTO_SDK=str(sdk), CARGO_NET_OFFLINE="true",
                   CARGO_TARGET_DIR=str(out/"cargo"), CARGO_BUILD_JOBS="1")
    checks = {}
    jobs = []
    if shutil.which("cmake"):
        cm = out/"cmake"
        run("cmake", "-S", consumer, "-B", cm, "-DCMAKE_BUILD_TYPE=Release",
            "-DCMAKE_PREFIX_PATH="+str(sdk), phase="cmake")
        run("cmake", "--build", cm, "--parallel", 1, phase="cmake")
        jobs.extend([("cmake-c", cm/"queue-c"), ("cmake-cpp", cm/"queue-cpp")])
    else:
        checks["cmake"] = "skipped: no cmake"
    if shutil.which("swift"):
        pm = out/"spm"
        run("swift", "build", "--package-path", consumer, "-c", "release", "-j", 1,
            "--disable-dependency-cache", "--manifest-cache", "none",
            "--cache-path", out/"swift-cache", "--scratch-path", pm,
            "--security-path", out/"swift-security", "--config-path", out/"swift-config", phase="spm")
        jobs.append(("swiftpm", pm/"release/queue-swift"))
    else:
        checks["swiftpm"] = "skipped: no swift"
    if shutil.which("cargo"):
        run("cargo", "build", "--manifest-path", consumer/"Cargo.toml", "--offline",
            "--release", "-j", 1, phase="cargo")
        jobs.append(("cargo", out/"cargo/release/queue-client"))
    else:
        checks["cargo"] = "skipped: no cargo"
    args = (0xfffffff9, 32769, 9)
    expected = oracle(*args)
    for name, binary in jobs:
        checks[name] = check(run, binary, args, expected)
    return checks


def compatibility(a, run, out, working):
    out.mkdir()
    host = out/"partner.c"
    host.write_text('#include <QueueKit.h>\nextern unsigned partner(unsigned);\n'
                    'int main(void) {return partner(19) == 40 && aq_version() == 1 ? 0 : 1;}\n')
    source = out/"extra.c"
    source.write_text("unsigned partner(unsigned n) {return 2*n+2;}\n")
    native, bc, wrong = (out/p for p in ("extra.o", "extra.bc", "other.bc"))
    cc = working["clang"]
    run(cc, "-O3", "-fPIC", "-c", source, "-o", native)
    run(cc, "-O3", "-emit-llvm", "-c", source, "-o", bc)
    foreign = "x86_64-unknown-linux-gnu" if platform.machine() in ("arm64", "aarch64") else "aarch64-unknown-linux-gnu"
    run(cc, "-target", foreign, "-O3", "-emit-llvm", "-c", source, "-o", wrong)
    cases = {}
    def attempt(name, bitcode, *flags):
        c = config(a, out/name, "--host", host, "--mode", "thin", "--import-bc", bitcode,
                   "--import-object", native, *flags)
        data = lto.publish(c)
        run(c.out/"bin/host", phase="execute")
        cases[name] = {"selected": data["mode"], "reason": data.get("fallback")}
        return data
    good = attempt("import", bc)
    if working["mode"] == "thin":
        require(good["mode"] == "thin" and len(good["bitcode"]) == 2, cases)
    for key, src, flags in [("target", wrong, []), ("missing-tools", bc, ["--llvm-bin", out/"missing"]),
                            ("missing-linker", bc, ["--linker", out/"missing-ld"])]:
        data = attempt(key, src, *flags)
        require(data["mode"] == "static" and data.get("fallback"), cases)
    if working["mode"] == "thin":
        require("target or layout mismatch" in cases["target"]["reason"], cases)
        rust = out.parent/"rust-thin/build.json"
        if rust.exists():
            newer = json.loads(rust.read_text())
            if newer["mode"] == "thin" and newer["llvm_major"] != working["llvm_major"]:
                # Same architecture, different LLVM generation. Use an actual
                # producer from another host build, never a hand-edited header.
                other = out/"other-version.bc"
                run(newer["emitter"], "-O3", "-emit-llvm", "-c", source, "-o", other)
                mismatch = attempt("version", other)
                require(mismatch["mode"] == "static" and mismatch.get("fallback"), cases)
    for name, flags in [("strict", ["--require-lto", "--import-object", native]), ("no-native", [])]:
        dest = out/name
        try:
            lto.publish(config(a, dest, "--host", host, "--mode", "thin", "--import-bc", wrong, *flags))
        except ValueError as exc:
            require(not dest.exists(), "a rejected input was published")
            cases[name] = {"selected": "rejected", "reason": str(exc)}
        else:
            raise ValueError("expected incompatible input rejection " + name)
    return cases


def code_size(run, binary):
    text = run("size", "-m" if lto.MAC else "-A", binary, phase="inspect")
    m = re.search(r"(?:Section __text:|\.text)\s+(\d+)", text)
    return int(m[1]) if m else None


def instructions(run, path):
    if not shutil.which("llvm-objdump"):
        return {"skipped": "llvm-objdump unavailable"}
    asm = run("llvm-objdump", "-dr", "--no-show-raw-insn", path, phase="inspect")
    probes = dict(simd_swap=r"\brev32\.(?:16b|8b)|\brev32\s+v", simd_fma=r"\bfmla(?:\.4s|\s+v)",
                  separate_mul=r"\bfmul(?:\.4s|\s+v)", separate_add=r"\bfadd(?:\.4s|\s+v)",
                  vector_conversion=r"\bucvtf(?:\.4s|\s+v)", atomic=r"\b(?:ldaddal|ldaxr|stlxr)\b",
                  rotate=r"\bror\b", select=r"\bcsel\b", prefetch=r"\bprfm\b",
                  pc_relative=r"\badrp\b", copy=r"\b_?memcpy\b", fill=r"\b_?memset\b",
                  stack_reference=r"\[sp[,\]]")
    matches = {}
    for name, pattern in probes.items():
        lines = [line.strip() for line in asm.splitlines() if re.search(pattern, line)]
        matches[name] = dict(count=len(lines), sample=lines[:1])
    return matches


def native(a, run, out, trials):
    out.mkdir()
    report = {}
    for cpu in ("baseline", "native"):
        sdk = out/cpu
        state = lto.publish(config(a, sdk, "--mode", "ffi", "--cpu", cpu))
        archive = sdk/"lib/libQueueKit.a"
        binary = out/("native-"+cpu)
        run(state["clang"], "-std=c11", "-O3", "-ffp-contract=off", "-Wall", "-Wextra", "-Werror",
            "-I", sdk/"include", Path(__file__).with_name("lto_native.c"), archive,
            *(["-lm"] if not lto.MAC else []), "-o", binary, phase="native-check")
        result = run(binary, trials, phase="native-run")
        names = ("case", "trial", "words", "repetitions", "elapsed_ns", "result")
        (out/(cpu+".csv")).write_text(",".join(names)+"\n"+result+"\n")
        rows = list(csv.DictReader(io.StringIO(result), fieldnames=names))
        require(len(rows) == 1+10*trials and rows[0]["case"] == "rounding" and int(rows[0]["result"]) > 0,
                "native result count or floating-point oracle mismatch")
        matches = instructions(run, archive)
        pic = {"shared": state["archive"], "executable_pie": None}
        if lto.MAC:
            pic["executable_pie"] = "PIE" in run("otool", "-hv", binary, phase="inspect")
        report[cpu] = dict(cpu_attributes=state["cpu_attributes"], target=state["target"], pic=pic,
                           different_roundings=int(rows[0]["result"]), instructions=matches)
        if cpu == "native" and platform.machine() in ("arm64", "aarch64") and "skipped" not in matches:
            require(all(matches[k]["count"] > 0 for k in ("simd_swap", "simd_fma", "separate_mul", "separate_add")),
                    "ARM64 probe did not emit the expected SIMD instructions")
    (out/"instructions.json").write_text(json.dumps(report, indent=2)+"\n")
    return report
