#!/usr/bin/env python3
"""Check AC1 instruction semantics. Do not link, map or run the tested objects."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import struct
import subprocess
import sys

from arm64 import ROOT, TESTS, extra, fixtures, programs

sys.path.insert(0, str(ROOT / "tools/verify"))
import ac_arm64 as isa


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(*args, work):
    subprocess.run(list(map(str, args)), check=True, cwd=work, timeout=180,
                   env=dict(os.environ, TMPDIR=str(work)))


def prepare(a, work):
    items = [*programs(), *extra()]
    fixtures(work, items, arm=True)
    if a.objects:
        src = a.objects.resolve(strict=True)
        if (src / "jobs.bin").read_bytes() != (work / "jobs.bin").read_bytes():
            raise isa.Unsupported("jobs.bin differs from arm64.py fixtures")
        return src
    # As in arm64.py, build just the trusted generator; assemble to .o and
    # stop. The reference and every negative case below are interpreted.
    gen = work / "arm-generator"
    run(Path(shutil.which(a.compiler) or a.compiler).resolve(strict=True), "build",
        TESTS / "arm_driver.aeth", "--sysroot", ROOT, "-I", ROOT / "tools/composite",
        "--backend", "llvm", "-O2", "-o", gen, work=work)
    for index, (name, triple) in enumerate((("darwin", "arm64-apple-macosx12"),
                                           ("linux", "aarch64-linux-musl")), 1):
        run(gen, "jobs.bin", name + ".s", index, work=work)
        run(a.clang, "-target", triple, "-c", name + ".s", "-o", name + ".o", work=work)
    return work


def negative(fn, cls, reason):
    try:
        fn()
    except cls as exc:
        if reason in str(exc):
            return str(exc)
        raise
    raise isa.Mismatch("negative control escaped: " + reason)


def controls(src, work, raw, jobs, objdump, z3):
    # Flip the integer ADD/SUB opcode bit in a private copy of the ELF file.
    # Reread its disassembly and check the exact single-word change.
    first = raw[0, 4]
    pos = first.index(0x4ea18400)
    data = bytearray((src / "linux.o").read_bytes())
    needle = struct.pack(f"<{len(first)}I", *first)
    if data.count(needle) != 1:
        raise isa.Unsupported("ambiguous uadd machine bytes")
    struct.pack_into("<I", data, data.index(needle) + pos * 4, 0x6ea18400)
    mutant = work / "negative-sub.o"
    mutant.write_bytes(data)
    altered = isa.words(mutant, objdump, len(jobs))
    if altered != {**raw, (0, 4): first[:pos] + (0x6ea18400,) + first[pos+1:]}:
        raise isa.Mismatch("mutation scope")
    code = isa.function(altered[0, 4])
    report = {"change": f"ac_test_0_4+0x{pos*4:x}: 4ea18400 -> 6ea18400",
              "scalar": negative(lambda: isa.compare(jobs[0], code, [7]*5, [3]*5, "separate"),
                                 isa.Mismatch, "element 0")}
    if z3:
        report["smt_replay"] = negative(lambda: isa.symbolic(jobs[0], code, 5, z3),
                                        isa.Mismatch, "element ")

    def changed(source, instruction, replacement, n=1):
        words = list(source)
        decoded = isa.function(words)
        pc = next(i for i, op in enumerate(decoded) if op == instruction)
        words[pc] = replacement
        return isa.execute(isa.function(words), [1]*n, [2]*n, "separate")

    narrow = ("load", 0, 0, 1)
    for name, insn, replacement, cls, reason in (
        ("overread", narrow, 0x3dc00000, isa.Mismatch, "load outside"),
        ("overwrite", ("store", 0, 2, 1), 0x3c810440, isa.Mismatch, "store outside"),
        ("callee_saved", narrow, 0xbd400008, isa.Unsupported, "callee-saved"),
        ("uninitialized", narrow, 0xd503201f, isa.Mismatch, "uninitialized v0"),
        ("unsupported", narrow, 0xffffffff, isa.Unsupported, "instruction"),
        ("outside", narrow, 0xb4800003, isa.Unsupported, "branch outside"),
    ):
        report[name] = negative(lambda: changed(first, insn, replacement), cls, reason)
    spill = raw[11, 4]
    decoded = isa.function(spill)
    pop = next(op for op in decoded if op[0] == "pop")
    slot = next(op for op in decoded if op[0] == "spill")
    report["stack"] = negative(lambda: changed(spill, pop, 0xd503201f), isa.Mismatch, "unrestored")
    report["extent"] = negative(lambda: changed(spill, slot, 0x3dbfffff, 4), isa.Mismatch,
                                "stack access outside")
    report["unwritten"] = negative(lambda: changed(spill, slot, 0x3dc003ff, 4), isa.Mismatch,
                                   "uninitialized spill")
    return report


def data(n):
    edges = [0, 0x80000000, 1, 0x80000001, 0x007fffff, 0x00800000, 0x7f7fffff,
             0xff7fffff, 0x7f800000, 0xff800000, 0x7fc00011, 0x7f800001, 0xffffffff,
             0x3f800000, 0xbf800000, 0x3f800001, 0x3f7fffff]
    r = random.Random(0xac104)
    return [row + [r.getrandbits(32) for _ in range(n - len(row))]
            for row in (edges, edges[7:] + edges[:7])]


def verify(a, work):
    src = prepare(a, work)
    objdump = Path(shutil.which(a.objdump) or a.objdump).resolve(strict=True)
    programs_all = isa.jobs(src / "jobs.bin")
    raw = isa.words(src / "linux.o", objdump, len(programs_all))
    darwin = isa.words(src / "darwin.o", objdump, len(programs_all))
    if raw != darwin:
        raise isa.Unsupported("Linux/Darwin function words differ; validate these objects separately")
    code = {key: isa.function(words) for key, words in raw.items()}
    lengths = [*range(18), 23, 31, 32, 33, 65, 127, 257]
    x, y = data(max(lengths))
    report = dict(artifacts={p: digest(src / p) for p in ("jobs.bin", "linux.o", "darwin.o")},
                  objdump=subprocess.check_output([objdump, "--version"], text=True, timeout=10).splitlines()[0],
                  functions=len(code), jobs=len(programs_all), identical_text=True,
                  words=sum(map(len, raw.values())), lengths=lengths, aliases=list(isa.LAYOUTS),
                  differential=isa.differential(programs_all, code, lengths, x, y),
                  smt={"status": "Unverified"}, f32="Differentially Tested")
    z3 = None
    if a.smt:
        try:
            import z3
        except ImportError as exc:
            raise isa.Unsupported("--smt needs local z3 Python bindings") from exc
        count = queries = 0
        for (i, width), function in code.items():
            job = programs_all[i]
            if job.dtype != isa.U32:
                continue
            count += 1
            for n in range(1, 2 * width + 2):
                for layout in isa.LAYOUTS:
                    try:
                        isa.symbolic(job, function, n, z3, layout)
                    except (isa.Unsupported, isa.Mismatch) as exc:
                        raise type(exc)(f"ac_test_{i}_{width} n={n} {layout}: {exc}") from exc
                    queries += 1
        report["smt"] = dict(status="unsat", scope="U32 values, n=1..2*width+1, five fixed layouts",
                             functions=count, queries=queries, version=z3.get_version_string())
    report["negative"] = controls(src, work, raw, programs_all, objdump, z3)
    report["status"] = "ok"
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--objects", type=Path, help="existing tests/composite/arm64.py output")
    source.add_argument("--compiler", help="build the local trusted generator only")
    p.add_argument("--clang", default="clang")
    p.add_argument("--objdump", default="llvm-objdump")
    p.add_argument("--smt", action="store_true", help="require local Z3 for bounded U32 checks")
    p.add_argument("--work-dir", type=Path, required=True)
    a = p.parse_args()
    work = a.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    if any(work.iterdir()):
        p.error("choose an empty --work-dir")
    try:
        report = verify(a, work)
    except (isa.Unsupported, isa.Mismatch) as exc:
        report = {"status": type(exc).__name__, "reason": str(exc)}
    (work / "results.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps(report, sort_keys=True))
    if report["status"] != "ok":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
