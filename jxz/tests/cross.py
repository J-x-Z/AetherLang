#!/usr/bin/env python3
"""Cross-link a dependency-bearing Aether project and inspect actual PE/ELF headers."""

import argparse
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile


TARGETS = {
    "x86_64-w64-windows-gnu": ("tool.exe", 0x8664),
    "x86_64-unknown-linux-gnu": ("tool", 62),
    "aarch64-unknown-linux-gnu": ("tool", 183),
}


def inspect_program(path, machine):
    data = path.read_bytes()
    if path.suffix == ".exe":
        assert data[:2] == b"MZ", path
        offset = int.from_bytes(data[60:64], "little")
        assert data[offset:offset + 4] == b"PE\x00\x00", path
        assert int.from_bytes(data[offset + 4:offset + 6], "little") == machine, path
        assert data[offset + 24:offset + 26] == b"\x0b\x02", path
    else:
        assert data[:6] == b"\x7fELF\x02\x01", path
        assert int.from_bytes(data[16:18], "little") in (2, 3), path
        assert int.from_bytes(data[18:20], "little") == machine, path


def verify(root, jxz, environment):
    def run(*args, status=0, **overrides):
        result = subprocess.run([jxz, *args], cwd=root, text=True, capture_output=True,
                                timeout=240, env={**environment, **overrides})
        assert result.returncode == status, (args, result.returncode, result.stdout, result.stderr)
        return result.stdout

    (root / "Jxz.toml").write_text(
        "[package]\nname='tool'\n[build]\ntarget='-out Ω'\nmain='main.aeth'\n"
        "[dependencies]\nmathlib={path='shared lib'}\n"
    )
    (root / "main.aeth").write_text("use mathlib::answer; fn main()->i32 { answer()-42 }")
    library = root / "shared lib"
    (library / "src").mkdir(parents=True)
    (library / "Jxz.toml").write_text("[package]\nname='mathlib'\n")
    (library / "src/lib.aeth").write_text("pub fn answer()->i32 { 42 }")
    output = root / "-out Ω"
    for triple in TARGETS:
        assert run("check", "--target", triple) == ""
        index = json.loads(run("symbols", "--target", triple))
        assert any(s["name"] == "answer" for s in index["symbols"])
    assert not output.exists()

    for triple, (name, machine) in TARGETS.items():
        directory = output / triple
        for backend in ("llvm", "c"):
            run("build", "--release", "--target", triple, AETHER_BACKEND=backend)
            inspect_program(directory / name, machine)
            assert (directory / ".jxz-outputs").read_text() == name + "\n"
            assert not (directory / ".jxz-build").exists()
            print(f"{backend}: linked and inspected {triple}")

    # Exercise a toolchain whose default contracts across C temporaries.
    # Inspect the ARM64 instructions of the actual JXZ-emitted translation
    # unit with its actual flags. The normal link still has to succeed.
    (root / "main.aeth").write_text("""
#[no_mangle]
fn multiply(x:f64,y:f64,z:f64)->f64{return x*y-z;}
fn main(argc:i32,argv:**u8)->i32{
 let one:f64=argc as f64;
 let delta:f64=one/134217728.0;
 return if multiply(one+delta,one-delta,one)==0.0{0}else{1};
}
""")
    wrapper = root / "contracting zig"
    wrapper.write_text("""#!/usr/bin/env python3
import os, subprocess, sys
cmd=[os.environ['REAL_ZIG'], 'cc', '-ffp-contract=fast', *sys.argv[2:]]
index=cmd.index('-o')
assert any(x.endswith('.c') for x in cmd)
asm=cmd[:index]+cmd[index+2:]
asm=[x for x in asm if x not in ('-lm','-s')]
subprocess.run([*asm,'-S','-o',os.environ['INSPECT']],check=True)
os.execvp(cmd[0],cmd)
""")
    wrapper.chmod(0o755)
    triple = "aarch64-unknown-linux-gnu"
    asm = root / "rounding.s"
    run("build", "--release", "--target", triple, AETHER_BACKEND="c",
        ZIG=str(wrapper), REAL_ZIG=environment.get("ZIG", "zig"), INSPECT=str(asm))
    code = asm.read_bytes()
    assert re.search(rb"(?m)^\s*fmul\s+d", code) and re.search(rb"(?m)^\s*fsub\s+d", code)
    assert not re.search(rb"(?m)^\s*fn?m(?:add|sub)\s+d", code), "C target contracted multiply-subtract"
    inspect_program(output / triple / "tool", 183)
    print("ARM64 C target preserved separate multiply and subtract")
    (root / "main.aeth").write_text("use mathlib::answer; fn main()->i32 { answer()-42 }")

    # Simulate a linker writing an incomplete file and returning its own code.
    triple = "x86_64-w64-windows-gnu"
    directory = output / triple
    old = (directory / "tool.exe").read_bytes()
    linker = root / "failing zig"
    linker.write_text(
        "#!/usr/bin/env python3\nimport sys, pathlib\n"
        "pathlib.Path(sys.argv[sys.argv.index('-o')+1]).write_bytes(b'incomplete')\n"
        "sys.exit(37)\n"
    )
    linker.chmod(0o755)
    run("build", "--target", triple, "--release", status=37, ZIG=str(linker))
    assert (directory / "tool.exe").read_bytes() == old
    assert (directory / ".jxz-outputs").read_text() == "tool.exe\n"
    assert not (directory / ".jxz-build").exists()

    # The normal compiler search must select Win32 process support on a POSIX
    # host, without passing a private compiler module or a custom search path.
    (root / "main.aeth").write_text("""
use process::{Child, Command, command_new, process_spawn, child_wait};
use result::Result;
fn main()->i32 {
    let argv:[*u8;2]=["hostname",0 as *u8];
    let mut command:Command=command_new(&argv[0] as **u8);
    let mut child:Child=match process_spawn(&mut command as *Command) {
        Result::Ok(c)=>c,
        Result::Err(_)=>{ return 1; },
    };
    match child_wait(&mut child as *Child) {
        Result::Ok(status)=>status.code,
        Result::Err(_)=>2,
    }
}
""")
    run("check", "--target", "x86_64-windows-gnu")
    run("build", "--target", "x86_64-windows-gnu")
    program = (directory / "tool.exe").read_bytes()
    assert b"CreateProcessW" in program and b"GetExitCodeProcess" in program
    print("Windows target selected the Win32 process implementation")
    run("clean")
    for triple, (name, machine) in TARGETS.items():
        inspect_program(output / triple / name, machine)
        run("clean", "--target", triple)
        assert not (output / triple).exists()
    print("rollback and target isolation passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jxz", required=True, type=Path)
    parser.add_argument("--aethc", required=True, type=Path)
    parser.add_argument("--work-dir", required=True, type=Path)
    args = parser.parse_args()
    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "AETHC": str(args.aethc.resolve()), "TMPDIR": str(work)}
    env.setdefault("ZIG_GLOBAL_CACHE_DIR", str(work / "zig-global"))
    env.setdefault("ZIG_LOCAL_CACHE_DIR", str(work / "zig-local"))
    with tempfile.TemporaryDirectory(dir=work, prefix="target test ") as temporary:
        verify(Path(temporary), args.jxz.resolve(), env)


if __name__ == "__main__":
    main()
