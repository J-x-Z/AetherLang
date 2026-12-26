#!/usr/bin/env python3
"""Check projected types, shapes, patterns and async captures on both front ends."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "tests/regressions/language04/typed.aeth"


def negatives(source, seed):
    def change(*edits):
        text = source
        for before, after in edits:
            assert text.count(before) == 1, before
            text = text.replace(before, after)
        return text

    shape = change(("[1,2,3,4,5,42]", "[1,2,3,4,5]"))
    yield "shape", shape, "E2100", "[1,2,3,4,5]", "length"
    cell = change(("fallback(7,&p)", "fallback(true,&p)"))
    yield "cell", cell, "E2100", "true,&p)", "type mismatch"
    hole = change(("false,true))=>3", "false,true)) if guard=>3"))
    yield "guard", hole, "E2104", "match v", "non-exhaustive"
    duplicate = change(("Group::Idle=>4,", "Group::Idle=>4,\n  Group::Pair((_,true))=>5,"))
    yield "duplicate", duplicate, "E2104", "Group::Pair((_,true))", "unreachable"

    # Keep the consumers well typed so only propagation or capture can fail.
    error = change(("outer<T:Grid>(g:T,fail:bool)->Result<T::Cell,i32>",
                    "outer<T:Grid>(g:T,fail:bool)->Result<T::Cell,bool>"),
                   ("Ready(Result::Err(7))", "Ready(Result::Err(true))"))
    yield "propagate", error, "E2100" if seed else "CORE", "outer<" if seed else "?;", "type mismatch"
    ref = change(("pair:(i32,bool)=(x,true)", "pair:(&i32,bool)=(&x,true)"),
                 ("return pair.0", "return *pair.0"))
    yield "capture", ref, "E2405" if seed else "E2406", "async ||->i32" if seed else "let capture", "reference"


def run(args):
    args.work_dir.mkdir(exist_ok=True, parents=True)
    work = Path(tempfile.mkdtemp(prefix="typed-", dir=args.work_dir.resolve()))
    source = SOURCE.read_text()
    modes = [("llvm", "-O0")] if args.quick else [
        (backend, level) for backend in ("llvm", "c") for level in ("-O0", "-O2")]
    results = {}
    for name, tool in (("native", args.compiler.resolve()), ("seed", args.seed.resolve())):
        out = work / name
        out.mkdir()
        runs, errors = [], {}
        for backend, level in modes:
            binary = out / (backend + level)
            cmd = [tool, "build", SOURCE, "--sysroot", ROOT, "--backend", backend, level, "-o", binary]
            subprocess.run(cmd, cwd=out, check=True, timeout=45)
            p = subprocess.run([binary], cwd=out, timeout=5, capture_output=True, text=True)
            assert p.returncode == 0 and p.stdout == "typed composition ok\n", (cmd, p)
            runs.append(dict(backend=backend, opt=level, status=p.returncode, stdout=p.stdout))

        for label, text, code, token, reason in negatives(source, name == "seed"):
            case = out / (label + ".aeth")
            case.write_text(text)
            cmd = [tool, "check", case, "--sysroot", ROOT, "--error-format", "json"]
            p = subprocess.run(cmd, cwd=out, timeout=15, capture_output=True, text=True)
            assert p.returncode == 1, (cmd, p)
            error = errors[label] = json.loads(p.stderr)
            assert error["code"] == code and reason in error["message"].lower(), (case, error)
            loc = error["location"]
            data = case.read_bytes()
            assert data.count(token.encode()) == 1, token
            start = data.index(token.encode())
            assert Path(loc["file"]).resolve() == case and loc["start"] == start < loc["end"] <= len(data), error
            assert loc["line"] == data.count(b"\n", 0, start) + 1, error
            assert loc["column"] == start - data.rfind(b"\n", 0, start), error
        results[name] = dict(sha256=sha256(tool.read_bytes()).hexdigest(), runs=runs, errors=errors)
    report = args.work_dir / "type-language.json"
    report.write_text(json.dumps(dict(work_dir=str(work), results=results), indent=2) + "\n")
    print(f"Both front ends passed {len(modes)} runs and {len(errors)} diagnostics each. {report}")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without Python -O to enable the assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("compiler", "seed", "work-dir"):
        parser.add_argument("--" + option, type=Path, required=True)
    parser.add_argument("--quick", action="store_true", help="Only run LLVM -O0 and check all diagnostics")
    run(parser.parse_args())
