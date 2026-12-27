#!/usr/bin/env python3
"""Check Core 0.4 closure result annotations and the location of E2403."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
CASES = ROOT / "tests/regressions"


def fixtures():
    # docs/MIGRATION.md, Closure values. Explicit returns do not supply
    # an inferred tail value, even when their operands are already typed.
    for name, body in {
        "return": "return x;",
        "return_cast": "return 31 as i32;",
        "return_unit": "return;",
        "nested_block": "{return x;}",
        "both": "if x==0{return x;}else{return x;}",
        "chain": "if x==0{return x;}else if x==1{return x;}else{return x;}",
        "match": "match x{0=>{return x;},_=>{return x;}}",
    }.items():
        yield name, f"fn f(){{let c:_=|x:i32|{{{body}}};c(0);}}", "E2403", "|x:i32|"
    yield "inner", "fn f(){let c:_=|x:i32|{let d:_=||{return x;};d()};}", "E2403", "||"

    for name, code in {
        "annotated": "|x:i32|->i32{return x;}",
        "expr": "|x:i32|x",
        "tail": "|x:i32|{x}",
        "early": "|x:i32|{if x==0{return x;}x}",
        "if_tail": "|x:i32|{if x==0{return x;}else{x}}",
        "else_return": "|x:i32|{if x==0{x}else{return x;}}",
        "nested": "|x:i32|{let d:_=||->i32{return x;};d()}",
    }.items():
        yield name, f"fn f()->i32{{let c:_={code};c(0)}}", None, None
    yield "empty", "fn f(){let c:_=||{};c();}", None, None
    yield "early_unit", "fn f(){let c:_=|x:i32|{if x==0{return;}};c(0);}", None, None
    yield "wrong_result", "fn f(){let c:_=|x:i32|->bool{return x;};}", "reject", None
    yield "no_tail", "fn f(){let c:_=|x:i32|{{return x;};};}", "reject", None
    yield "incomplete", "fn f(){let c:_=|x:i32|->i32{if x==0{return x;}};}", "reject", None


def inputs(work):
    for name, code, expected, anchor in fixtures():
        source = work / (name + ".aeth")
        source.write_text(code + "\nfn main()->i32{return 0;}\n")
        yield source, expected, code.index(anchor) if anchor else None
    yield CASES / "bootstrap/closures/script.ath", None, None
    yield CASES / "async04/reject/closure_result.aeth", "E2406", None
    original = Path(__file__).with_name("secret_scope.aeth")
    yield original, None, None
    text = original.read_text()
    marker = "|b:Bytes|->i32"
    if text.count(marker) != 1:
        raise ValueError("expected exactly one typed callback in secret_scope.aeth")
    source = work / "secret_implicit.aeth"
    source.write_text(text.replace(marker, "|b:Bytes|"))
    yield source, "E2403", len(text[:text.index(marker)].encode())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", action="append", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    args = parser.parse_args()
    args.work_dir.mkdir(parents=True, exist_ok=True)
    failures = []
    count = 0
    with tempfile.TemporaryDirectory(dir=args.work_dir) as tmp:
        for source, expected, start in inputs(Path(tmp)):
            for compiler in args.compiler:
                for backend in ("c", "llvm"):
                    count += 1
                    result = subprocess.run(
                        [compiler.resolve(), "check", "--error-format", "json", "--sysroot",
                         ROOT, "--backend", backend, source],
                        text=True, capture_output=True, timeout=30,
                    )
                    ok = result.returncode == 0 and expected is None
                    if result.returncode == 1 and expected:
                        error = json.loads(result.stderr)
                        ok = (error["severity"] == "error"
                              and (expected == "reject" or error["code"] == expected)
                              and (start is None or error["location"]["start"] == start))
                    if not ok:
                        failures.append(f"{compiler.name}/{backend}/{source.name} expected "
                                        f"{expected or 'success'}, got {result.returncode} {result.stderr.strip()}")
    print(f"{count-len(failures)}/{count} closure checks passed")
    if failures:
        raise SystemExit("\n".join(failures))


if __name__ == "__main__":
    main()
