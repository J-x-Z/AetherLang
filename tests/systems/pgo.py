#!/usr/bin/env python3
"""Check full-LTO instrumentation, sampled feedback and indirect-call promotion."""
import argparse
import csv
import json
import math
import os
from pathlib import Path
import re

from lto_checks import EX, MASK, lto, require
import pgo_ir

HERE = Path(__file__).resolve().parent
HOST = HERE/"pgo.c"
TRAIN = 65536
SAVE = "-Wl,-save-temps" if lto.MAC else "-Wl,--save-temps"


def oracle(x, n, flip):
    for i in range(n):
        x ^= i
        op = 5 if i % 32 == 1 else 7 if i % 32 == 2 else 17
        if bool(i % 1024) == bool(flip):
            x = (x + op) & MASK
        elif op == 17:
            x = (((x << 11) | (x >> 21))*1664525 + 1013904223) & MASK
        elif op == 5:
            x = int.from_bytes(x.to_bytes(4, "little"), "big")
        else:
            x ^= op
    return x


def execute(run, binary, args, expected):
    x, ns = map(int, run(binary, *args, phase="execute").split())
    require(x == expected and ns >= 0, f"incorrect {binary} {args}: {x} vs {expected}")
    return ns


def kit_options(a, kit, *args):
    opts = []
    for name in ("llvm_bin", "llvm_version", "linker"):
        if value := getattr(a, name):
            opts += ["--"+name.replace("_", "-"), str(value)]
    return lto.parse([str(HERE/"pgo.aeth"), "--name", "QueueKit", "--header", str(EX/"QueueKit.h"),
                      "--compiler", a.compiler, "--host", str(HOST), "--out", str(kit),
                      "--mode", "full", "--require-lto", "--host-arg="+SAVE, *opts, *map(str, args)])


def inspect(run, tools, binary):
    # Read LLD's output *after* whole-program optimization. In the hot arm
    # the direct callee may already have been inlined, so check both forms.
    saved = list(binary.parent.glob(binary.name+".*.opt.bc"))
    require(len(saved) == 1, f"expected one full-LTO optimized module for {binary}")
    ir = run(tools/"llvm-dis", saved[0], "-o", "-", phase="inspect")
    body = re.search(r"^define [^\n]+@dispatch\([^\n]*\n(.*?)^\}", ir, re.M | re.S)
    require(body, f"missing dispatch in {saved}")
    (binary.parent/"dispatch.ll.txt").write_text(body[0]+"\n")
    return dict(executable_bytes=binary.stat().st_size,
                target_guard=bool(re.search(r"icmp (?:eq|ne) ptr .*@aq_step", body[1])),
                indirect_fallback=bool(re.search(r"call .*?%\w+\(", body[1])),
                direct_call=bool(re.search(r"call .*?@aq_step\(", body[1])),
                ir_sha256=lto.digest(saved[0]))


def compile_other(a, run, state, lang, opts, kit):
    """Use one frontend pass and one LLD link, with the same C harness and ABI."""
    kit.mkdir()
    obj, binary = kit/"kernel.o", kit/"host"
    tools = Path(state["llvm_bin"])
    flags = [*state["sdk_flags"], *state["cpu_flags"], "-O3", "-flto=full", *opts.profile]
    if lang == "rust":
        args = [a.rust["rustc_path"], "--edition=2021", "--crate-type=lib", "--emit=llvm-bc",
                "-Copt-level=3", "-Ccodegen-units=1", "-Cpanic=abort", "-Clinker-plugin-lto",
                "-Clto=fat", "-Crelocation-model=pic"]
        if state["cpu"] != "baseline":
            args += ["-Ctarget-cpu="+state["cpu"]]
        run(*args, *lto.rust_profile_flags(run, a.rust, opts), HERE/"pgo_kernel.rs",
            "-o", obj, phase="kernel")
    else:
        source, language = HERE/"pgo_kernel.c", ("c++" if lang == "cpp" else "c")
        if lang == "aether-c":
            source = kit/"kernel.c"
            run(a.compiler, "build", HERE/"pgo.aeth", "--sysroot", lto.ROOT, "--backend", "c", "-O0",
                "-g", "--emit-c", "-o", source, phase="aether")
        if lang in ("direct", "intrinsics"):
            source, language = kit/"kernel.ll", "ir"
            # This trusted fixture is generated here, like the local Aether IR.
            ir, _, _ = lto.prepare(pgo_ir.source(lang == "intrinsics"), a.cpu_ir,
                                   state["target"], False, sample=bool(opts.sample_use))
            source.write_text(ir)
        driver = tools/"clang++" if lang == "cpp" else state["clang"]
        run(driver, *flags, *([] if language == "ir" else ["-I", EX]),
            "-fPIC", "-x", language, "-c", source, "-o", obj, phase="kernel")
    # A .bc suffix would pass an already-instrumented input through the Clang
    # optimizer a second time. A bitcode .o goes directly to the LLD plugin.
    run(state["clang"], *flags, "-I", EX, "-fuse-ld="+state["linker"], SAVE,
        "-Wl,-dead_strip" if lto.MAC else "-Wl,--gc-sections", HOST, obj, "-o", binary, phase="link")
    ir = run(tools/"llvm-dis", obj, "-o", "-", phase="inspect")
    lto.check_target(lto.target(ir), state["target"])
    return binary, lto.profiled_entries(ir).get("aq_step")


def train(run, tools, binary, folder):
    for i, seed in enumerate((17, 0xffffffff)):
        args = (seed, TRAIN, 0)
        run.env["LLVM_PROFILE_FILE"] = str(folder/f"train{i}.profraw")
        execute(run, binary, args, oracle(*args))
    del run.env["LLVM_PROFILE_FILE"]
    merged = folder/"counts.profdata"
    run(tools/"llvm-profdata", "merge", folder/"train0.profraw", folder/"train1.profraw",
        "-o", merged, phase="merge")
    data = run(tools/"llvm-profdata", "show", "--counts", "--ic-targets",
               "--function", "dispatch", merged, phase="inspect")
    (folder/"dispatch-counts.txt").write_text(data+"\n")
    count = re.search(r"\[\s*0,\s*aq_step,\s*(\d+)\s*\]", data)
    require(count and int(count[1]) == 2*(TRAIN-TRAIN//1024), data)
    return int(count[1])


def benchmark(run, out, programs, trials, count, report):
    names = list(programs)
    totals = {name: {0: [], 1: []} for name in names}
    with (out/"samples.csv").open("w", newline="") as f:
        csvout = csv.writer(f)
        csvout.writerow(("trial", "order", "case", "seed", "count", "flip", "checksum", "ns"))
        for trial in range(trials):
            order = names[trial % len(names):]+names[:trial % len(names)]
            if trial & 1:
                order.reverse()
            for flip in [trial & 1, 1-(trial & 1)]:
                args = (0x8101a00 + trial*97, count, flip)
                expected = oracle(*args)
                for index, name in enumerate(order):
                    elapsed = execute(run, programs[name], args, expected)
                    totals[name][flip].append(elapsed)
                    csvout.writerow((trial, index, name, *args, expected, elapsed))
    for name, values in totals.items():
        for flip, samples in values.items():
            report["cases"][name]["reversed" if flip else "hot"] = {
                f"p{p}_ns": sorted(samples)[math.ceil(trials*p/100)-1] for p in (50, 95, 99)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler", default=os.environ.get("AETHC", "aethc-native"))
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--llvm-bin", type=Path)
    p.add_argument("--llvm-version", "--llvm-major")
    p.add_argument("--rustc")
    p.add_argument("--linker")
    p.add_argument("--trials", type=int, default=7)
    p.add_argument("--count", type=int, default=262144)
    a = p.parse_args()
    if not 1 <= a.trials <= 100 or not 1024 <= a.count <= 10000000:
        p.error("--trials must be 1..100 and --count must be 1024..10000000")
    if lto.MAC:
        os.environ.setdefault("MACOSX_DEPLOYMENT_TARGET", "12.0")
    out = a.work_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    require(not any(out.iterdir()), "choose a new or empty --work-dir")
    run = lto.Commands(out/"commands.jsonl", out)
    a.compiler = lto.tool(a.compiler)
    state = lto.publish(kit_options(a, out/"aether-base"))
    tools = Path(state["llvm_bin"])
    require("lld" in state, "select an upstream LLVM/LLD toolchain with --llvm-bin")
    require(lto.tool_version(run(tools/"llvm-profdata", "--version")) == state["llvm_version"],
            "llvm-profdata and Clang must match for this comparison")
    if lto.MAC:
        run.env["SDKROOT"] = state["sdk_flags"][1]
    a.cpu_ir = "attributes #0 = { "+" ".join(state["cpu_attributes"])+" }"
    languages = ["aether", "aether-c", "c", "cpp", "direct", "intrinsics"]
    try:
        rust = lto.rust_driver(run, a.rustc, state["llvm_major"])
    except lto.Incompatible:
        if a.rustc:
            raise
        rust = dict(rustc=None, rust_llvm=None, rust_llvm_version=None)
    if rust["rust_llvm"] == state["llvm_major"]:
        languages.append("rust")
        a.rust = rust
    report = dict(status="running", llvm_version=state["llvm_version"], lld=state["lld"], cpu=state["cpu"],
                  target=state["target"], compiler=state["compiler"], rustc=rust["rustc"],
                  rust_llvm=rust["rust_llvm_version"], rust_paired="rust" in languages,
                  training_calls=TRAIN*2, count=a.count, trials=a.trials, cases={},
                  sample_source="synthetic LLVM text profile, no hardware sampling")
    sample = out/"sample.profdata"
    text = out/"sample.txt"
    text.write_text("aq_step:130944:130944\n 1: 122752\n 2: 4096\n 3: 4096\n")
    run(tools/"llvm-profdata", "merge", "--sample", "--extbinary", text, "-o", sample, phase="merge")
    programs = {}
    for lang in languages:
        folder = out/lang
        folder.mkdir()
        for mode, args in (("base", []), ("generate", ["--profile-generate"]),
                           ("use", ["--profile-use", folder/"counts.profdata"]),
                           ("sample", ["--sample-use", sample])):
            key = lang+"-"+mode
            kit = out/key
            opts = kit_options(a, kit, *args)
            if lang == "aether":
                build = state if mode == "base" else lto.publish(opts)
                binary = kit/"bin/host"
                entries = build.get("profile", {}).get("entries", {}).get("aq_step")
            else:
                binary, entries = compile_other(a, run, state, lang, opts, kit)
            if mode == "generate":
                count = train(run, tools, binary, folder)
                continue
            stats = inspect(run, tools, binary)
            stats["profile_entries"] = entries
            if mode == "use":
                require(entries == count, f"{key}: profile entry count {entries} != {count}")
                stats["trained_calls"] = count
            if mode == "sample":
                require(entries and entries > 0, f"{key}: missing sample profile")
            if lang == "aether":
                require(stats["indirect_fallback"] and stats["target_guard"] == (mode == "use"),
                        f"expected unguarded base and guarded promotion in {key}: {stats}")
            for flip in (0, 1):
                check = (0xff012acd, 16384, flip)
                execute(run, binary, check, oracle(*check))
            programs[key] = binary
            report["cases"][key] = stats
        print(lang, "verified", flush=True)
    bad = out/"unrelated.txt"
    bad.write_text("wrong_function:100:100\n 1: 100\n")
    dest = out/"unrelated"
    try:
        lto.publish(kit_options(a, dest, "--sample-use", bad))
    except lto.Incompatible as exc:
        require("no positive Aether function counts" in str(exc) and not dest.exists(), str(exc))
        report["unrelated_profile"] = "rejected"
    else:
        raise ValueError("an unrelated profile silently succeeded")
    benchmark(run, out, programs, a.trials, a.count, report)
    report["status"] = "ok"
    (out/"results.json").write_text(json.dumps(report, indent=2, sort_keys=True)+"\n")
    print("checked", len(programs), "programs", out/"results.json")


if __name__ == "__main__":
    main()
