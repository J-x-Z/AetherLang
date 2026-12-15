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
    for src, line in (
        ("json_input", "script json ok\n"),
        ("import_types", "typed imports ok\n"),
        (
            "scalars",
            "18446744073709551615\n4294967295\n-128\n65535\n3.25\n-144\n1\n0\n"
            "9223372036854775807\n-9223372036854775808\n-9223372036854775808\n18446744073709551615\n",
        ),
        ("scalar_shadow", "named functions win\n"),
    ):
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

    # Exercise complete lowering to Core within both parsers' depth limits.
    nested = t.out / "nested.ath"
    inner = "deref(ref(" * 8 + "x" + "))" * 8
    nested.write_text(f"def main():\n    x = 21\n    n = int(float({inner}))\n    return n - 21\n")
    t.run([compiler, "check", nested, *common])
    for suffix in ("ath", "aeth"):
        source = t.out / ("bad_literal." + suffix)
        for token in ("1e+", "1e_2", "1__2", "0x_FF", "4.1_", "1e999", "12bad"):
            if suffix == "ath":
                text = f"def main():\n    x = {token}\n    return 0\n"
            else:
                text = f"fn main()->i32 {{let x:f64 = {token};return 0;}}\n"
            source.write_text(text)
            t.run([compiler, "check", source, *common], status=1)
            message = t.records[-1]["stderr"].lower()
            assert "panic" not in message and any(
                word in message for word in ("number", "digit", "literal", "suffix", "separator", "float")
            ), message
    # The magnitude 2**63 is representable only with the appropriate sign
    # or target type. A subtraction is not a unary negative literal.
    for expr in (
        "9223372036854775808",
        "-9223372036854775809",
        "0 - 9223372036854775808",
        "0x8000000000000000",
        "int(9223372036854775808)",
        "18446744073709551616",
    ):
        source = t.out / "magnitude.ath"
        source.write_text(f"def main():\n    print({expr})\n    return 0\n")
        t.run([compiler, "check", source, *common], status=1)
        failure = t.records[-1]["stderr"].lower()
        assert "panic" not in failure and ("integer" in failure or "literal" in failure), failure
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
        "numeric_pointer": '    a = int("73")',
        "numeric_struct": "    a = float(wrap(1))",
        "numeric_bool": "    a = int(True)",
        "numeric_arity": "    a = float(1,2)",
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
            "numeric_pointer": ("numeric value",),
            "numeric_struct": ("numeric value",),
            "numeric_bool": ("numeric value",),
            "numeric_arity": ("one value",),
        }[name]
        assert any(s in failure.lower() for s in reason) and "panic" not in failure.lower(), failure
    print(f"Script templates: {len(t.records)} build, execution and rejection checks passed")


if __name__ == "__main__":
    main()
