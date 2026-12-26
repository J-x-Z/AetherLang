"""Exercise independent target prototypes, host headers and pointer output slots."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from measure import ROOT, sample, checksum


def run(args):
    out = args.work_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    sample([sys.executable, "-B", ROOT/"scripts/host_headers.py", "--check"])
    tools = {"native": args.compiler.resolve()}
    if args.seed:
        tools["seed"] = args.seed.resolve()
    report = {"checks": [], "runs": [], "header_checks": []}
    linux = "x86_64-unknown-linux-gnu"
    win = "x86_64-pc-windows-gnu"
    cc = os.environ.get("CC", "clang")
    fixed = {
        "memset-count": "fn memset(p:*void,ch:i32,n:u32)->*void;",
        "calloc-width": "fn calloc(n:u32,size:u32)->*u8;",
        "fread-return": "fn fread(p:*u8,size:usize,count:usize,f:*void)->i32;",
        "fopen-arity": "fn fopen(path:*u8)->*void;",
        "snprintf-tail": "fn snprintf(p:*u8,n:usize,fmt:*u8)->i32;",
        "strncmp-tail": "fn strncmp(a:*u8,b:*u8,n:usize,...)->i32;",
        "abort-result": "fn abort()->i32;",
        "bad-return": "fn strtof(s:*u8,end:**u8)->f64;",
        "fwrite-handle": "fn fwrite(p:*u8,size:usize,count:usize,f:i32)->usize;",
    }
    for kind, compiler in tools.items():
        def check(label, decl, valid, target=None, prefix=""):
            src = out/(label+".aeth")
            src.write_text(prefix+'extern "C" { '+decl+' }\nfn main(){}\n')
            argv = [compiler, "check", src, "--sysroot", ROOT, "--backend", "c"]
            if target:
                argv += ["--target", target]
            p = subprocess.run(argv, capture_output=True, text=True, timeout=30)
            if valid:
                assert p.returncode == 0, (argv, p.stderr)
            else:
                assert p.returncode == 1 and "hosted symbol" in p.stderr, (argv, p.stderr)
            report["checks"].append(dict(tool=kind, name=label, target=target, accepted=valid))
        for label, decl in fixed.items():
            check(label, decl, False)
        check("freestanding", fixed["memset-count"], True, prefix="#![no_std]\n")
        for name, bad in {
            "errno": "fn _errno()->i32;",
            "doserrno": "fn _set_doserrno(code:u64)->i32;",
            "wide": "fn _wfopen(path:*u16)->*void;",
            "fd": "fn _fdopen(fd:i64,mode:*u8)->*void;",
            "seek": "fn _fseeki64(f:*void,off:i32,mode:i32)->i32;",
            "tell": "fn _ftelli64(f:*void)->i32;",
        }.items():
            # A user shim can have the same name on a different target.
            check("ucrt-"+name, bad, False, win)
            check("shim-"+name, bad, True, linux)
        for target, width in ((linux, 64), (win, 32)):
            for bits in (64, 32):
                for label, decl in (
                    ("seek", f"fn fseek(f:*void,off:i{bits},mode:i32)->i32;"),
                    ("tell", f"fn ftell(f:*void)->i{bits};"),
                    ("ul", f"fn strtoul(text:*u8,end:**u8,base:i32)->u{bits};"),
                ):
                    check(f"{label}-{bits}", decl, width == bits, target)
            check("long-long", "fn strtoll(p:*u8,end:**u8,base:i32)->i64;", True, target)
        programs = [ROOT/"tests/regressions/host_builtins/parse_end.aeth",
                    ROOT/"tests/regressions/host_builtins/files.aeth"]
        if not args.quick and kind == "native":
            programs += [ROOT/"src_aether/core/aethc.aeth", ROOT/"jxz/src/main.aeth"]
        for src in programs:
            generated = out/f"{kind}-{src.stem}.c"
            sample([compiler, "build", src, "--sysroot", ROOT, "--backend", "c",
                    "--emit-c", "-o", generated])
            command = [cc, "-std=c11", "-Werror", generated]
            if src in programs[:2]:
                exe = generated.with_suffix(".out")
                _, meta = sample([*command, "-O2", "-o", exe, "-lm"])
                data, run_info = sample([exe])
                assert data == b""
                report["runs"].append(dict(tool=kind, name=src.name, **run_info))
            else:
                _, meta = sample([*command, "-fsyntax-only"])
            report["header_checks"].append(dict(tool=kind, source=src.name,
                                               sha256=checksum(generated), **meta))
    (out/"host_abi.json").write_text(json.dumps(report, indent=2)+"\n")
    print({k:len(v) for k,v in report.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--seed", type=Path)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--quick", action="store_true")
    run(parser.parse_args())
