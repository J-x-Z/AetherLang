"""Graph, lexer and arena boundary checks. No reliance on installed tools."""
import argparse
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test(compiler, work):
    work.mkdir(parents=True, exist_ok=True)
    checks = []
    with tempfile.TemporaryDirectory(dir=work) as folder:
        root = Path(folder)
        entry, out = root / "main.aeth", root / "check.ll"

        def check(name, *options, error=None, run=False):
            out.write_bytes(b"previous")
            args = [str(compiler), "build", str(entry), "--sysroot", str(ROOT),
                    *options, "-o", str(out)]
            if not run:
                args.append("--emit-llvm")
            proc = subprocess.run(args, capture_output=True, timeout=90)
            text = proc.stderr.decode(errors="replace")
            if error:
                assert proc.returncode == 1 and error in text, (name, proc.returncode, text)
                assert out.read_bytes() == b"previous", name
            else:
                assert proc.returncode == 0, (name, proc.returncode, text)
                if run:
                    subprocess.run([str(out)], check=True, timeout=10)
                else:
                    assert b"define " in out.read_bytes()
            checks.append(dict(name=name, status=proc.returncode, diagnostic=error))

        # A distinct definition in every file. Alias and nested re-export must
        # preserve the exact nominal type and the function's parameter type.
        (root / "inner.aeth").write_text("""
pub mod row {
    pub mod dim {
        pub struct Shape { n:u32 }
        pub fn size(s:Shape)->u32{s.n}
    }
    pub fn cols()->u32{7}
}
""")
        (root / "facade.aeth").write_text(
            "pub use inner::{row::{dim::{Shape as Boxed, size as width}, cols}};")
        entry.write_text("""use facade::{width,cols};
use inner::row::dim::Shape;
fn main()->i32{let s:Shape=Shape{n:cols()};if width(s)==7{return 0;}1}
""")
        for backend in ("c", "llvm"):
            check("tree-" + backend, "--backend", backend, run=True)
        entry.write_text("use inner::{row::{dim::{missing}}};fn main(){}")
        check("missing-leaf", error="unknown or private imported name")
        entry.write_text("use inner::{row::{dim::{size as f},cols as f}};fn main(){}")
        check("shadow", error="duplicate import binding")
        for i in range(300):
            (root/f"lib{i}.aeth").write_text(
                f"use lib{i+1}::value as next; pub fn value()->i32{{next()+1}}"
                if i < 299 else "pub fn value()->i32{0}")
        entry.write_text("use lib0::value;fn main()->i32{value()-299}")
        check("long-chain-default", error="--max-depth")
        check("long-chain", "--max-depth", "300", "--max-modules", "301", run=True)
        check("graph-one-short", "--max-depth", "300", "--max-modules", "300", error="--max-modules")
        (root / "lib299.aeth").write_text("use lib0;pub fn value()->i32{0}")
        check("cycle", "--max-depth", "301", error="cyclic module import")
        entry.write_text("mod child {" * 257 + "}" * 257 + "fn main(){}")
        check("deep-inline", error="--max-depth")
        entry.write_text("fn main(){}")
        for flag, value in [("--max-depth", "0"), ("--max-modules", "3a"),
                            ("--arena-mib", "18446744073709551616"), ("--source-mib", "-1")]:
            check("invalid" + flag, flag, value, error=flag)
        entry.write_text("//" + "z" * (32 * 1024**2) + "\nfn main()->i32{0}")
        check("source-legacy", "--source-mib", "32", error="--source-mib")
        check("source-next", "--source-mib", "33", run=True)
        entry.write_text("fn main()->i32{let mut n:i32=0;" + "n+=1;" * 8000 + "n-8000}")
        check("arena", "--arena-mib", "1", error="arena budget")
        check("arena-recovery", "--arena-mib", "32")
    (work / "graph.json").write_text(json.dumps(checks, indent=2) + "\n")
    print(f"{len(checks)} graph checks passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    args = parser.parse_args()
    test(args.compiler.resolve(), args.work_dir.resolve())
