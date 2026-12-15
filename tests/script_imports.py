#!/usr/bin/env python3
"""Typed Core imports used by both Script frontends."""

import argparse
from pathlib import Path
import shutil

from device_support import ROOT, Runner


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--backends", nargs="+", choices=["llvm", "c"], default=["llvm", "c"])
    parser.set_defaults(device=None)
    t = Runner(parser.parse_args())
    compiler = t.args.compiler.resolve()
    common = ["--sysroot", ROOT]
    cases = ROOT / "tests/regressions/script"
    for src, line in (("json_input", "script json ok\n"), ("import_types", "typed imports ok\n")):
        for backend in t.args.backends:
            for level in ("-O0", "-O2"):
                binary = t.out / (src + "-" + backend + level)
                t.run(
                    [
                        compiler,
                        "build",
                        cases / (src + ".ath"),
                        *common,
                        "--backend",
                        backend,
                        level,
                        "-o",
                        binary,
                    ]
                )
                assert t.run([binary]) == line

    shutil.copyfile(cases / "boxes.aeth", t.out / "boxes.aeth")
    (t.out / "duplicate.aeth").write_text("pub fn foo<T>(x:T)->T {x}\npub fn foo<T>(y:T)->T {y}\n")
    rejected = {
        "conflict": "    a = first(1, True)",
        "shape": "    a = unwrap(17)",
        "bad_field": "    a = wrap(1).typo",
        "arity": "    a = first(1)",
        "unassigned": "    if False:\n        a = ok(1)\n    b = result_or(a, 2)",
        "bad_variant": "    a = result_or(wrap(1), 42)",
        "wrong_payload": "    a = result_or(ok(1), True)",
        "duplicate": "    a = foo(1)",
    }
    for name, snippet in rejected.items():
        source = t.out / (name + "_test.ath")
        imports = "from boxes import Boxed, wrap, unwrap, ok, first\nfrom result import Result, result_or\n"
        if name == "duplicate":
            imports = "from duplicate import foo\n"
        source.write_text(imports + "def main():\n" + snippet + "\n    return 0\n")
        t.run([compiler, "check", source, *common], status=1)
        failure = t.records[-1]["stderr"]
        reason = {
            "conflict": ("generic",),
            "shape": ("generic argument type", "infer type parameter"),
            "bad_field": ("field",),
            "arity": ("argument count", "number of arguments"),
            "unassigned": ("before assignment",),
            "bad_variant": ("generic argument type", "infer type parameter"),
            "wrong_payload": ("generic",),
            "duplicate": ("duplicate definition", "duplicate top-level"),
        }[name]
        assert any(s in failure.lower() for s in reason) and "panic" not in failure.lower(), failure
    print(f"Script templates: {len(t.records)} build, execution and rejection checks passed")


if __name__ == "__main__":
    main()
