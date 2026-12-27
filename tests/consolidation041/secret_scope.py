"""Observe deallocation after compiler optimization. Use synthetic stdin only."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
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


def execute(cmd, reject=False, data=b""):
    r = subprocess.run(cmd, capture_output=True, input=data, timeout=90)
    if data:
        assert not r.stdout and not r.stderr, "unexpected output from secret test"
    if (r.returncode != 0) != reject or r.returncode < 0:
        if not data:
            print(r.stderr.decode(errors="replace")[:650])
        raise RuntimeError((Path(cmd[0]).name, Path(cmd[-1]).name, r.returncode))
    return r.stderr + r.stdout


def run(a):
    kit = a.kit.resolve(strict=True)
    root = a.sysroot.resolve(strict=True) if a.sysroot else kit
    cc = Path(os.environ["CC"]).resolve(strict=True)
    ssl = a.libcrypto.resolve(strict=True)
    a.work_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="secret-", dir=a.work_dir.resolve()))
    result = dict(variants=[], rejects={}, observer="redirect free after IR optimization")
    print(work, flush=True)
    observe = work / "observer.o"
    ordinary = work / "ordinary.o"
    execute([cc, "-std=c11", "-O2", "-c", HERE / "secret_watch.c", "-o", observe])
    execute([cc, "-std=c11", "-O2", "-DSECRET_TEST_DIRECT", "-c", HERE / "secret_watch.c", "-o", ordinary])
    for driver in ("aethc", "aethc-native"):
        compiler = kit / driver
        for backend in ("llvm", "c"):
            base = [compiler, "build", HERE / "secret_scope.aeth", "--sysroot", root, "--backend", backend]
            for level in a.levels:
                prefix = work / f"{driver}-{backend}-{level}"
                flags = ["-O" + str(level), "-fno-fast-math", "-ffp-contract=off"]
                ll, exe = prefix.with_suffix(".ll"), prefix.with_suffix(".bin")
                source = prefix.with_suffix(".c") if backend == "c" else ll
                execute([*base, flags[0], "--emit-" + backend, "-o", source])
                if backend == "c":
                    execute([cc, *flags, "-S", "-emit-llvm", source, "-o", ll])
                ir = ll.read_text()
                assert re.search(r"call [^\n]*@OPENSSL_cleanse\(", ir)
                assert re.search(r"call [^\n]*@free\(", ir)
                observer = prefix.with_suffix(".watch.ll")
                observer.write_text(ir.replace("@free(", "@secret_test_free("))
                execute([cc, "-O0", observer, observe, ssl, "-lm", "-o", exe])
                direct = prefix.with_suffix(".direct")
                execute([*base, flags[0], "--link-object", ordinary, "--link-object", ssl, "-o", direct])
                frames = [b"Q"+secrets.token_bytes(256) for _ in range(5)]
                payload = b"".join(frames)
                execute([direct], data=payload)
                execute([exe], data=payload)
                for p in (exe, direct, ll, source):
                    encoded = p.read_bytes()
                    assert not any(v[:64] in encoded for v in frames)
                result["variants"].append(dict(driver=driver, backend=backend, level=level,
                                               direct=sha256(direct.read_bytes()).hexdigest(),
                                               ir=sha256(ir.encode()).hexdigest(),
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
    p.add_argument("--sysroot", type=Path)
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--libcrypto", type=Path, required=True)
    p.add_argument("--levels", type=int, nargs="+", choices=range(4), default=[0,2,3])
    run(p.parse_args())
