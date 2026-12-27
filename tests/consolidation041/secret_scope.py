"""Observe deallocation after compiler optimization. Use synthetic stdin only."""
import argparse
from functools import partial
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
WINDOWS = os.name == "nt"
INVALID = {
    "move_then_read": "let t:own SecretBytes=s;let n:u64=secret_len(&s);",
    "duplicate": "let t:own SecretBytes=s;let v:own SecretBytes=s;",
    "print_owner": 'printf("%s",s);',
    "raw_pointer": "let p:*u8=s.data;",
    "wrong_type": "let text:*u8=s;",
}
DIAGNOSTIC = {"move_then_read": b"moved", "duplicate": b"moved",
              "print_owner": b"variadic", "raw_pointer": b"raw pointer",
              "wrong_type": b"type mismatch"}
TEMPLATE = """use secret::*;
use result::Result;
extern "C" {fn printf(fmt:*u8,...)->i32;}
fn fail()->Result<(),i32> {
    let s:own SecretBytes=secret_new(1)?;
    BODY
    Result::Ok(())
}
fn main()->i32 {return match fail() {Result::Ok(_)=>0,Result::Err(e)=>e};}
"""


def invoke(cmd, reject=False, data=b"", *, env, cwd):
    # Never echo tool diagnostics or test output, including on unexpected failure.
    stage = Path(cmd[0]).name
    if len(cmd) > 1 and isinstance(cmd[-1], Path):
        stage += " " + cmd[-1].name
    try:
        r = subprocess.run(cmd, capture_output=True, input=data, timeout=90, env=env, cwd=cwd)
    except subprocess.TimeoutExpired:
        raise RuntimeError((stage, "timeout")) from None
    if data:
        assert not r.stdout and not r.stderr, (stage, "unexpected output from secret test")
    if (r.returncode != 0) != reject or r.returncode < 0:
        raise RuntimeError((stage, r.returncode))
    return r.stderr + r.stdout


def run(a):
    kit = a.kit.resolve(strict=True)
    root = a.sysroot.resolve(strict=True) if a.sysroot else kit
    cc = a.cc.absolute()  # Preserve the selected llvm-mingw driver name.
    ssl = a.libcrypto.resolve(strict=True)
    a.work_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="secret-", dir=a.work_dir.resolve()))
    env = dict(os.environ, CC=str(cc))
    if WINDOWS:
        env.update(AETHER_PATH=str(root / "stdlib"), TMP=str(work), TEMP=str(work), TMPDIR=str(work))
    execute = partial(invoke, env=env, cwd=work if WINDOWS else None)
    result = dict(variants=[], rejects={}, observer="redirect free after IR optimization")
    print(work, flush=True)
    observe = work / "observer.o"
    ordinary = work / "ordinary.o"
    execute([cc, "-std=c11", "-O2", "-c", HERE / "secret_watch.c", "-o", observe])
    execute([cc, "-std=c11", "-O2", "-DSECRET_TEST_DIRECT", "-c", HERE / "secret_watch.c", "-o", ordinary])
    for driver in (("aethc.exe",) if WINDOWS else ("aethc", "aethc-native")):
        compiler = kit / driver
        for backend in ("llvm", "c"):
            base = [compiler, "build", HERE / "secret_scope.aeth", "--sysroot", root, "--backend", backend]
            if WINDOWS:
                base.extend(["--cc", cc])
            for level in a.levels:
                prefix = work / f"{compiler.stem}-{backend}-{level}"
                flags = ["-O" + str(level), "-fno-fast-math", "-ffp-contract=off"]
                ll = prefix.with_suffix(".ll")
                exe = prefix.with_suffix(".watch.exe" if WINDOWS else ".bin")
                source = prefix.with_suffix(".c") if backend == "c" else ll
                execute([*base, flags[0], "--emit-" + backend, "-o", source])
                if backend == "c":
                    execute([cc, *flags, "-S", "-emit-llvm", source, "-o", ll])
                ir = ll.read_bytes()
                assert re.search(rb"call [^\n]*@OPENSSL_cleanse\(", ir)
                assert re.search(rb"call [^\n]*@free\(", ir)
                observer = prefix.with_suffix(".watch.ll")
                observer.write_bytes(ir.replace(b"@free(", b"@secret_test_free("))
                execute([cc, "-O0", observer, observe, ssl, "-lbcrypt" if WINDOWS else "-lm", "-o", exe])
                direct = prefix.with_suffix(".direct.exe" if WINDOWS else ".direct")
                libs = ["-l", "bcrypt"] if WINDOWS else []
                execute([*base, flags[0], "--link-object", ordinary, "--link-object", ssl, *libs, "-o", direct])
                # Exercise both Windows text-mode translations in each 257-byte frame.
                frames = [b"Q\r\n\x1a" + secrets.token_bytes(253) for _ in range(5)]
                payload = b"".join(frames)
                execute([direct], data=payload)
                execute([exe], data=payload)
                for p in (exe, direct, ll, observer, source):
                    encoded = p.read_bytes()
                    assert not any(v[:64] in encoded for v in frames)
                result["variants"].append(dict(driver=driver, backend=backend, level=level,
                                               direct=sha256(direct.read_bytes()).hexdigest(),
                                               watched=sha256(exe.read_bytes()).hexdigest(),
                                               ir=sha256(ir).hexdigest(),
                                               releases=4, bytes_per_release=257))
        failed = result["rejects"][driver] = []
        for name, code in INVALID.items():
            example = work / (name + ".aeth")
            example.write_text(TEMPLATE.replace("BODY",code))
            print(driver, name, flush=True)
            log = execute([compiler, "check", example, "--sysroot", root], reject=True)
            assert DIAGNOSTIC[name] in log.lower(), (driver, name)
            failed.append(name)
    (work / "report.json").write_text(json.dumps(result, indent=2)+"\n")
    print(len(result["variants"]), "variants", result["rejects"])


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("assertions required")
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kit", type=Path, required=True)
    p.add_argument("--cc", type=Path, default=os.environ.get("CC"), help="Clang driver path (defaults to CC)")
    p.add_argument("--sysroot", type=Path)
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--libcrypto", type=Path, required=True, help="Library to link (Windows: libcrypto.dll.a)")
    p.add_argument("--levels", type=int, nargs="+", choices=range(4), default=[0,2,3])
    args = p.parse_args()
    if not args.cc or not args.cc.is_file():
        p.error("set --cc or CC to a Clang driver file")
    run(args)
