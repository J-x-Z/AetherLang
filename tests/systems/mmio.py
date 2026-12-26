"""Profile the generated 64-register device and retain both LLVM and machine stages."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import statistics
import sys

from support import ROOT, TESTS, Check


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler", default=os.environ.get("AETHC", "aethc-native"))
    p.add_argument("--work-dir", required=True, type=Path)
    p.add_argument("--llvm-bin", required=True, type=Path, help="clang, opt, llc and llvm-objdump")
    p.add_argument("--cpu", default="native")
    p.add_argument("--source", type=Path, default=ROOT, help="optional device source snapshot")
    p.add_argument("--direct-ir", action="store_true", help="generate and compare the optional LLVM accelerator")
    p.add_argument("--direct-arm64", action="store_true",
                   help="assemble and time the optional AArch64 function with native LLVM MC and llvm-objcopy")
    p.add_argument("--peers", action="store_true", help="add the Aether C model and a scalar Rust control")
    p.add_argument("--previous", type=Path, help="earlier mmio.py output for ABI 1 cross-link tests")
    args = p.parse_args()
    if args.direct_arm64 and (platform.machine().lower() not in ("aarch64", "arm64")
                              or sys.platform not in ("darwin", "linux") or sys.byteorder != "little"):
        p.error("--direct-arm64 requires a little-endian native arm64 Darwin or Linux host")
    args.sdk = None
    t = Check(args)
    out, src = t.out, args.source.resolve(strict=True)
    tools = args.llvm_bin.resolve(strict=True)
    cpu_flag = "-march=" if platform.machine() in ("x86_64", "amd64") else "-mcpu="
    command = [str(tools/"clang"), "--no-default-config", cpu_flag+args.cpu]
    if sys.platform == "darwin":
        command += ["-isysroot", t.run("xcrun", "--sdk", "macosx", "--show-sdk-path").strip()]
    t.run(*command, "-###", "-c", "-x", "c", os.devnull)
    driver = t.logs[-1]["stderr"]
    triple = re.search(r'"-triple" "([^"]+)"', driver)[1]
    cpu = re.search(r'"-target-cpu" "([^"]+)"', driver)[1]
    report = dict(source=str(src), compiler=t.run(t.compiler, "--version").strip(),
                  clang=t.run(*command, "--version").strip(), target=triple, cpu=cpu,
                  host=platform.platform(), compiler_sha256=digest(t.compiler))
    for name in ("llc", "opt", "llvm-objdump"):
        t.run(tools/name, "--version")
    # Capture the exact IR that went into object emission, before clang changes it.
    wrapper = out/"trace-clang"
    wrapper.write_text("""#!/usr/bin/env python3
import json, os, shutil, sys
prefix = %r
args = sys.argv[1:]
with open("invocations.jsonl", "a") as f:
    print(json.dumps(prefix + args), file=f)
if "-c" in args and "ir" in args:
    shutil.copyfile(args[args.index("ir")+1], os.environ["MMIO_RAW"])
if "-c" in args and "c" in args:
    shutil.copyfile(next(arg for arg in args if arg.endswith(".c")), "cbank.raw.c")
os.execv(prefix[0], prefix + args)
""" % command)
    wrapper.chmod(0o700)
    flags = ["--sysroot", ROOT, "-I", src/"stdlib", "--cc", wrapper, "--backend", "llvm", "-O2"]
    generator = src/"tools/systems/main.aeth"
    t.run(t.compiler, "build", generator, *flags, "-o", out/"generator")
    schema = json.loads((src/"examples/systems/devices/console.json").read_bytes())
    schema.update(name="bank", features=0, required=0, registers=[
        dict(name=f"r{i}", offset=i*4, width=4, role="storage", access="rw") for i in range(64)])
    (out/"bank.json").write_text(json.dumps(schema))
    ir_flags = ["--direct-ir"] if args.direct_ir else []
    arm_flags = ["--direct-arm64", sys.platform] if args.direct_arm64 else []
    t.run(out/"generator", "generate", "bank.json", "--out", "bank", *ir_flags, *arm_flags)
    sources = {"model": out/"bank/device.aeth", "runtime": src/"stdlib/sys_device.aeth"}
    if args.direct_ir:
        sources["direct"] = out/"bank/device.ll"
    report["hashes"] = {str(path): digest(path) for path in
                        [*sources.values(), *(src/"tools/systems").glob("*.aeth"),
                         *(src/"stdlib").glob("sys_device*.aeth"), TESTS/"device_bench.c",
                         TESTS/"mmio_checked.c", TESTS/"mmio_cases.c", TESTS/"mmio.py"]}
    for name, source in sources.items():
        raw, opt = name+".raw.ll", name+".opt.ll"
        if name=="direct":
            shutil.copyfile(source, out/raw)
            t.run(*command, "-O2", "-c", raw, "-o", "direct.o")
            t.run(*command, "-O2", "-S", "-emit-llvm", raw, "-o", "direct.clang.ll")
        else:
            t.run(t.compiler, "build", source, *flags, "--emit-obj", "-o", out/(name+".o"),
                  env={"MMIO_RAW": str(out/raw)})
            t.run(t.compiler, "build", source, *flags, "--emit-llvm", "-o", out/(name+".clang.ll"))
        target = ["-mtriple="+triple, "-mcpu="+cpu]
        t.run(tools/"opt", *target, "-passes=default<O2>", "-verify-each", "-S", raw, "-o", opt)
        for stage in ("finalize-isel", "block-placement"):
            t.run(tools/"llc", *target, "-O2", "-stop-after="+stage, opt, "-o", name+"."+stage+".mir")
        t.run(tools/"llc", *target, "-O2", opt, "-o", name+".s")
    bench = [*command, "-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", "bank",
             "-I", src/"runtime/systems", "-DAETHER_MMIO_CHECKED"]
    extra = []
    if args.direct_ir:
        bench.append("-DAETHER_DIRECT_IR")
        extra.append("direct.o")
    if args.direct_arm64:
        asm, metadata = out/"bank/device.s", out/"bank/device.arm64.json"
        candidate = json.loads(metadata.read_bytes())
        assert candidate["symbol"]=="avd_bank_mmio_arm64" and candidate["abi"]==1
        candidate["llvm_mc"] = t.run(tools/"llvm-mc", "--version").splitlines()[0]
        t.run(tools/"llvm-mc", "-triple="+triple, "-filetype=obj", asm, "-o", "arm64.o")
        disasm = t.run(tools/"llvm-objdump", "-dr", "arm64.o")
        assert "asdev_selected" in disasm
        (out/"arm64.dis").write_text(disasm)
        section = "__TEXT,__text" if sys.platform=="darwin" else ".text"
        t.run(tools/"llvm-objcopy", "--dump-section="+section+"=arm64.bin", "arm64.o")
        candidate["text_bytes"] = (out/"arm64.bin").stat().st_size
        assert candidate["text_bytes"]==candidate["instructions"]*4
        report["arm64"] = candidate
        report["hashes"].update({str(path): digest(path) for path in
                                 (asm, metadata, out/"arm64.o", out/"arm64.bin")})
        bench.append("-DAETHER_DIRECT_ARM64")
        extra.append("arm64.o")
    if args.peers:
        (out/"cbank.json").write_text(json.dumps(dict(schema,name="cbank")))
        t.run(out/"generator", "generate", "cbank.json", "--out", "cbank")
        cflags = ["c" if flag=="llvm" else flag for flag in flags]
        t.run(t.compiler, "build", out/"cbank/device.aeth", *cflags, "--emit-obj", "-o", out/"cbank.o")
        bench.extend(["-I", ".", "-DAETHER_MMIO_PEERS"])
        extra.extend(["cbank.o", "mmio_checked.o"])
        report["rustc"] = t.run("rustc", "-vV").strip()
        assert cpu in [line.split()[0] for line in t.run("rustc", "--print", "target-cpus").splitlines() if line.strip()]
        shutil.copyfile(TESTS/"mmio_checked.rs", out/"mmio_checked.rs")
        t.run("rustc", "--edition=2021", "-A", "dead_code", "-C", "opt-level=2", "-C", "panic=abort",
              "-C", "target-cpu="+cpu, "--crate-type=lib", "--emit=obj,llvm-ir,asm", "mmio_checked.rs")
        assert ('"target-cpu"="'+cpu+'"') in (out/"mmio_checked.ll").read_text()
        report["hashes"].update({str(path):digest(path) for path in
                                 (out/"cbank/device.aeth",out/"cbank.raw.c",out/"mmio_checked.rs")})
    pairs = {"current": ["model.o", "runtime.o"]}
    prev_args = []
    if args.previous:
        previous = args.previous.resolve(strict=True)
        assert (previous/"bank.json").read_bytes()==(out/"bank.json").read_bytes()
        pairs["old-model"] = [previous/"model.o", "runtime.o"]
        pairs["old-runtime"] = ["model.o", previous/"runtime.o"]
        prev_args = ["--previous", str(previous)]
    snapshot = None
    for name, pair in pairs.items():
        t.run(*bench, TESTS/"mmio_cases.c", *pair, *extra, "-o", name)
        value = bytes.fromhex(t.run(out/name))
        assert len(value)==592 and (snapshot is None or value==snapshot)
        snapshot = value
    (out/"state.avd1").write_bytes(snapshot)
    report["snapshot_sha256"] = digest(out/"state.avd1")
    report["differentially_tested"] = list(pairs)
    t.run(*bench, TESTS/"mmio_checked.c", "-S", "-emit-llvm", "-o", "checked.ll")
    bench.append(TESTS/"device_bench.c")
    t.run(*bench, "-S", "-emit-llvm", "-o", "bench.ll")
    t.run(*bench, TESTS/"mmio_checked.c", "model.o", "runtime.o", *extra, "-o", "bench")
    (out/"linked.s").write_text(t.run(tools/"llvm-objdump", "-d", "--no-show-raw-insn", "bench"))
    raw = t.run(out/"bench")
    (out/"samples.csv").write_text("trial,mode,accesses,elapsed_ns\n"+raw)
    samples = {}
    for trial, mode, n, dt in csv.reader(raw.splitlines()):
        series = samples.setdefault(mode, [])
        assert int(trial) == len(series) and int(n) == 524288 and int(dt) > 0
        series.append(int(dt)/int(n))
    expected = {"lookup", "static", "c_bank", "c_checked"}
    if args.direct_ir:
        expected.add("direct_ir")
    if args.direct_arm64:
        expected.add("direct_arm64")
    if args.peers:
        expected.update(["aether_c", "rust_checked"])
    assert set(samples) == expected and all(len(x) == 31 for x in samples.values())
    report["median_ns_per_access"] = {k: round(statistics.median(v), 4) for k, v in samples.items()}
    report["p95_ns_per_access"] = {k: round(sorted(v)[29], 4) for k, v in samples.items()}
    report["min_max_ns_per_access"] = {k: [round(min(v), 4), round(max(v), 4)] for k, v in samples.items()}
    invocations = [json.loads(line) for line in (out/"invocations.jsonl").read_text().splitlines()]
    assert len(invocations)==5+int(args.peers)
    assert all(argv[:len(command)]==command and "-O2" in argv for argv in invocations)
    if args.direct_arm64:
        ir_flags.append("--direct-arm64")
    if args.peers:
        ir_flags.append("--peers")
    report["replay"] = shlex.join([sys.executable, "-B", str(TESTS/"mmio.py"), "--compiler",
                                  str(t.compiler), "--source", str(src), "--llvm-bin", str(tools),
                                  "--cpu", args.cpu, "--work-dir", str(out)+"-replay", *ir_flags, *prev_args])
    t.save("mmio", report)


if __name__ == "__main__":
    main()
