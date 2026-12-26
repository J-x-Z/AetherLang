#!/usr/bin/env python3
"""Check ownership at the real async inference boundary without linking or loading a model."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile

from measure import ROOT, sdk_environment

SOURCE = ROOT / "examples/security/async_infer.aeth"


def variants(source):
    # Change one site at a time. Point at the relevant source fragment, not
    # a fixed column or one front end's choice of diagnostic span.
    def edit(old, new):
        assert source.count(old) == 1, old
        return source.replace(old, new, 1)

    def before_load_use(statement):
        anchor = "let generation:u64=d.generation;"
        return edit(anchor, statement + "\n    " + anchor)

    load = "let d:own Deployment=load(a)?;"
    task = "let mut task:_=infer(d,row);"
    model = "let model:*NNModel=unsafe {d.model};"
    wait = "await yield_now();"
    borrow = "let view:&own Deployment=&d;"
    score = "let p:f64=score(view,r)?;"
    point = wait + "\n    let p:f64=score(&d,r)?;"
    short = edit(point, "\n    ".join((wait, borrow, score)))
    long = edit(point, "\n    ".join((borrow, wait, score)))
    yield "original", source, None, (), ()
    yield "short_borrow", short, None, (), ()

    show = 'printf("%p",d);'
    yield "print_owner", before_load_use(show), "E2405", (show,), ("owned", "variadic")
    copy = "let plain:Deployment=d;"
    yield "implicit_copy", before_load_use(copy), "E2100", (copy,), ("mismatch", "own")
    unhandled = load.replace("?", "")
    yield "unhandled_load", edit(load, unhandled), "E2100", (unhandled,), ("mismatch", "result")
    second = "let mut again:_=infer(d,row);"
    yield "second_move", edit(task, task + "\n    " + second), "E2301", (second,), ("moved",)

    read = "let ptr:*NNModel=d.model;"
    yield "read_owner", before_load_use(read), "E2405", (read,), ("unsafe", "raw pointer")
    raw = "let model:*NNModel=d.model;"
    yield "read_borrow", edit(model, raw), "E2405", (raw,), ("unsafe", "raw pointer")
    write = "d.model.readonly=false;"
    yield "write_model", edit(model, write + "\n    " + model), "E2405", (write,), ("unsafe", "raw pointer")
    choice = """enum Choice { Empty, Data(*i32) }
struct Boxed { value:Choice }
fn view(x:&own Boxed)->Choice{x.value}
fn main()->i32{0}
"""
    yield "raw_variant", choice, "E2405", ("x.value",), ("raw pointer", "unsafe")
    yield "explicit_variant", choice.replace("x.value","unsafe{x.value}"), None, (), ()
    yield "numeric_variant", choice.replace("*i32","i32"), None, (), ()
    assign = "d.generation=2;"
    update = load.replace("let d:", "let mut d:") + "\n    " + assign
    yield "write_owner", edit(load, update), "E2405", (assign,), ("unsafe", "mutate")
    yield "across_await", long, "E2405", ("async fn infer(", borrow, score), ("reference",)


def run(args):
    args.work_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="deployment-", dir=args.work_dir.resolve()))
    source = SOURCE.read_text()
    tools = {"native": args.compiler.resolve(), "seed": args.seed.resolve()}
    report = dict(source=sha256(source.encode()).hexdigest(), work_dir=str(work),
                  compilers={k: sha256(v.read_bytes()).hexdigest() for k, v in tools.items()}, cases={})
    for name, body, code, anchors, reasons in variants(source):
        case = work / (name + ".aeth")
        case.write_text(body)
        row = report["cases"][name] = {}
        for role, tool in tools.items():
            cmd = [tool, "check", case, "--sysroot", ROOT, "-I", SOURCE.parent, "--error-format", "json"]
            p = subprocess.run(cmd, cwd=work, timeout=30, text=True, capture_output=True, env=sdk_environment())
            assert p.returncode == int(bool(anchors)), (cmd, p)
            row[role] = dict(status=p.returncode)
            if not anchors:
                continue
            error = row[role]["diagnostic"] = json.loads(p.stderr)
            assert error["severity"] == "error" and error["code"] == code, error
            assert all(s in error["message"].lower() for s in reasons), error
            loc = error["location"]
            data = case.read_bytes()
            assert Path(loc["file"]).resolve() == case and 0 <= loc["start"] < loc["end"] <= len(data), error
            assert any(data.count(a) == 1 and data.index(a) <= loc["start"] < data.index(a) + len(a)
                       for a in map(str.encode, anchors)), error
    result = args.work_dir / "deployment-types.json"
    result.write_text(json.dumps(report, indent=2) + "\n")
    print(f"{len(report['cases'])} deployment cases passed on both front ends. {result}")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without Python -O to enable the assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("compiler", "seed", "work-dir"):
        parser.add_argument("--" + option, type=Path, required=True)
    run(parser.parse_args())
