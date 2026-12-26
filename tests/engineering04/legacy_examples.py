"""Check the closed set of 17 hosted top-level entries in the v0.3.3 corpus."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from measure import ROOT, checksum

# No globbing, network examples, inline assembly or generated C. The GDT example
# only prints numbers. Its 0xB8000 literal is never converted to a pointer.
ORIGINAL = {
    "core_test.aeth": "42\n",
    "fibonacci.aeth": "Fibonacci sequence:\n0\n1\n1\n2\n3\n5\n55\n",
    "generics_test.aeth": "",
    "hello.aeth": "Hello, AetherLang!\n",
    "hello.ath": "Hello from Script!\n",
    "struct_simple.aeth": "Struct test\n",
    "test_print.aeth": "42\n",
}
EXPECTED = {
    **ORIGINAL,
    "effect_test.aeth": "3\n",
    "error_handling.aeth": "Result: 5\nDivision failed, using default\nValue: 0\n",
    "if_else.aeth": "x is greater than 10\n",
    "ownership.aeth": "Point(10, 20)\nPoint(10, 20)\nPoint(20, 40)\nConsuming point: (20, 40)\n",
    "simple.aeth": "",  # exit status 42
    "struct_kernel_test.aeth": "65535\n154\n47\n753664\n43981\n42\n",
    "struct_lit.aeth": "Created point\n",
    "struct_test.aeth": "10\n20\n",
    "variables.aeth": "30\n",
}
# The original shared Vec intent has no reference-counted implementation.
CHECK_ONLY = "ai_native_test.aeth"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--seed", type=Path)
    parser.add_argument("--base-compiler", type=Path,
                        help="also check the original Git blobs and execute the seven working 0.3.3 examples")
    parser.add_argument("--backends", nargs="+", choices=("llvm", "c"), default=("llvm", "c"))
    parser.add_argument("--work-dir", type=Path, required=True)
    args = parser.parse_args()
    out = args.work_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    tools = {"native": (args.compiler.resolve(), ROOT)}
    if args.seed:
        tools["seed"] = (args.seed.resolve(), ROOT)
    report = dict(files={}, tools={}, runs=[], check_only=CHECK_ONLY)
    if args.base_compiler:
        old = args.base_compiler.resolve()
        tools["baseline"] = (old, old.parent)
        report["base_commit"] = subprocess.check_output(
            ["git", "rev-parse", "refs/tags/v0.3.3^{commit}"], cwd=ROOT, text=True).strip()

    with TemporaryDirectory(dir=out) as tmp:
        env = {k: v for k, v in os.environ.items() if k not in ("AETHER_PATH", "AETHER_BACKEND", "AETHER_SYSROOT")}
        env["TMPDIR"] = tmp

        def run(*cmd):
            return subprocess.run(cmd, cwd=tmp, env=env, text=True, capture_output=True, timeout=45)

        def check(path, tool, expected_error=None):
            cc, root = tools[tool]
            p = run(cc, "check", path, "--sysroot", root)
            assert p.returncode in (0, 1), p
            message = p.stdout + p.stderr
            if expected_error:
                assert p.returncode == 1 and expected_error in message.lower().replace(str(path).lower(), ""), p
            pos = re.search(r":(\d+):(\d+):", message)
            return dict(exit=p.returncode, location=list(map(int, pos.groups())) if pos else None)

        for tool, (cc, _) in tools.items():
            version = run(cc, "--version").stdout.strip()
            if tool == "baseline":
                assert "0.3.3" in version, version
            report["tools"][tool] = dict(sha256=checksum(cc), version=version)
        for name in sorted([*EXPECTED, CHECK_ONLY]):
            source = ROOT / "examples" / name
            info = dict(sha256=checksum(source), current={key: check(source, key) for key in tools})
            if args.base_compiler:
                raw = subprocess.check_output(["git", "show", report["base_commit"] + ":examples/" + name], cwd=ROOT)
                entry = Path(tmp) / name
                entry.write_bytes(raw)
                info["base_sha256"] = hashlib.sha256(raw).hexdigest()
                info["original"] = {key: check(entry, key) for key in tools}
                assert info["original"]["baseline"]["exit"] == int(name not in ORIGINAL), name
                if name in ORIGINAL:
                    assert all(row["exit"] == 0 for row in info["original"].values()), name
            report["files"][name] = info
            if name == CHECK_ONLY:
                continue
            assert all(row["exit"] == 0 for row in info["current"].values()), info
            for tool, (cc, root) in tools.items():
                if tool == "baseline" and name not in ORIGINAL:
                    continue
                # The historical compiler sees the unmodified Git blob, not the current example.
                program = entry if tool == "baseline" else source
                for backend in args.backends:
                    exe = Path(tmp) / f"{tool}-{backend}-{source.stem}-{source.suffix[1:]}"
                    p = run(cc, "build", program, "--sysroot", root, "--backend", backend, "-O0", "-o", exe)
                    assert p.returncode == 0, p
                    p = run(exe)
                    assert p.returncode == (42 if name == "simple.aeth" else 0), p
                    assert p.stdout == EXPECTED[name] and not p.stderr, p
                    report["runs"].append(dict(name=name, tool=tool, backend=backend, exit=p.returncode, stdout=p.stdout))

        # Check the two source comments as actual negative cases, never executed.
        for name, old, new, error in [
            ("effect_test", '// println("debug: adding numbers")', 'println("debug: adding numbers")', "effect"),
            ("ownership", "consume_point(p);", "consume_point(p); print_point(&p);", "moved"),
        ]:
            src = (ROOT / "examples" / (name + ".aeth")).read_text()
            assert src.count(old) == 1
            bad = Path(tmp) / "negative.aeth"
            bad.write_text(src.replace(old, new))
            report[error] = {k: check(bad, k, error) for k in tools if k != "baseline"}
    (out / "legacy_examples.json").write_text(json.dumps(report, indent=2) + "\n")
    print(len(report["runs"]), "hosted runs passed,", CHECK_ONLY, report["files"][CHECK_ONLY]["current"])


if __name__ == "__main__":
    main()
