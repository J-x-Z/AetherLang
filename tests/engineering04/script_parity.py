"""Logical lines, numeric labels, Unicode symbols and script diagnostic parity."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

from measure import ROOT, build, checksum, sample

FIXTURES = ROOT / "tests/regressions/script04"


def run(args):
    out = args.work_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    tools = {"self": args.compiler.resolve()}
    if args.seed:
        tools["seed"] = args.seed.resolve()
    matrix = [("c", 2)] if args.quick else [(b, o) for b in ("c", "llvm") for o in (0, 2)]
    records = {"runs": [], "rejects": [], "classified": []}
    multiline = (FIXTURES / "grouping.ath").read_text()
    crlf = out / "换行.ath"
    crlf.write_bytes(multiline.replace("\n", "\r\n").encode())
    output = "你好，Aether! ' []\n".encode()
    examples = [(FIXTURES/"linkage.aeth", b""), (crlf, output)]
    if not args.quick:
        extra = out / "quotes.ath"
        extra.write_text("def main():\n    print('quoted \"#\"')\n" +
                         r"""    print('it\'s \x41\u{4e2d}')""" + "\n    return 0")
        examples.extend([(FIXTURES/"grouping.ath", output), (extra, b'quoted "#"\n'+"it's A中\n".encode())])
    invalid = {
        "tab": "def main():\n\treturn 0\n",
        "mixed": "def main():\n    x = 2\n\treturn x-2\n",
        "dedent": "def main():\n    if True:\n        return 0\n      return 1\n",
        "open": "def main():\n    return (0\n",
        "mismatch": "def main():\n    return (0]\n",
        "group-budget": "def main():\n    return "+"("*300+"0"+")"*300+"\n",
        "quote": "def main():\n    print('unterminated)\n",
        "escape": r"def main():"+"\n"+r"    print('\q')"+"\n",
        "invalid-start": "def main():\n    ٢首 = 1\n    return 0\n",
        "invalid-part": "def main():\n    尾🚀 = 2\n    return 0\n",
        "missing": "def area(r) -> int:\n    return r\ndef main():\n    return 0\n",
        "duplicate": "def area(r: int,\n         r: int) -> int:\n    return r\ndef main():\n    return 0\n",
        "comptime": "@comptime\ndef gen():\n    pass\ndef main():\n    return 0\n",
    }
    for tool, compiler in tools.items():
        for f, expected in examples:
            sample([compiler, "check", f, "--backend", "c"])
            for backend, opt in matrix:
                exe = out / f"{tool}-{f.stem}-{backend}-{opt}"
                meta = build(compiler, f, exe, backend, opt)
                data, _ = sample([exe])
                assert data == expected, (tool, f, data)
                records["runs"].append(dict(tool=tool, name=f.name, **meta))
        for key, text in invalid.items():
            f = out / (key+".ath")
            f.write_text(text)
            p = subprocess.run([compiler, "check", f, "--backend", "c", "--error-format", "json"],
                               timeout=10, capture_output=True)
            assert p.returncode == 1, (tool, key, p)
            e = json.loads(p.stdout+p.stderr)
            loc = e["location"]
            assert e["severity"] == "error" and Path(loc["file"]) == f
            if key == "comptime":
                assert "@comptime" in e["message"]
            if key == "duplicate":
                assert loc["line"] == 2, (tool, e)
            if key in ("duplicate", "missing") and tool == "seed":
                assert loc["column"] == 10, e
            records["rejects"].append(dict(tool=tool, name=key, line=loc["line"],
                                           column=loc["column"], code=e["code"], reason=e["message"]))
    if not args.quick:
        # No locale or network dependency. Compare actual compiled calls over
        # the entire non-ASCII code space, including the invalid surrogate range.
        generator = out/"generate"
        sample(["rustc","--edition","2021","-O",ROOT/"scripts/identifier_ranges.rs","-o",generator])
        table = ROOT/"src_aether/core/identifier_data.aeth"
        assert sample([generator])[0] == table.read_bytes(), "review the pinned Rust Unicode version"
        oracle, _ = sample([generator, "--oracle"])
        assert len(oracle) == 0x110000-128
        for backend in ("c", "llvm"):
            exe = out/("classes-"+backend)
            build(tools["self"], FIXTURES/"classes.aeth", exe, backend, 2,
                  ["--module", f"identifier_data={table}"])
            data, _ = sample([exe])
            assert data == oracle
            records["classified"].append(dict(backend=backend, codepoints=len(data),
                                               table=checksum(table), sha256=hashlib.sha256(data).hexdigest()))
    (out/"script.json").write_text(json.dumps(records, indent=2, ensure_ascii=False)+"\n")
    print(len(records["runs"]), "executions,", len(records["rejects"]), "diagnostics,",
          len(records["classified"]), "full Unicode comparisons")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--compiler", type=Path, required=True)
    p.add_argument("--seed", type=Path)
    p.add_argument("--quick", action="store_true")
    run(p.parse_args())
