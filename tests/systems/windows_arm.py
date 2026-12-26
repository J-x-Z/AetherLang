"""Check explicit Windows ARM64 targets on a POSIX builder. No target runner."""
import argparse
import os
from pathlib import Path
import re
import shlex
import struct

from support import Check, ROOT, TESTS


ARM = "aarch64-pc-windows-gnu"
ALIAS = "aarch64-w64-windows-gnu"
X64 = "x86_64-pc-windows-gnu"
SRC = TESTS / "windows_arm.aeth"


def signature(ir, name):
    return next(line for line in ir.splitlines() if line.startswith(("declare ", "define "))
                and "@" + name + "(" in line)


def check_abi(ir):
    # Clang spells the HFA return as a named struct, Aether as an array.
    # Check the register classes of both returns in the object code below.
    for name, result, kinds in [
        ("_errno", "ptr", []), ("ftell", "i32", ["ptr"]), ("_ftelli64", "i64", ["ptr"]),
        ("QueryPerformanceCounter", "i32", ["ptr"]),
        ("wa_bool", "i1", ["i8", "i16", "i1"]), ("wa_tiny", "i24", ["i64"]),
        ("wa_pair", "[2 x i64]", ["[2 x i64]"]), ("wa_big", "void", ["ptr", "ptr"]),
        ("wa_triple", None, ["[3 x float]"]), ("wa_quad", None, ["[4 x double]"]),
        ("wa_read", None, ["[2 x i64]", "ptr", "double", "..."]),
        ("wa_send", "void", ["ptr", "i64", "[2 x i64]", "[3 x float]", "ptr"]),
    ]:
        line = signature(ir, name)
        prefix, params = line.split("@" + name + "(")
        assert not result or prefix.endswith(result + " "), line
        assert not re.search(r"alignstack|signext|zeroext", line), line
        args = params.rsplit(")", 1)[0].split(", ") if kinds else []
        assert len(args) == len(kinds) and all((v + " ").startswith(k + " ")
                                               for v, k in zip(args, kinds)), line
        if name in ("wa_big", "wa_send"):
            assert "sret(" in args[0] and "align 8" in args[0], line
    call = next(line for line in ir.splitlines() if "call " in line and "@wa_read(" in line)
    assert re.search(r"@wa_read\(.*?, i32 [^,]+, double [^)]+\)", call), call


def check_registers(asm):
    for name, registers in [
        ("wa_pair", "x0 x1"), ("wa_big", "x0 x8"),
        ("wa_triple", "s0 s1 s2"), ("wa_quad", "d0 d1 d2 d3"),
        ("wa_var", "x2 x3 w4 x5"),
    ]:
        body = asm.split("<" + name + ">:", 1)[1].split("\n\n", 1)[0]
        assert all(re.search(r"\b" + reg + r"\b", body) for reg in registers.split()), body
        if name == "wa_var":
            assert re.search(r"IMAGE_REL_ARM64_BRANCH26\s+wa_read", body), body


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", default=os.environ.get("AETHC", "aethc-native"))
    parser.add_argument("--seed", help="also check the independently implemented Rust LLVM seed")
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--cc", default="clang")
    parser.add_argument("--zig", default="zig")
    parser.set_defaults(sdk=None)
    args = parser.parse_args()
    c = Check(args)
    assert ARM in c.run(c.compiler, "--help")
    zig = [args.zig, "cc", "-target", "aarch64-windows-gnu"]
    wrapper = c.out / "zig-arm64-cc"
    wrapper.write_text('#!/bin/sh\nset -eu\ntest "$1" = --target=' + ARM +
                       '\nshift\nexec ' + shlex.join(zig) + ' "$@"\n')
    wrapper.chmod(0o755)

    def emit(path, *flags, target=ARM, source=SRC, cc=args.cc, **kwargs):
        c.run(c.compiler, "build", source, "--sysroot", ROOT, "--target", target,
              *flags, "--cc", cc, "-o", path, **kwargs)
        return c.out / path

    for backend in ("c", "llvm"):
        c.run(c.compiler, "check", SRC, "--sysroot", ROOT, "--target=" + ALIAS, "--backend", backend)
    ref = c.run(args.cc, "--target=" + ARM, "-S", "-emit-llvm", "-x", "c", os.devnull, "-o", "-")
    header = sorted(line for line in ref.splitlines() if line.startswith("target "))
    assert len(header) == 2 and 'target triple = "' + ARM + '"' in header
    for level in ("-O0", "-O2"):
        ir = emit(level[1:] + ".ll", "--emit-llvm", level,
                  target=ALIAS if level == "-O0" else ARM).read_text()
        assert sorted(line for line in ir.splitlines() if line.startswith("target ")) == header
        if level == "-O0":
            check_abi(ir)
    unit = emit("abi.c", "--emit-c")
    c.run(*zig, "-std=c11", "-S", "-emit-llvm", "-O0", unit, "-o", "reference.ll")
    check_abi((c.out / "reference.ll").read_text())
    objects = {}
    if args.seed:
        seed = [args.seed, "build", SRC, "--sysroot", ROOT, "--backend", "llvm"]
        c.run(*seed, "--target", ALIAS, "--emit-llvm", "-O0", "-o", "seed.ll")
        ir = (c.out/"seed.ll").read_text()
        assert sorted(line for line in ir.splitlines() if line.startswith("target ")) == header
        check_abi(ir)
        c.run(*seed, "--target", ARM, "--emit-obj", "-O2", "-o", "seed.obj")
        path = c.out/"seed.obj"
        machine, sections = struct.unpack_from("<HH", path.read_bytes())
        assert machine == 0xaa64 and sections
        check_registers(c.run("llvm-objdump", "-dr", path))
        objects[path.name] = dict(machine=hex(machine), sections=sections, bytes=path.stat().st_size)
    for backend, compiler in [("llvm", args.cc), ("c", wrapper)]:
        for level in ("-O0", "-O2"):
            path = emit(backend + level + ".obj", "--emit-obj", "--backend", backend,
                        level, cc=compiler, target=ALIAS if level == "-O0" else ARM)
            machine, sections = struct.unpack_from("<HH", path.read_bytes())
            assert machine == 0xaa64 and sections
            desc = c.run("llvm-readobj", "--file-headers", "--symbols", "--relocations", path)
            assert "COFF-ARM64" in desc and "IMAGE_REL_ARM64_BRANCH26" in desc
            for symbol in ("QueryPerformanceCounter", "_errno", "ftell", "_ftelli64", "wa_send", "wa_read"):
                assert re.search(r"Name: (?:__imp_)?" + symbol + r"\s", desc), symbol
            if level == "-O2":
                check_registers(c.run("llvm-objdump", "-dr", path))
            objects[path.name] = dict(machine=hex(machine), sections=sections, bytes=path.stat().st_size)

    # Preserve the separate Windows x64 and generic AAPCS64 rules.
    amd = emit("amd.ll", "--emit-llvm", "-O0", target=X64)
    assert "sret(" in signature(amd.read_text(), "wa_pair")
    assert "zeroext i1" in signature(amd.read_text(), "wa_bool")
    linux = emit("linux.ll", "--emit-llvm", "-O0", target="aarch64-unknown-linux-gnu",
                 source=ROOT / "tests/regressions/bootstrap/native_abi/values.aeth")
    assert "alignstack(8)" in signature(linux.read_text(), "native_floats")
    wrong = emit("amd.obj", "--emit-obj", "--backend", "llvm", target=X64)
    assert wrong.read_bytes()[:2] == b"\x64\x86"
    substitute = c.out / "wrong-cc"
    substitute.write_text('#!/bin/sh\nset -eu\nwhile [ "$1" != -o ]; do shift; done\ncp "$SAMPLE" "$2"\n')
    substitute.chmod(0o755)
    prior = c.out / "preserved"
    prior.write_bytes(b"previous artifact")
    for target, sample, mode, error in [
        (ARM, wrong, "--emit-obj", "invalid native output"),
        (X64, c.out / "llvm-O2.obj", "--emit-obj", "invalid native output"),
        (ARM, amd, "--emit-llvm", "wrong or missing hosted target"),
    ]:
        emit(prior, mode, "-O2", target=target, cc=substitute, env={"SAMPLE": str(sample)}, expect=1)
        assert error in c.logs[-1]["stderr"] and prior.read_bytes() == b"previous artifact"
        assert not list(c.out.glob("preserved.tmp.*"))
    for source, message in [
        ('extern "C" {fn ftell(file:*void)->i64;}', "target C ABI"),
        ('struct Empty{} extern "C" {fn bad(v:Empty);}', "zero-sized fields"),
    ]:
        (c.out / "invalid.aeth").write_text(source + "\n")
        c.run(c.compiler, "check", "invalid.aeth", "--target", ARM, "--sysroot", ROOT, expect=1)
        assert message in c.logs[-1]["stderr"]
    emit(prior, expect=1)
    assert "Link with a target SDK" in c.logs[-1]["stderr"] and prior.read_bytes() == b"previous artifact"
    c.save("windows_arm", dict(target=ARM, objects=objects, checks=len(c.logs), target_execution=False))


if __name__ == "__main__":
    main()
