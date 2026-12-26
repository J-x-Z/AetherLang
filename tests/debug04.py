#!/usr/bin/env python3
"""Exercise C and LLVM source maps, Darwin publication and live LLDB stops."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import select
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests/regressions/debug04"
DARWIN = sys.platform == "darwin"


def invoke(argv, *, fail=False, timeout=30, log=None):
    proc = subprocess.run(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          timeout=timeout)
    if log:
        log.write_text(proc.stdout)
    assert (proc.returncode != 0) == fail and proc.returncode >= 0, (argv, proc.returncode, proc.stdout)
    return proc.stdout


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def lldb(binary, commands, log):
    args = [os.environ.get("LLDB", "lldb"), "-b", "-x", binary]
    for command in commands + ["quit"]:
        args.extend(["-o", command])
    return invoke(args, log=log, timeout=90)


BREAKS = ["breakpoint set -f number.aeth -l 3", "breakpoint set -f number.aeth -l 10",
          "breakpoint set -f app.aeth -l 7"]


def darwin_live(binary, commands, log):
    # When debugserver launches an image on removable storage, dyld may
    # block reopening it before main. Start our own child suspended and
    # attach via the normal macOS debugger authorization. Never attach to
    # an unrelated process or run any fixture instruction before LLDB.
    import ctypes as c
    import signal

    def checked(code):
        if code:
            raise OSError(code, os.strerror(code))

    libc = c.CDLL(None)
    attr, pid = c.c_void_p(), c.c_int()
    checked(libc.posix_spawnattr_init(c.byref(attr)))
    try:
        # POSIX_SPAWN_START_SUSPENDED from Darwin sys/spawn.h
        checked(libc.posix_spawnattr_setflags(c.byref(attr), c.c_short(0x0080)))
        argv = (c.c_char_p * 2)(os.fsencode(binary), None)
        env = c.POINTER(c.c_char_p).in_dll(libc, "environ")
        checked(libc.posix_spawn(c.byref(pid), argv[0], None, c.byref(attr), argv, env))
    finally:
        libc.posix_spawnattr_destroy(c.byref(attr))
    child = pid.value
    try:
        text = lldb(binary, [f"process attach -p {child}", *BREAKS, "continue", *commands], log)
    finally:
        # Keep parenthood until waitpid. Reap this fixture even if the
        # debugger times out, gets denied, or stops at an unexpected site.
        done, status = os.waitpid(child, os.WNOHANG)
        if not done:
            try:
                os.kill(child, signal.SIGKILL)
            except ProcessLookupError:
                pass
            _, status = os.waitpid(child, 0)
    assert os.waitstatus_to_exitcode(status) == 0, text
    return text


def live(binary, log, remote=None):
    # Only run on request, using the test binary we just built.
    stops = [
        ("keep", 3, {"value": 5, "copy": 5}, ["main"]),
        ("offset", 10, {"input": 5, "adjusted": 12}, ["outer", "main"]),
        ("keep", 3, {"value": 12, "copy": 12}, ["offset", "outer", "main"]),
        ("resume__poll", 7, {"saved": 14, "resumed": 17}, ["outer", "main"]),
    ]
    commands = []
    if remote:
        commands = [f"gdb-remote {remote}", *BREAKS, "breakpoint set -n done", "continue"]
    elif not DARWIN:
        commands = BREAKS + ["run"]
    for _, _, values, _ in stops:
        names = "|".join(values)
        commands.extend([f'frame variable -r "__({names})$"', "thread backtrace -c 6", "continue"])
    if remote:
        commands += ["register read w0", "process detach"]
    if DARWIN and not remote:
        text = darwin_live(binary, commands, log)
    else:
        text = lldb(binary, commands, log)
    blocks = text.split("(lldb) frame variable -r ")[1:]
    assert len(blocks) == len(stops), text
    for block, (function, line, values, callers) in zip(blocks, stops):
        block = block.split("(lldb) continue")[0]
        file = "app.aeth" if function.endswith("poll") else "number.aeth"
        assert re.search(r"frame #0: .*__" + function + r".* at " + re.escape(file) + f":{line}\\b", block), block
        for key, value in values.items():
            assert re.search(rf"__{key}\s*=\s*{value}\b", block), block
        for depth, caller in enumerate(callers, 1):
            assert re.search(rf"frame #{depth}: .*__{caller}\b", block), block
    if remote:
        final = text.rsplit("(lldb) continue",1)[1]
        assert "stop reason = breakpoint" in final and "app.elf" in final and "done" in final
        assert re.search(r"\bw0\s*=\s*0x0+\b", final), final
    else:
        assert re.search(r"exited with status = 0\b", text), text
    return stops


def emulated(emitted, work):
    # No host debug attachment. Both lowerings may call the freestanding
    # memory primitives for aggregates. The guest requires strict alignment.
    cc=os.environ.get("AETHER_DEBUG_CC","clang")
    ld=os.environ.get("AETHER_DEBUG_LD","ld.lld")
    qemu=os.environ.get("QEMU_AARCH64","qemu-system-aarch64")
    binary=work/"app.elf"
    flags=[cc,"--target=aarch64-unknown-none","-ffreestanding","-mgeneral-regs-only",
           "-mstrict-align","-O0","-fno-omit-frame-pointer"]
    guest=emitted
    if emitted.suffix!=".o":
        guest=work/"guest.o"
        invoke([*flags,"-g","-gdwarf-4","-c",emitted,"-o",guest])
    invoke([*flags,"-c",ROOT/"examples/kernel/memory.c","-o",work/"memory.o"])
    invoke([cc,"--target=aarch64-unknown-none","-c",FIX/"boot.s","-o",work/"start.o"])
    invoke([ld,"-T",FIX/"boot.ld",work/"start.o",guest,work/"memory.o","-o",binary])
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        endpoint="127.0.0.1:"+str(s.getsockname()[1])
    command=[qemu,"-nodefaults","-machine","virt","-cpu","cortex-a72","-accel","tcg",
             "-smp","1","-m","64M","-display","none","-serial","none","-monitor","none",
             "-nic","none","-no-reboot","-kernel",binary,"-S","-gdb","tcp:"+endpoint,
             "-qmp","stdio"]
    with (work/"guest.log").open("wb") as log, subprocess.Popen(command, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,stderr=log) as vm:
        try:
            # A QMP greeting synchronizes startup without probing the GDB connection.
            assert select.select([vm.stdout],[],[],10)[0], "no QMP greeting"
            line=vm.stdout.readline()
            assert line and "QMP" in json.loads(line), (line,vm.poll())
            vm.stdin.write(b'{"execute":"qmp_capabilities"}\n')
            vm.stdin.flush()
            assert "return" in json.loads(vm.stdout.readline())
            stops=live(binary,work/"guest-lldb.log",remote=endpoint)
        finally:
            if vm.poll() is None:
                vm.terminate()
                try:
                    vm.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    vm.kill()
    return dict(target="AArch64 QEMU virt TCG",elf=digest(binary),source=digest(emitted),
                stops=stops,exit_w0=0,host_attachment=False)


def darwin_tests(work, build, program, optimized, checks):
    def bundle(path):
        return path.with_name(path.name + ".dSYM")

    def image(path):
        return bundle(path) / "Contents/Resources/DWARF" / path.name

    def identity(path):
        return digest(path), digest(image(path))

    def uuid(path):
        data = invoke(["xcrun", "dwarfdump", "--uuid", path])
        return re.search(r"UUID: ([A-Fa-f0-9-]+)", data).group(1)

    assert uuid(program) == uuid(image(program)) != uuid(optimized)
    checks.append("matching UUID")
    notes = bundle(program) / "Contents/notes"
    notes.write_text("retain")
    build(program)
    assert notes.read_text() == "retain" and uuid(program) == uuid(image(program))
    checks.append("repeat publication preserves sibling contents")
    old = identity(program)

    # Force a real successful link first, then return a stale image or fail.
    wrapper = work / "cc-wrapper"
    for mode in ("stale", "failure"):
        wrapper.write_text(
            "#!/usr/bin/env python3\nimport pathlib, shutil, subprocess, sys\n"
            f"subprocess.check_call([{os.environ.get('CC', 'clang')!r}, *sys.argv[1:]])\n"
            "p=pathlib.Path(sys.argv[sys.argv.index('-o')+1])\n" +
            (f"shutil.copyfile({str(image(optimized))!r}, pathlib.Path(str(p)+'.dSYM')/"
             "'Contents/Resources/DWARF'/p.name)\n" if mode == "stale" else "sys.exit(37)\n"))
        wrapper.chmod(0o700)
        msg = build(program, "--cc", wrapper, fail=True)
        if mode == "stale":
            assert "no matching Darwin .dSYM" in msg, msg
        assert identity(program) == old
        checks.append(mode + " after link preserves binary and DWARF")

    lock = work / (program.name + ".dSYM.aethc-lock")
    lock.write_text("busy")
    assert "publication lock" in build(program, fail=True)
    assert lock.read_text() == "busy" and identity(program) == old
    lock.unlink()
    checks.append("contended publication refused")

    manual = work / "manual"
    manual.write_text("original")
    bundle(manual).mkdir()
    (bundle(manual) / "contents").write_text("foreign")
    assert "unmanaged" in build(manual, fail=True)
    assert manual.read_text() == "original" and (bundle(manual) / "contents").read_text() == "foreign"
    other = work / "other" / program.name
    other.parent.mkdir()
    bundle(other).symlink_to(bundle(program), target_is_directory=True)
    assert "redirected" in build(other, fail=True)
    assert not other.exists() and bundle(other).is_symlink() and identity(program) == old
    checks.append("unmanaged and redirected bundles untouched")

    # A non-empty directory at the executable destination forces failure
    # after the compiler has already installed the new DWARF image.
    saved = work / "saved-program"
    program.rename(saved)
    program.mkdir()
    keep = program / "keep"
    keep.write_text("untouched")
    try:
        assert "cannot publish" in build(program, "-O2", fail=True)
        assert keep.read_text() == "untouched" and digest(image(program)) == old[1]
    finally:
        keep.unlink()
        program.rmdir()
        saved.rename(program)
    assert identity(program) == old and notes.read_text() == "retain"
    checks.append("rollback after failed executable rename")


def llvm_debug(compiler, roots, work, args, report):
    checks = report["checks"]
    folder = work / "llvm"
    folder.mkdir()

    def build(out, *flags, source=FIX / "app.aeth"):
        diagnostic = invoke([compiler, "build", source, *roots, "-g", *flags, "-o", out])
        assert "invalid debug" not in diagnostic.lower(), diagnostic

    direct = folder / "direct.ll"
    build(direct, "--backend", "llvm", "--emit-llvm", "--cc", folder / "not-installed", "-O0")
    text = direct.read_text()
    for marker in ("!llvm.dbg.cu", "!DILocalVariable", "!DILexicalBlock", "llvm.dbg.declare",
                   "__copy", "__adjusted", "__resume__poll", "__resumed", "number.aeth", "app.aeth"):
        assert marker in text, marker
    assert "@a0_f7__export(" in text and ".aethc.tmp." not in text
    checks.append("direct LLVM debug IR without host tool, ABI symbol preserved")
    plain = folder / "plain.ll"
    invoke([compiler, "build", FIX / "app.aeth", *roots, "--emit-llvm", "-o", plain])
    assert "!dbg" not in plain.read_text() and "llvm.dbg" not in plain.read_text()
    fast = folder / "fast.ll"
    build(fast, "--emit-llvm", "-O2")
    assert "isOptimized: true" in fast.read_text() and "!llvm.dbg.cu" in fast.read_text()
    checks.append("LLVM opt-in and optimized debug info")

    # The pointee is the record currently being described. The field offset
    # and array length come from the checked layout, including padding.
    model = folder / "recursive.aeth"
    model.write_text("struct Node{tag:u8,next:*Node,samples:[i32;2]}\n"
                     "fn main()->i32{let n:Node=Node{tag:3,next:0 as *Node,samples:[6,7]};"
                     "return n.samples[1]-7;}\n")
    build(folder / "model.ll", "--emit-llvm", source=model)
    ir = (folder / "model.ll").read_text()
    assert re.search(r'name: "next", baseType: !\d+, size: 64, offset: 64', ir)
    assert re.search(r'name: "samples", baseType: !\d+, size: 64, offset: 128', ir)
    assert "!DISubrange(count: 2)" in ir
    build(folder / "model", source=model)
    invoke([folder / "model"])
    checks.append("recursive record type, aligned member offsets, array bounds")

    program = folder / "program"
    build(program)
    build(folder / "code.o", "--emit-obj")
    build(folder / "optimized", "--backend", "llvm", "-O2")
    invoke([program])
    invoke([folder / "optimized"])
    checks.append("default LLVM and optimized native executable")
    if DARWIN:
        for entry in ("code.o", "program.dSYM", "optimized.dSYM"):
            data = invoke(["xcrun", "dwarfdump", "--verify", folder / entry])
            assert "No errors" in data, data
        quoted = work / r'source "名字" ?\quoted'
        build(folder / "quoted", source=quoted / "app.aeth")
        info = invoke(["xcrun", "dwarfdump", "--debug-info", folder / "quoted.dSYM"])
        assert str(quoted / "number.aeth") in info
        checks.append("LLVM DWARF verification and quoted UTF-8 source path")
    static = lldb(program, BREAKS + ["breakpoint list"], folder / "static.log")
    assert static.count("__keep +") >= 2 and "2 locations" in static, static
    assert re.search(r"__offset .* at number.aeth:10:", static), static
    assert re.search(r"__resume__poll .* at app.aeth:7:", static), static
    build(folder / "script", source=FIX / "step.ath")
    invoke([folder / "script"])
    output = lldb(folder / "script", ["breakpoint set -f step.ath -l 3"], folder / "script.log")
    assert re.search(r"__inc .* at step.ath:3:", output), output
    checks.append("LLVM Core and Script breakpoints")
    if args.launch:
        report["llvm_live"] = live(program, folder / "live.log")
        checks.append("four LLVM native stops with locals and backtraces")
    if args.emulated:
        guest = folder / "guest"
        guest.mkdir()
        (guest / "app.aeth").write_text("#![no_std] " + (FIX / "app.aeth").read_text())
        shutil.copyfile(FIX / "number.aeth", guest / "number.aeth")
        build(guest / "code.o", "--backend", "llvm", "--target", "aarch64-unknown-none",
              "--emit-obj", "--cc", os.environ.get("AETHER_DEBUG_CC", "clang"), source=guest / "app.aeth")
        report["llvm_emulated"] = emulated(guest / "code.o", guest)
        checks.append("four LLVM live stops and return value on ARM64 QEMU")
    assert not list(folder.rglob(".aethc.tmp.*")) and not list(folder.rglob("*.aethc-lock"))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler", type=Path, required=True)
    p.add_argument("--sysroot", type=Path, default=ROOT)
    p.add_argument("--work", type=Path, required=True)
    p.add_argument("--report", type=Path)
    p.add_argument("--baseline", type=Path, help="Compare default C output against this compiler")
    p.add_argument("--emulated",action="store_true",help="Run live LLDB stops on a local QEMU ARM64 guest")
    p.add_argument("--launch", action="store_true", help="Also launch the fixture in LLDB")
    args = p.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="debug04-", dir=args.work.resolve()))
    compiler = args.compiler.resolve()
    roots = ["--sysroot", args.sysroot.resolve()]
    checks = []
    report = {"compiler": str(compiler), "sha256": digest(compiler), "work": str(work),
              "version": invoke([compiler, "--version"]).strip(), "checks": checks, "live": None}
    if args.launch:
        report["host_debug"] = "spawn-suspended-attach" if DARWIN else "lldb-run"
    print(work, flush=True)

    def build(out, *extra, src=FIX / "app.aeth", fail=False):
        cmd = [compiler, "build", src, *roots, "--backend", "c", "-g", "-O0", *extra, "-o", out]
        return invoke(cmd, fail=fail)

    bad = [("build", ["--strip", "--backend", "c"], "conflicts with --strip"),
           ("build", ["--backend", "llvm", "--strip"], "conflicts with --strip"),
           ("build", ["--emit-units"], "whole-module emission"),
           ("build", ["--emit-c", "--target", "aarch64-unknown-linux-gnu"], "cross-target --emit-llvm"),
           ("build", ["--backend", "c", "-g"], "duplicate -g"),
           ("build", ["--emit-c", "--target", "web"], "requires hosted C"),
           ("build", ["--target", "aarch64-unknown-none"], "requires hosted C"),
           ("check", [], "requires hosted C")]
    untouched = work / "untouched"
    untouched.write_text("unchanged")
    for command, options, message in bad:
        msg = invoke([compiler, command, FIX / "app.aeth", *roots, "-g", *options, "-o", untouched], fail=True)
        assert message in msg and untouched.read_text() == "unchanged", msg
        checks.append("diagnostic " + " ".join([command, "-g", *options]))

    emitted = work / "app.c"
    invoke([compiler, "build", FIX / "app.aeth", *roots, "-g", "--emit-c", "-o", emitted])
    code = emitted.read_text()
    for name in ["__adjusted", "__copy", "__resume__poll", "__saved", "__resumed", "__first"]:
        assert name in code, name
    assert "int32_t a0_f7__export(" in code and "<aether-generated>" in code
    checks.append("source identifiers and no_mangle ABI")

    if os.name == "posix":
        # Also guard on older compilers that accepted numeric escapes in
        # #line. Include a real physical line break and a trigraph prefix.
        sys.path.insert(0, str(ROOT / "tests/engineering04"))
        from profile04 import marker_path, source_instances

        tricky = work / '名\u2028a"b\\t\\057??=\a\b\t\n\v\f\r9'
        tricky.mkdir()
        (tricky / "lines.aeth").write_text(
            "fn keep<T>(x:T)->T {return x;}\n"
            "fn main()->i32 {return keep(0)+(keep(0 as i64) as i32);}\n")
        build(work / "lines.c", "--emit-c", src=tricky / "lines.aeth")
        lines = (work / "lines.c").read_text().split("\n")
        marker = next(line for line in lines if line.startswith("#line ") and "lines.aeth" in line)
        assert marker.endswith(r'a\"b\\t\\057\?\?=\a\b\t\n\v\f\r9/lines.aeth"'), repr(marker)
        assert marker_path(marker.split('"', 1)[1][:-1]) == tricky / "lines.aeth"
        assert marker_path(r'旧\042\134t\134057\077\0129') == Path('旧"\\t\\057?\n9')
        _, instances = source_instances(work / "lines.c")
        assert len(set(instances["lines.aeth:1:keep"])) == 2, instances
        checks.append("C simple escapes in #line, including control bytes and trigraphs")
        checks.append("profile paths round-trip both simple and legacy octal escapes")

    plain = work / "plain.c"
    emit = ["build", FIX / "app.aeth", *roots, "--emit-c"]
    invoke([compiler, *emit, "-o", plain])
    assert "#line" not in plain.read_text() and "__adjusted" not in plain.read_text()
    checks.append("debug opt-in")
    if args.baseline:
        old = work / "old.c"
        invoke([args.baseline.resolve(), *emit, "-o", old])
        assert old.read_bytes() == plain.read_bytes()
        checks.append("default C identical to baseline")

    obj, program, optimized = work / "debug.o", work / "program", work / "fast"
    build(obj, "--emit-obj")
    build(program)
    build(optimized, "-O2")
    invoke([program])
    invoke([optimized])
    checks.append("debug object and O0/O2 executables")
    if DARWIN:
        darwin_tests(work, build, program, optimized, checks)
        for label, path in [("object", obj), ("executable", work / "program.dSYM")]:
            data = invoke(["xcrun", "dwarfdump", "--verify", path], log=work / (label + ".verify"))
            assert "No errors" in data, data
            checks.append("DWARF verify " + label)
        lines = invoke(["xcrun", "dwarfdump", "--debug-line", work / "program.dSYM"], log=work / "lines.log")
        entries = dict(re.findall(r'file_names\[\s*(\d+)\]:\s+name: "([^"]+)"', lines))
        mapped = {(Path(entries[int_id]).name, int(line)) for line, int_id in
                  re.findall(r"^0x\w+\s+(\d+)\s+\d+\s+(\d+)\s+", lines, re.M)}
        assert ("number.aeth", 10) in mapped and ("app.aeth", 7) in mapped
        assert not {("number.aeth", 8), ("number.aeth", 9), ("app.aeth", 2)} & mapped
        if "=" not in str(work):
            assert ".aethc.tmp." not in lines
        info = invoke(["xcrun", "dwarfdump", "--debug-info", work / "program.dSYM"])
        assert str(FIX / "number.aeth") in info and str(FIX / "app.aeth") in info
        checks.append("no phantom source lines or staging unit")
        quoted = work / 'source "名字" ?\\quoted'
        quoted.mkdir()
        for file in ("app.aeth", "number.aeth"):
            shutil.copyfile(FIX / file, quoted / file)
        build(quoted / "program", src=quoted / "app.aeth")
        info = invoke(["xcrun", "dwarfdump", "--debug-info", quoted / "program.dSYM"])
        assert str(quoted / "number.aeth") in info
        checks.append("escaped UTF-8 source path")

    static = lldb(program, BREAKS + ["breakpoint list", 'image lookup -rvn "__offset$"'], work / "static.log")
    assert static.count("__keep +") >= 2 and "2 locations" in static, static
    assert re.search(r"__offset .* at number.aeth:10:", static), static
    assert re.search(r"__resume__poll .* at app.aeth:7:", static), static
    assert re.search(r"__adjusted.*location = .*decl = number.aeth:7", static), static
    if DARWIN:
        # The synthetic phase change after a return used to bind a second
        # location at app.aeth:7, even though only one user statement runs.
        assert re.search(r"^Breakpoint 3: where = .*__resume__poll .* at app\.aeth:7:", static, re.M), static
        checks.append("one C return location for the resumed async function")
    checks.append("LLDB cross-module generic and resumed poll locations")
    script = work / "script"
    build(script, src=FIX / "step.ath")
    invoke([script])
    text = lldb(script, ["breakpoint set -f step.ath -l 3"], work / "script.log")
    assert re.search(r"__inc .* at step.ath:3:", text), text
    checks.append("Script source mapping")
    assert not list(work.rglob(".aethc.tmp.*")) and not list(work.rglob("*.aethc-lock"))
    checks.append("staging cleanup")
    if args.launch:
        report["live"] = live(program, work / "live.log")
        checks.append("four live LLDB stops with locals and backtraces")
    if args.emulated:
        report["emulated"] = emulated(emitted,work)
        checks.append("four live LLDB stops and return value on ARM64 QEMU")
    llvm_debug(compiler, roots, work, args, report)
    report["count"] = len(checks)
    data = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.report:
        args.report.write_text(data)
    print(data)


if __name__ == "__main__":
    main()
