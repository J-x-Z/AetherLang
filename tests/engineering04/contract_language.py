#!/usr/bin/env python3
"""Check source locations, executable witnesses and entry values for two existing contracts."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[2]
DATA = [3, 14, 1, 59, 2, 65, 35, 89]


def position(source, token):
    before = source[:source.index(token)]
    return dict(line=before.count("\n")+1, column=len(before.rsplit("\n", 1)[-1])+1)


def cases():
    views = (ROOT/"tests/regressions/verify04/views.aeth").read_text()
    window = views[views.index("fn slice_value"):views.index("fn caller")]
    queue = (ROOT/"examples/verified/queue/src/lib.aeth").read_text()
    fill = queue[queue.index("pub fn fill"):queue.index("// Value-level")]
    # Make the distinction between the entry value and current parameter observable.
    old = fill.replace("n:u32", "n:mut u32").replace("==n]", "==old(n)]").replace("\n    i\n", "\n    n=0;\n    i\n")
    helper = "\nfn opaque(x:u32)->u32 pure{x}\n"
    return [
        ("slice", window, "checked", "[start+i]", "index"),
        ("inclusive", window.replace("i<end-start", "i<=end-start"),
         "counterexample", "[start+i]", "index out of range"),
        ("opaque-index", window.replace("[start+i]", "[opaque(start+i)]")+helper,
         "unknown", "opaque(start+i)", "contracted"),
        ("fill", fill, "checked", "invariant", "preservation"),
        ("stride", fill.replace("i+=1", "i+=2"), "counterexample", "invariant", "loop invariant"),
        ("opaque-step", fill.replace("i+=1", "i+=opaque(1)")+helper, "unknown", "opaque(1)", "contracted"),
        ("saved", old, "checked", "ensures", "postcondition"),
        ("current", old.replace("old(n)", "n"), "counterexample", "ensures", "postcondition"),
        ("invalid", fill.replace("==n]", "==old(n+1)]"), "rejected", "old(", "old"),
    ]


def run(args):
    args.work_dir.mkdir(exist_ok=True, parents=True)
    work = Path(tempfile.mkdtemp(prefix="contracts-", dir=args.work_dir.resolve()))
    compiler, jxz = args.compiler.resolve(), args.jxz.resolve()
    verify = jxz.with_name("aether-verify")
    if not verify.is_file():
        verify = ROOT/"tools/verify/aether-verify"
    env = dict(os.environ, AETHC=str(compiler), AETHER_BACKEND="llvm", AETHER_VERIFY=str(verify),
               AETHER_PATH=str(ROOT/"stdlib"), AETHER_PYTHON=sys.executable)
    shutil.copytree(ROOT/"examples/verified", work/"project", ignore=shutil.ignore_patterns("target", ".jxz*"))
    app = work/"project/app"
    results, native = {}, []
    for label, body, expected, token, rule in cases():
        source = work/(label+".aeth")
        window = "fn slice_value" in body
        name = "slice_value" if window else "fill"
        values, result = ([DATA, 4, 8, 3], 89) if window else ([29], 29)
        entry = ("let data:[u32;8]=[3,14,1,59,2,65,35,89];return slice_value(&data,4,8,3) as i32;"
                 if window else "return fill(29) as i32;")
        source.write_text(body+"\nfn main()->i32{"+entry+"}\n")

        def request(status, *options):
            cmd = [jxz, "verify", source, "--function", name, "--json", *options]
            p = subprocess.run(cmd, cwd=app, env=env, capture_output=True, text=True, timeout=30)
            assert p.returncode == status, (label, cmd, p.returncode, p.stdout[-500:], p.stderr)
            return json.loads(p.stdout)

        status = {"checked": 0, "counterexample": 1, "unknown": 2, "rejected": 2}[expected]
        report = request(status, "--strict")
        (work/(label+".json")).write_text(json.dumps(report, indent=2)+"\n")
        at = position(body, token)
        row = results[label] = dict(function=name, outcome=expected, status=status, at=at)
        if expected == "rejected":
            assert report["kind"] == "unknown" and "front end failed" in report["error"]
            assert "results" not in report
            failed = subprocess.run([compiler, "check", "--error-format", "json", source], cwd=work,
                                    env=env, capture_output=True, text=True, timeout=30)
            error = row["diagnostic"] = json.loads(failed.stderr)
            assert failed.returncode == 1 and rule in error["message"]
            assert all(error["location"][k] == v for k, v in at.items()), error
            continue
        item, = report["results"]
        assert item["kind"] == expected and item["name"] == name
        assert report["counts"][expected] == 1
        if expected == "checked":
            claims = item["claims"]
            assert any(c["rule"] == rule and all(c[k] == v for k,v in at.items()) for c in claims)
            if window:
                assert any(c["rule"] == "index" and c["bounds"] == [0, 7] for c in claims)
            else:
                assert {"initiation", "preservation", "postcondition"} <= {c["rule"] for c in claims}
            rejected = [DATA, 4, 4, 0] if window else [33]
            excluded = row["outside"] = request(1, "--execute", json.dumps(rejected))
            assert excluded["kind"] == "excluded" and "precondition" in excluded["reason"]
            native.append((source, result))
        else:
            assert item["at"] == at and item["reason"]
            row["reason"] = item["reason"]
            if expected == "counterexample":
                witness = row["witness"] = item["witness"]
                assert witness["trap"] == rule and all(witness[k] == v for k,v in at.items())
                replay = row["execution"] = request(1, "--execute", json.dumps(witness["args"]))
                assert replay["kind"] == "trap" and replay["line"] == at["line"] and replay["reason"] == rule
                continue
            assert rule in item["reason"] and "witness" not in item
        # A concrete execution can succeed even where the proof is unknown.
        execution = row["execution"] = request(0, "--execute", json.dumps(values))
        assert execution["kind"] == "execution" and execution["result"] == result, execution
    runs = []
    for source, result in native:
        for backend in ("c", "llvm"):
            for level in ("-O0", "-O2"):
                binary = work/(source.stem+"-"+backend+level)
                cmd = [compiler, "build", source, "--backend", backend, level, "--sysroot", ROOT, "-o", binary]
                subprocess.run(cmd, env=env, cwd=work, check=True, capture_output=True, timeout=45)
                exit_code = subprocess.run([binary], cwd=work, env=env, timeout=5).returncode
                assert exit_code == result, (source, backend, level, exit_code)
                runs.append(dict(case=source.stem, backend=backend, opt=level, returned=exit_code))
    tools = {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (compiler, jxz, verify)}
    evidence = dict(work_dir=str(work), tools=tools, results=results, native=runs)
    report = args.work_dir/"contract-language.json"
    report.write_text(json.dumps(evidence, indent=2)+"\n")
    print(f"{len(results)} contract cases and {len(runs)} native returns passed. {report}")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without Python -O to enable the assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("compiler", "jxz", "work-dir"):
        parser.add_argument("--"+name, type=Path, required=True)
    run(parser.parse_args())
