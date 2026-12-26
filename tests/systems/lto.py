#!/usr/bin/env python3
"""Interleaved cross-language FFI, static, ThinLTO, Full LTO and native baselines."""
import argparse
import csv
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import sys
import time

from lto_checks import (EX, LANG, WORDS, check, code_size, compatibility, config,
                        integrations, lto, native, oracle, require)


def quantiles(values):
    values = sorted(values)
    return {f"p{p}": values[math.ceil(len(values)*p/100)-1] for p in (50, 95, 99)}


def local(run, language, source, binary):
    if language == "rust":
        run("rustc", "--edition=2021", "-C", "opt-level=3", "-C", "codegen-units=1",
            "--cfg", "reference", source, "-o", binary, phase="reference")
    elif language == "swift":
        run("swiftc", "-O", "-D", "REFERENCE", source, "-module-cache-path", run.tmp/"swift",
            "-o", binary, phase="reference")
    else:
        run("clang++" if language == "cpp" else "clang", "-O3", "-DREFERENCE", source,
            "-o", binary, phase="reference")


def analyze(run, binary, lang, mode):
    nm = run("nm", binary, phase="inspect")
    symbols = sorted(set(re.findall(r"\b_?(aq_\w+)$", nm, re.M)))
    result = dict(exe_bytes=binary.stat().st_size, text_bytes=code_size(run, binary),
                  symbols=symbols, hash=lto.digest(binary))
    if mode == "ffi":
        image = binary.parents[1]/"lib"/("libQueueKit.dylib" if lto.MAC else "libQueueKit.so")
        result.update(shared_bytes=image.stat().st_size, shared_text_bytes=code_size(run,image))
        if lto.MAC:
            require("@rpath/libQueueKit.dylib" in run("otool", "-L", binary, phase="inspect"),
                    "FFI comparison did not use the dynamic library")
    if lang == "cpp" and shutil.which("llvm-objdump"):
        code = run("llvm-objdump", "-d", "--no-show-raw-insn", binary, phase="inspect")
        route = re.search(r"<_?aq_route>:\n(.*?)(?:\n\n|\Z)", code, re.S)
        result["route"] = (dict(indirect=bool(re.search(r"\b(?:blr|br)\s+x|\b(?:jmp|call)q?\s+\*", route[1])),
                                sample=route[1].strip().splitlines()[:18]) if route else None)
    return result


def build_host(a, run, out, language, mode, args, expected):
    path = out/f"{language}-{mode}"
    work = out/"clients"/path.name
    work.mkdir(parents=True)
    host = work/("host."+LANG[language])
    shutil.copyfile(EX/host.name, host)
    if language == "cpp":
        shutil.copyfile(EX/"host.c", work/"host.c")
    info = dict(language=language, requested=mode, mode=mode)
    if mode == "reference":
        path.mkdir()
        binary = path/"host"
        before = time.perf_counter_ns()
        local(run, language, host, binary)
        info["build_ns"] = time.perf_counter_ns()-before
    else:
        cache = work/"cache"
        opts = config(a, path, "--host", host, "--mode", mode, "--cache", cache)
        state = lto.publish(opts)
        info.update(mode=state["mode"], build_ns=state["build_ns"], build_phases=state["phase_ns"],
                    archive_bytes=(path/state["archive"]).stat().st_size,
                    fallback=state.get("fallback"), llvm_major=state["llvm_major"])
        binary = path/"bin/host"
    check(run, binary, args, expected)
    info.update(analyze(run, binary, language, info["mode"]))
    # A real one-token host edit preserves outputs except for the build stamp.
    # Reuse exactly the same ABI library and ThinLTO cache for the second link.
    text = host.read_text()
    require(text.count("71017") == 1, "missing edit marker")
    host.write_text(text.replace("71017", "71018"))
    changed = binary.with_name("relinked")
    before = time.perf_counter_ns()
    if mode == "reference":
        local(run, language, host, changed)
    else:
        lto.link_host(opts, run, path, state, state["mode"], host, changed, phase="incremental")
    info["incremental_ns"] = time.perf_counter_ns()-before
    check(run, changed, args, expected, 71018)
    if mode == "thin":
        info["cache_bytes_after_relink"] = sum(f.stat().st_size for f in cache.rglob("*") if f.is_file())
    return binary, info


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler", default=os.environ.get("AETHC", "aethc-native"))
    p.add_argument("--work-dir", required=True, type=Path)
    p.add_argument("--quick", action="store_true", help="three small timing rounds")
    p.add_argument("--trials", type=int, default=9)
    p.add_argument("--languages", nargs="+", choices=sorted(LANG))
    p.add_argument("--integrations", action="store_true", help="also build offline Cargo, CMake and SwiftPM consumers")
    a = p.parse_args()
    if not 1 <= a.trials <= 100:
        p.error("--trials must be 1..100")
    out = a.work_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        p.error("choose a new or empty --work-dir")
    if lto.MAC:
        os.environ.setdefault("MACOSX_DEPLOYMENT_TARGET", "12.0")
    tmp = out/"tmp"
    tmp.mkdir()
    run = lto.Commands(out/"commands.jsonl", tmp)
    trials, count, rounds = (3, 50000, 17) if a.quick else (a.trials, 500000, 256)
    available = {"c": "clang", "cpp": "clang++", "rust": "rustc", "swift": "swiftc"}
    report = dict(status="running", platform=platform.platform(), machine=platform.machine(),
                  count=count, words=WORDS, rounds=rounds, trials=trials, clients={}, skipped={},
                  sources={str(f.relative_to(lto.ROOT)):lto.digest(f)
                           for f in [*sorted(EX.glob("*")), *sorted(Path(__file__).parent.glob("lto*")),
                                     *sorted((lto.ROOT/"scripts").glob("systems_lto*.py"))] if f.is_file()})
    if lto.MAC:
        report["cpu"] = run("sysctl", "-n", "machdep.cpu.brand_string")
        report["cache_line"] = int(run("sysctl", "-n", "hw.cachelinesize"))
    def save():
        (out/"results.json").write_text(json.dumps(report, sort_keys=True, indent=2)+"\n")
    save()
    try:
        small = (4294967289, 1031, 3)
        expected = oracle(*small)
        clients = {}
        languages = list(dict.fromkeys(["c", *(a.languages or LANG)]))
        for language in languages:
            if not shutil.which(available[language]):
                if a.languages or language == "c":
                    raise ValueError(f"missing selected driver {available[language]}")
                report["skipped"][language] = "no " + available[language]
                continue
            for mode in ("reference", "ffi", "static", "thin", "full"):
                key = language+"-"+mode
                print("building", key, flush=True)
                binary, info = build_host(a, run, out, language, mode, small, expected)
                report["clients"][key] = info
                clients[key] = binary
                if info.get("fallback"):
                    print("static fallback", key, info["fallback"], flush=True)
                save()
        initial = json.loads((out/"c-thin/build.json").read_text())
        report["compatibility"] = compatibility(a, run, out/"compatibility", initial)
        print("checked imports and fallback", flush=True)
        report["native"] = native(a, run, out/"native", trials)
        print("checked native code generation and FMA rounding", flush=True)
        if a.integrations:
            report["integrations"] = integrations(run, out, out/"c-static")
            print("verified package consumers", flush=True)
        save()
        keys = list(clients)
        raw = {key: [] for key in keys}
        # Compute the independent oracles before timing so the host loop is uninterrupted.
        cases = [((0xfffffffb+i*65537) & 0xffffffff, count, rounds) for i in range(trials)]
        controls = [oracle(*case) for case in cases]
        fields = ["trial", "slot", "language", "requested", "mode", "seed", "steps", "rounds",
                  "words", "step", "batch", "scalar_ns", "batch_ns"]
        with (out/"samples.csv").open("w", newline="") as f:
            writer = csv.DictWriter(f, fields)
            writer.writeheader()
            for i, (case, control) in enumerate(zip(cases, controls)):
                # Rotate and reverse the order to avoid testing one language always first.
                pos = i*7 % len(keys)
                order = keys[pos:]+keys[:pos]
                for slot, key in enumerate(order[::-1] if i%2 else order):
                    info = report["clients"][key]
                    row = check(run, clients[key], case, control)
                    require(min(row["scalar_ns"],row["batch_ns"])>0, "timing below clock resolution")
                    raw[key].append(row)
                    writer.writerow(dict(trial=i, slot=slot, language=info["language"], requested=info["requested"],
                                         mode=info["mode"], seed=case[0], steps=count, rounds=rounds,
                                         words=WORDS, **row))
                f.flush()
        for key, rows in raw.items():
            report["clients"][key].update(scalar_ns_per_step=quantiles([r["scalar_ns"]/count for r in rows]),
                                         batch_ns_per_word=quantiles([r["batch_ns"]/(WORDS*rounds) for r in rows]))
        report["status"] = "passed"
    except Exception as exc:
        report.update(status="failed", error=str(exc))
        raise
    finally:
        save()
    print(out/"results.json")


if __name__ == "__main__":
    main()
