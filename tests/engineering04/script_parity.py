"""Logical lines, numeric labels, Unicode symbols and script diagnostic parity."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

from measure import ROOT, build, checksum, sample

FIXTURES = ROOT / "tests/regressions/script04"


def marked(text):
    """The marker identifies the failing occurrence independently of either compiler."""
    prefix, rest = text.split("«")
    token, suffix = rest.split("»")
    source = prefix + token + suffix

    def pos(s):
        line = s.rsplit("\n", 1)[-1]
        return len(s.encode()), s.count("\n") + 1, len(line) + 1, len(line.encode("utf-16-le")) // 2

    start, line, column, utf16 = pos(prefix)
    end, end_line, end_column, end_utf16 = pos(prefix + token)
    return source, dict(start=start, end=end, line=line, column=column,
                        end_line=end_line, end_column=end_column,
                        utf16_column=utf16, end_utf16_column=end_utf16)


def lsp_diagnostics(compiler, path, edits, extra=()):
    def frame(method, params=None, **extra):
        body = json.dumps(dict(jsonrpc="2.0", method=method, params=params, **extra),
                          ensure_ascii=False).encode()
        return f"Content-Length: {len(body)}\r\n\r\n".encode() + body

    uri = path.as_uri()
    stream = bytearray(frame("initialize", dict(capabilities={}), id=1))
    stream += frame("initialized", {})
    for version, text in enumerate(edits, 1):
        doc = dict(uri=uri, version=version)
        if version == 1:
            stream += frame("textDocument/didOpen", dict(textDocument=dict(**doc, languageId="aether", text=text)))
        else:
            stream += frame("textDocument/didChange", dict(textDocument=doc, contentChanges=[dict(text=text)]))
    stream += frame("shutdown", id=2) + frame("exit")
    process = subprocess.run([compiler, "lsp", *extra], cwd=path.parent, input=bytes(stream), capture_output=True, timeout=30)
    assert process.returncode == 0, (compiler, process.stderr[:400])
    wire = process.stdout
    published = []
    replies = set()
    while wire:
        header, sep, wire = wire.partition(b"\r\n\r\n")
        assert sep, (compiler, header[:200])
        length = int(header.split(b":", 1)[1].split(b"\r\n", 1)[0])
        message = json.loads(wire[:length])
        wire = wire[length:]
        assert "error" not in message, (compiler, message)
        if "id" in message:
            replies.add(message["id"])
        if message.get("method") == "textDocument/publishDiagnostics":
            params = message["params"]
            assert params["uri"] == uri, params
            published.append([d for d in params["diagnostics"] if d["severity"] == 1])
    assert {1, 2} <= replies and len(published) == len(edits), (compiler, replies, len(published))
    return published


def check_locations(tool, compiler, out):
    # The same spelling can occur in a string, declaration or earlier branch.
    # A line search or a character offset interpreted as bytes must fail here.
    cases = {
        "name": "def calc() -> int:\n    名 = 3\n    return 名 + «缺失»\n",
        "emoji": 'def calc() -> int:\n    return "😀缺失" + «缺失»\n',
        "crlf": "def calc() -> int:\r\n    名 = 3\r\n    if True:\r\n        return (名 * (1 + «缺失»))\r\n    return 0\r\n",
        "continuation": "def calc() -> int:\n    return (1 +\n            «缺失» * 2)\n",
        "argument": "def read(x: int) -> int:\n    return x\ndef calc() -> int:\n    return read(«absent» + 1)\n",
        "index": "def calc() -> int:\n    xs = [1, 2]\n    return xs[«missing»]\n",
        "unary": "def calc() -> int:\n    return -«missing»\n",
        "inference": "def calc() -> int:\n    return int(«missing»)\n",
        "inferred-call": "def calc() -> int:\n    return int(«absent»(3))\n",
        "self-init": "def calc() -> int:\n    x = «x» + 1\n    return x\n",
        "branch": "def calc(ok: bool) -> int:\n    if ok:\n        later = 3\n    return 1 + «later»\n",
        "zero-trips": "def calc() -> int:\n    for i in range(0):\n        pass\n    return «i»\n",
        "branch-write": "def calc(ok: bool) -> int:\n    if ok:\n        x = 3\n    «x» += 1\n    return x\n",
        "compound": "def calc() -> int:\n    x = 1\n    x += «缺失»\n    return x\n",
        "target": "def calc() -> int:\n    «missing» += 1\n    return 2\n",
        "lambda": "def calc() -> int:\n    f = lambda (x: int): x + «missing»\n    return f(2)\n",
        "call": "def calc() -> int:\n    return 1 + «absent»(3)\n",
        "parameter": "def calc(名: int, «名»: int) -> int:\n    return 名\n",
        "parameter-type": "def calc(名: int, «名»: bool) -> int:\n    return missing\n",
        "lambda-parameter": "def calc() -> int:\n    f = lambda (x: int, «x»: int): x\n    return f(1, 2)\n",
        "function": "def calc() -> int:\n    return 1\ndef «calc»() -> int:\n    return 0\n",
        "arity": "def calc() -> int:\n    «print»(1, 2)\n    return 0\n",
        "break": "def calc() -> int:\n    «break»\n    return 0\n",
        "for": "def calc() -> int:\n    «for» i in missing(3):\n        pass\n    return 0\n",
    }
    syntax = {
        "dedent": "def calc() -> int:\n    名 = 1\n  «return» 名\n",
        "unindented": "def calc() -> int:\n«return» 1\n",
        "mismatch": "def calc() -> int:\n    return 3 + (4«]»\n",
        "operator": "def calc() -> int:\n    return 3 + «*» 4\n",
        # The seed points to the actual tab and opening delimiter. The
        # self-host diagnoses the token after indentation or the missing close.
        "tab": ("def calc() -> int:\n«\t»return 1\n" if tool == "seed"
                else "def calc() -> int:\n\t«return» 1\n"),
        "incomplete": ("def calc() -> int:\n    return 3 + «(»4\n" if tool == "seed"
                       else "def calc() -> int:\n    return 3 + (4\n«»"),
    }
    clean = "def calc() -> int:\n    名 = 3\n    缺失 = 4\n    return 名 + 缺失\n"
    overlay = out / "repaired.ath"
    overlay.write_bytes(clean.encode())
    sample([compiler, "check", overlay, "--backend", "c"])
    edits, rows = [], []
    for name, text in {**cases, **syntax}.items():
        source, expected = marked(text)
        path = out / ("location-" + name + ".ath")
        path.write_bytes(source.encode())
        p = subprocess.run([compiler, "check", path, "--backend", "c", "--error-format", "json"],
                           capture_output=True, timeout=15)
        assert p.returncode == 1 and not p.stdout, (tool, name, p)
        diagnostic = json.loads(p.stderr)
        assert diagnostic["severity"] == "error" and diagnostic["code"], diagnostic
        if name in {"parameter", "parameter-type", "lambda-parameter"}:
            assert diagnostic["code"] == "E2003", diagnostic
        elif name in {"branch", "zero-trips", "branch-write"}:
            assert diagnostic["code"] == "E1101", diagnostic
        elif name in cases and name not in {"function", "arity", "break", "for"}:
            assert diagnostic["code"] == "E2001", diagnostic
        elif tool == "seed":
            assert diagnostic["code"] == ("E1100" if name in syntax else "E1101"), diagnostic
        if name == "name":
            assert "缺失" in diagnostic["message"], diagnostic
        loc = diagnostic["location"]
        assert Path(loc["file"]) == path and path.read_bytes() == source.encode()
        assert {k: loc[k] for k in expected} == expected, (tool, name, loc, expected)
        edits.extend((source, clean))
        rows.append(dict(tool=tool, name=name, code=diagnostic["code"], location=loc))
    published = lsp_diagnostics(compiler, overlay, edits)
    for i, row in enumerate(rows):
        loc = row["location"]
        expected = dict(start=dict(line=loc["line"] - 1, character=loc["utf16_column"]),
                        end=dict(line=loc["end_line"] - 1, character=loc["end_utf16_column"]))
        errors, repaired = published[2*i:2*i + 2]
        assert len(errors) == 1 and not repaired, (row, errors, repaired)
        assert (errors[0]["code"], errors[0]["range"]) == (row["code"], expected), (row, errors)
        row.update(lsp=errors[0]["range"], cleared=True)
    assert overlay.read_bytes() == clean.encode()
    return rows


def implicit_types(out):
    # Only make/read_cell are in Script scope. Their Result head lives in a
    # dependency, while the two nominal Cell payloads have identical layouts.
    module = """use result::Result;
pub struct Cell { n:i32 }
pub fn make(n:i32)->Result<Cell,i32> { Result::Ok(Cell{n:n}) }
pub fn read_cell(r:Result<Cell,i32>)->i32 {
    match r { Result::Ok(v)=>v.n, Result::Err(e)=>e }
}
"""
    for name in ("values", "second"):
        (out / (name + ".aeth")).write_text(module)
    (out / "__aeth_script_types.aeth").write_text("pub struct T1 { value:i32 }\n")
    (out / "hidden.aeth").write_text("struct Secret { n:i32 }\npub fn secret()->Secret { Secret { n:1 } }\n")
    minimal = out / "indirect.ath"
    minimal.write_text("from values import make, read_cell\ndef main():\n    return read_cell(make(0))\n")
    locals_ = out / "indirect_locals.ath"
    locals_.write_text("""from second import read_cell as consume, make as other
from values import make, read_cell
from __aeth_script_types import T1

def main():
    __aeth_m2_Result = 1
    __aeth_script_types = 2
    if __aeth_m2_Result < __aeth_script_types:
        v = make(7)
    else:
        v = make(0)
    u = other(13)
    return read_cell(v) + consume(u) - 20
""")
    return [(minimal, b""), (locals_, b"")]


def reject_implicit_names(tool, compiler, out):
    invalid = {
        "distinct": "from second import make\nfrom values import read_cell\ndef main():\n    return read_cell(make(1))\n",
        "private": "from hidden import Secret\ndef main():\n    return 0\n",
        "not_reexported": "from values import Result\ndef main():\n    return 0\n",
    }
    if tool == "seed":
        # Script's typed import reader must not open a private record merely
        # because it occurs in a public signature.
        invalid["private_result"] = "from hidden import secret\ndef main():\n    v = secret()\n    return 0\n"
    rows = []
    for name, source in invalid.items():
        path = out / ("indirect-" + name + ".ath")
        path.write_text(source)
        p = subprocess.run([compiler, "check", path, "--sysroot", ROOT, "--backend", "c",
                            "--error-format", "json"], capture_output=True, timeout=15)
        assert p.returncode == 1 and not p.stdout, (tool, name, p)
        diagnostic = json.loads(p.stderr)
        if name == "distinct":
            # Seed spans cover the call. Native spans cover its initial name.
            token = "«make(1)»" if tool == "seed" else "«make»(1)"
            _, expected = marked(source.replace("make(1)", token))
            loc = diagnostic["location"]
            assert Path(loc["file"]) == path and {k: loc[k] for k in expected} == expected, diagnostic
            message = (("Type" if tool == "seed" else "type")
                       + " mismatch: expected result::Result<values::Cell, i32>, "
                         "got result::Result<second::Cell, i32>")
            assert (diagnostic["code"], diagnostic["message"]) == ("E2100", message), diagnostic
            repaired = source.replace("from second", "from values")
            errors, clean = lsp_diagnostics(compiler, path, [source, repaired], ["--sysroot", ROOT])
            assert not clean and len(errors) == 1 and errors[0]["message"] == message, (errors, clean)
            assert errors[0]["code"] == "E2100" and errors[0]["range"] == dict(
                start=dict(line=loc["line"] - 1, character=loc["utf16_column"]),
                end=dict(line=loc["end_line"] - 1, character=loc["end_utf16_column"])), errors
        else:
            assert "private" in diagnostic["message"] or "no public import" in diagnostic["message"], diagnostic
            assert "__aeth_m" not in diagnostic["message"], diagnostic
        rows.append(dict(tool=tool, name=name, code=diagnostic["code"]))
    return rows


def run(args):
    out = args.work_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    tools = {"self": args.compiler.resolve()}
    if args.seed:
        tools["seed"] = args.seed.resolve()
    matrix = [("c", 2)] if args.quick else [(b, o) for b in ("c", "llvm") for o in (0, 2)]
    records = {"runs": [], "rejects": [], "classified": [], "locations": [], "import_rejects": []}
    multiline = (FIXTURES / "grouping.ath").read_text()
    crlf = out / "换行.ath"
    crlf.write_bytes(multiline.replace("\n", "\r\n").encode())
    output = "你好，Aether! ' []\n".encode()
    examples = [(FIXTURES/"linkage.aeth", b""), (crlf, output), (FIXTURES/"precedence.ath", b"")]
    # The checked-in version is canonical, including comments and indentation.
    operators = FIXTURES/"precedence.ath"
    uneven = out / "uneven.ath"
    uneven.write_bytes(operators.read_bytes().replace(b"~2 * 3", b"~ 2*3").replace(b"or -7", b"or - 7"))
    assert uneven.read_bytes() != operators.read_bytes()
    for src in (uneven, operators):
        assert sample([tools["self"], "fmt", src])[0] == operators.read_bytes()
    if not args.quick:
        examples.append((uneven, b""))
    examples.extend(implicit_types(out))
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
        "ordered-bool": "def main():\n    if (True == False) < True:\n        return 1\n    return 0\n",
        "chained-order": "def main():\n    if 1 < 2 < 3:\n        return 1\n    return 0\n",
        "non-integral-complement": "def main():\n    return ~0.25\n",
        "bool-complement": "def main():\n    return ~True\n",
    }
    for tool, compiler in tools.items():
        records["locations"].extend(check_locations(tool, compiler, out))
        records["import_rejects"].extend(reject_implicit_names(tool, compiler, out))
        for f, expected in examples:
            sample([compiler, "check", f, "--sysroot", ROOT, "--backend", "c"])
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
          len(records["locations"]), "CLI/LSP ranges and repairs,",
          len(records["import_rejects"]), "type visibility and identity rejections,",
          len(records["classified"]), "full Unicode comparisons")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--compiler", type=Path, required=True)
    p.add_argument("--seed", type=Path)
    p.add_argument("--quick", action="store_true")
    run(p.parse_args())
