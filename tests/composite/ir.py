"""Check managed LLVM inputs, pipelines, artifacts and failed publication."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--driver", type=Path, default=Path(__file__).resolve().parents[2]/"scripts/aether-ir")
    ap.add_argument("--work-dir", type=Path, required=True)
    ap.add_argument("--versions", nargs="+", default=["23"])
    args = ap.parse_args()
    if not __debug__:
        ap.error("assertions are required")
    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=False)
    driver = args.driver.resolve(strict=True)
    module = ('source_filename = "portable"\n'
              'define i8 @project(i8 %x) {\n  %y = add i8 %x, 0\n  ret i8 %y\n}\n'
              'define i32 @main() {\n  %a = call i8 @project(i8 101)\n'
              '  %x = zext i8 %a to i32\n  %v = sub i32 %x, 101\n  ret i32 %v\n}\n')
    evidence = []
    for version in args.versions:
        out = work/("LLVM "+version)
        out.mkdir()
        def go(*argv, bad=False):
            cmd = [driver, "--llvm", version, *argv]
            p = subprocess.run(cmd, cwd=out, text=True, capture_output=True, timeout=240)
            evidence.append(dict(command=list(map(str,cmd)), status=p.returncode,
                                 stdout=p.stdout[:512], stderr=p.stderr[-720:]))
            (work/"commands.json").write_text(json.dumps(evidence, indent=2)+"\n")
            if (p.returncode == 0) == bad or p.returncode < 0:
                raise AssertionError(evidence[-1])
            return p.stdout
        src = out/"source Ω.ll"
        src.write_text(module)
        ident = go("--version").strip()
        assert ("LLVM "+version) in ident
        go("verify",src)
        go("build",src,"--emit-bc","-o","raw.bc","-O0")
        # Darwin uses an LLVM bitcode wrapper with a little-endian offset.
        bc = (out/"raw.bc").read_bytes()
        if bc.startswith(b"\xde\xc0\x17\x0b"):
            start, size = (int.from_bytes(bc[i:i+4], "little") for i in (8,12))
            assert 20 <= start and start+size <= len(bc)
            bc = bc[start:start+size]
        assert bc.startswith(b"BC\xc0\xde")
        go("build","raw.bc","--emit-llvm","-o","fold.ll","--pipeline","instcombine,verify",
           "--save-temps","passes","--remarks","--time-passes")
        recipe = (out/"passes/pipeline.txt").read_text()
        assert "passes=instcombine,verify" in recipe and "target datalayout" in recipe
        assert "target triple" in recipe and (out/"passes/timing.txt").stat().st_size
        assert (out/"passes/remarks.yaml").is_file()
        assert "add i8" not in (out/"fold.ll").read_text()
        result = json.loads(go("compare","passes/input.ll","fold.ll","--function","project",
                               "--mode","bounded","--json","--timeout","120"))
        assert result["status"] == "bounded_verification" and not result["verified"], result
        go("build",src,"--emit-obj","-O3","-o","client.o")
        report=go("inspect","client.o")
        assert "main" in report
        go("build",src,"--emit-asm","-Oz","-o","client.s","--save-temps","size")
        tiny = (out/"size/output.ll").read_text()
        assert "minsize" in tiny and "optsize" in tiny
        assert "main" in (out/"client.s").read_text()
        go("build","raw.bc","--exe","-O1","-o","executable")
        subprocess.run([out/"executable"],check=True,cwd=out,timeout=45)
        go("build",src,"--target","aarch64-unknown-linux-gnu","-Os","-o","cross.o","--save-temps","cross")
        small = (out/"cross/output.ll").read_text()
        assert "optsize" in small and "minsize" not in small
        assert (out/"cross.o").read_bytes()[:4]==b"\x7fELF"
        invalid = out/"invalid.ll"
        invalid.write_text("define i32 @f() { ret void }\n")
        old = hashlib.sha256((out/"client.o").read_bytes()).digest()
        go("build",invalid,"-o","client.o",bad=True)
        go("build",src,"--pipeline","absent-pass","-o","client.o",bad=True)
        go("build",src,"-o",src,bad=True)
        os.link(src,out/"alias")
        go("build",src,"-o","alias",bad=True)
        go("build","fold.ll","--target","riscv64-none-elf","-o","client.o",bad=True)
        assert hashlib.sha256((out/"client.o").read_bytes()).digest()==old
        assert src.read_text()==module and not list(out.glob(".aether-ir.*"))
        print(ident,"verified",flush=True)


if __name__ == "__main__":
    main()
