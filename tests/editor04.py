#!/usr/bin/env python3
"""Exercise the self-hosted editor against a real pair of mapped package versions."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import time


def digest(data):
    return hashlib.sha256(data).hexdigest()


def request(key, method, params=None):
    return dict(jsonrpc="2.0", id=key, method=method, params=params or {})


def opened(p, text=None, version=1):
    if text is None:
        text = p.read_bytes().decode()
    return dict(jsonrpc="2.0", method="textDocument/didOpen",
                params=dict(textDocument=dict(uri=p.as_uri(), text=text, version=version)))


def changed(p, text, version=2):
    return dict(jsonrpc="2.0", method="textDocument/didChange",
                params=dict(textDocument=dict(uri=p.as_uri(), version=version), contentChanges=[dict(text=text)]))


def position(text, pos):
    prefix = text[:pos]
    return dict(line=prefix.count("\n"), character=len(prefix.rsplit("\n", 1)[-1].encode("utf-16-le")) // 2)


def query(key, method, p, needle=None, *, text=None, skip=0, **params):
    if needle is not None:
        if text is None:
            text = p.read_bytes().decode()
        params["position"] = position(text, text.index(needle) + skip)
    return request(key, "textDocument/" + method, dict(textDocument=dict(uri=p.as_uri()), **params))


def frame(message):
    body = json.dumps(message, ensure_ascii=False).encode()
    return f"Content-Length: {len(body)}\r\n\r\n".encode() + body


def decode(raw):
    packets = []
    while raw:
        head, sep, body = raw.partition(b"\r\n\r\n")
        assert sep and head.startswith(b"Content-Length: ")
        count = int(head.split(b":")[1])
        assert len(body) >= count
        packets.append(json.loads(body[:count]))
        raw = body[count:]
    return packets


class Suite:
    def __init__(self, compiler, work):
        self.compiler = compiler.resolve()
        self.work = work.resolve()
        self.work.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix="editor-", dir=self.work))
        self.files = {}
        self.old = self.file("package 1 Ω/mod.aeth", "pub fn answer(x:i32)->i32{return x+7;}\n"
                             "pub fn another(x:i32)->i32{return x-3;}\nfn hidden()->i32{return 1;}\n")
        self.new = self.file("package 2/mod.aeth", "pub fn answer(x:i32)->i32{return x+9;}\n"
                             "pub fn contrast()->i32{return 20;}\n")
        self.facade = self.file("api/mod.aeth", "pub use alpha::{answer as public_answer, another};\n"
                                "pub use alpha as underlying;\n")
        self.flags = ["--module", f"alpha={self.old}", "--module", f"beta={self.new}",
                      "--module", f"facade={self.facade}", "--sysroot", str(Path(__file__).resolve().parents[1])]
        self.results = dict(compiler=str(self.compiler), sha256=digest(self.compiler.read_bytes()),
                            flags=self.flags, root=str(self.root), checks=[])
        self.report = self.work / "editor04.json"

    def file(self, name, value):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(value.encode())
        self.files[p] = value.encode()
        return p

    def session(self, name, *messages, errors=0, versioned=False):
        caps = dict(workspace=dict(workspaceEdit=dict(documentChanges=versioned)))
        init = request(1, "initialize", dict(rootUri=self.root.as_uri(), capabilities=caps))
        stream = [init, *messages, request(999, "shutdown"), dict(jsonrpc="2.0", method="exit")]
        raw = b"".join(map(frame, stream))
        cmd = [str(self.compiler), "lsp", *self.flags]
        start = time.monotonic()
        run = subprocess.run(cmd, input=raw, capture_output=True, timeout=45)
        (self.root / f"{name}.input").write_bytes(raw)
        (self.root / f"{name}.stdout").write_bytes(run.stdout)
        (self.root / f"{name}.stderr").write_bytes(run.stderr)
        assert run.returncode == 0, (name, run.stderr)
        assert run.stderr == b"aether-core lsp: invalid document update or document budget exceeded\n" * errors
        packets = decode(run.stdout)
        by = {msg["id"]: msg for msg in packets if "id" in msg}
        assert len(by) == sum("id" in m for m in stream) and by[999]["result"] is None
        assert all(path.read_bytes() == expected for path, expected in self.files.items()), name
        self.results["checks"].append(dict(name=name, seconds=time.monotonic()-start,
                                           replies=len(by), sha256=digest(run.stdout)))
        self.report.write_text(json.dumps(self.results, indent=2) + "\n")
        return by, [m["params"] for m in packets if m.get("method") == "textDocument/publishDiagnostics"]


def navigation(s):
    p = s.file("app/main.aeth", "use alpha as first; use beta as second; use facade as api;\r\n"
               "use alpha::{answer as local, another};\r\n"
               'fn main()->i32{let msg:*u8="😀é";return first::answer(2)+second::answer(3)'
               "+api::public_answer(4)+local(5)+another(6);}\r\n")
    by, notifications = s.session("mapped", opened(p),
        query(2, "definition", p, "answer as local"), query(3, "definition", p, "local, another"),
        query(4, "definition", p, "answer(2)"), query(5, "definition", p, "answer(3)"),
        query(6, "definition", p, "public_answer(4)"), query(7, "definition", p, "another}"),
        query(8, "completion", p, "answer(2)"), query(9, "completion", p, "answer(3)"),
        query(10, "completion", p, "public_answer(4)"), query(11, "completion", p, "answer(2)", skip=3),
        query(12, "references", p, "answer(2)", context=dict(includeDeclaration=True)))
    assert notifications and all(not doc["diagnostics"] for doc in notifications), notifications
    for key in (2, 3, 4, 5, 6, 7):
        target = by[key]["result"]
        assert target["uri"] == (s.new if key == 5 else s.old).as_uri()
        assert target["range"]["start"] == dict(line=int(key == 7), character=7)
    for key, names in [(8, ["answer", "another"]), (9, ["answer", "contrast"]),
                       (10, ["public_answer", "another", "underlying"]), (11, ["answer"])]:
        assert sorted(item["label"] for item in by[key]["result"]) == sorted(names), by[key]
    refs = by[12]["result"]
    assert {m["uri"] for m in refs} == {p.as_uri(), s.old.as_uri(), s.facade.as_uri()}
    assert len(refs) == len({json.dumps(ref, sort_keys=True) for ref in refs})
    assert len(refs) == 8, refs
    incomplete = "use facade as api; fn main()->i32{return api::underlying::an"
    partial_import = "use beta::cont"
    by, _ = s.session("incomplete", opened(p, incomplete),
        query(2, "completion", p, "::an", skip=4, text=incomplete),
        changed(p, partial_import), query(3, "completion", p, "::cont", skip=6, text=partial_import))
    assert sorted(item["label"] for item in by[2]["result"]) == ["another", "answer"], by
    assert [item["label"] for item in by[3]["result"]] == ["contrast"], by
    source = p.read_bytes().decode()
    bad = changed(p, "corrupt")
    midpoint = position(source, source.index("😀"))
    midpoint["character"] += 1
    bad["params"]["contentChanges"] = [dict(text=source), dict(range=dict(start=midpoint, end=midpoint), text="x")]
    beyond = changed(p, "wrong", 3)
    invalid = dict(line=100, character=0)
    beyond["params"]["contentChanges"][0]["range"] = dict(start=invalid, end=invalid)
    by, _ = s.session("invalid-position", opened(p), bad, beyond, query(2, "definition", p, "answer(2)"), errors=2)
    assert by[2]["result"]["uri"] == s.old.as_uri()


def byte_offset(text, pos):
    line, col = pos["line"], pos["character"]
    lines = text.split("\n")
    assert 0 <= line < len(lines) and col >= 0
    raw = lines[line].encode("utf-16-le")
    assert 2*col <= len(raw)
    prefix = raw[:2*col].decode("utf-16-le")
    return sum(len(x)+1 for x in lines[:line]) + len(prefix)


def apply(text, edits):
    ranges = [(byte_offset(text, edit["range"]["start"]), byte_offset(text, edit["range"]["end"]),
               edit["newText"]) for edit in edits]
    limit = len(text)
    for start, end, value in sorted(ranges, reverse=True):
        assert 0 <= start <= end <= limit
        text = text[:start] + value + text[end:]
        limit = start
    return text


def rename(s):
    source = ("use alpha::{answer, another}; use beta as second; use facade as api;\r\n"
              'fn main()->i32{let text:*u8="😀 answer";return answer(1)+answer(2)'
              "+second::answer(3)+api::public_answer(4);}\r\n// answer\r\n")
    p = s.file("app/rename.aeth", source)
    q = s.file("other/main.aeth", "use alpha::answer as local; fn main()->i32{return local(3);}\n")
    by, diagnostics = s.session("rename-export", opened(p, version=7), opened(q, version=4),
        query(2, "prepareRename", p, "answer(1)"), query(3, "rename", p, "answer(1)", newName="compute_result"),
        query(4, "definition", p, "answer(1)"), query(5, "rename", q, "local(3)", newName="run"),
        query(6, "prepareRename", q, "local(3)"), versioned=True)
    assert by[1]["result"]["capabilities"]["renameProvider"]["prepareProvider"]
    assert not any(d["diagnostics"] for d in diagnostics), diagnostics
    assert by[2]["result"] == dict(placeholder="answer", range=dict(
        start=position(source, source.index("answer(1)")), end=position(source, source.index("answer(1)")+6)))
    assert by[4]["result"]["uri"] == s.old.as_uri()
    assert by[5]["error"]["code"] == -32803 and by[6]["result"] is None
    changes = {r["textDocument"]["uri"]: r for r in by[3]["result"]["documentChanges"]}
    assert set(changes) == {f.as_uri() for f in (p, q, s.old, s.facade)}, changes
    expected = {
        p: source.replace("{answer,", "{compute_result,").replace("return answer(1)+answer(2)",
                                                                  "return compute_result(1)+compute_result(2)"),
        q: q.read_text().replace("::answer as", "::compute_result as"),
        s.old: s.old.read_text().replace("fn answer(", "fn compute_result("),
        s.facade: s.facade.read_text().replace("{answer as", "{compute_result as"),
    }
    copies = {}
    for f, result in expected.items():
        change = changes[f.as_uri()]
        assert change["textDocument"]["version"] == {p: 7, q: 4}.get(f)
        edited = apply(s.files[f].decode(), change["edits"])
        assert edited == result, (f, edited, result)
        copies[f] = s.file("edited/" + str(f.relative_to(s.root)), edited)
    # Independently replay the client's changes through the real CLI resolver.
    flags = [flag.replace(str(s.old), str(copies[s.old])).replace(str(s.facade), str(copies[s.facade]))
             for flag in s.flags]
    for entry in (p, q):
        subprocess.run([s.compiler, "check", copies[entry], *flags], check=True, capture_output=True, timeout=20)
    invalid = ["another", "fn", "1bad", "bad.name", "a\x00b", "new value"]
    by, _ = s.session("rename-invalid", opened(p),
        *[query(10+i, "rename", p, "answer(1)", newName=name) for i, name in enumerate(invalid)],
        query(20, "rename", p, "main()", newName="helper"),
        query(21, "rename", p, "answer(1)", newName="valid"))
    assert all(by[k]["error"]["code"] == -32803 for k in [*range(10, 10+len(invalid)), 20]), by
    assert len(by[21]["result"]["changes"]) == 3
    dirty = s.old.read_text().replace("+7", "+70")
    save_notice = dict(method="textDocument/didSave", params=dict(textDocument=dict(uri=s.old.as_uri())))
    close = dict(method="textDocument/didClose", params=dict(textDocument=dict(uri=s.old.as_uri())))
    by, _ = s.session("rename-unsaved", opened(p), opened(s.old), changed(s.old, dirty), save_notice,
        query(2, "rename", p, "answer(1)", newName="valid"), close,
        query(3, "rename", p, "answer(1)", newName="valid"),
        changed(p, source+"// dirty\n"), query(4, "rename", p, "answer(1)", newName="valid"),
        query(5, "prepareRename", p, "answer(1)"))
    for key in (2, 4, 5):
        assert by[key]["error"]["code"] == -32803 and "save" in by[key]["error"]["message"], by
    assert len(by[3]["result"]["changes"]) == 3
    # Different byte, scalar and UTF-16 lengths, plus two occurrences on one line.
    text = "fn 测算(𝛕值:i32)->i32{𝛕值+𝛕值}\nfn main()->i32{测算(0)}"
    language = s.file("app/unicode.aeth", text)
    by, notes = s.session("rename-unicode", opened(language),
        query(2, "rename", language, "𝛕值+", skip=1, newName="总数٢"),
        query(3, "rename", language, "𝛕值+", newName="٢首"),
        query(4, "rename", language, "𝛕值+", newName="尾🚀"),
        query(5, "definition", language, "测算(0)"),
        query(6, "completion", language, "测算(0)", skip=1))
    assert not any(d["diagnostics"] for d in notes), notes
    edits = by[2]["result"]["changes"][language.as_uri()]
    assert len(edits)==3 and apply(text, edits)==text.replace("𝛕值","总数٢")
    assert by[3]["error"]["code"]==by[4]["error"]["code"]==-32803
    assert by[5]["result"]["range"]=={"start":position(text,3),"end":position(text,5)},by[5]
    assert "测算" in [x["label"] for x in by[6]["result"]],by[6]
    local = s.file("app/local.aeth", "fn main()->i32{let x:i32=1;{let x:i32=2;x;}return x;}")
    by, _ = s.session("rename-shadow", opened(local),
        query(2, "rename", local, "x:i32=2", newName="nested"))
    edited = apply(local.read_text(), by[2]["result"]["changes"][local.as_uri()])
    assert edited == "fn main()->i32{let x:i32=1;{let nested:i32=2;nested;}return x;}"
    # The modified source remains valid even when a previously unrelated
    # reference would be captured by an inner binding. Both directions matter.
    for index, (outer, inner) in enumerate([("x", "y"), ("y", "x")]):
        capture = s.file(f"app/capture{index}.aeth",
            f"fn f()->i32{{let {outer}:i32=1;{{let {inner}:i32=2;return x+y;}}}}")
        by, notes = s.session(f"rename-capture{index}", opened(capture),
            query(2, "rename", capture, "x:i32", newName="y"))
        assert not any(d["diagnostics"] for d in notes), notes
        assert by[2]["error"]["code"] == -32803, by
    generic = s.file("app/generic.aeth", "pub fn identity<T>(a:T)->T{return a;}\n"
                     "fn main()->i32{return identity(3)+identity(4);}")
    by, notes = s.session("rename-generic", opened(generic),
        query(2, "rename", generic, "identity(3)", newName="pass_through"))
    assert not any(d["diagnostics"] for d in notes), notes
    edits = by[2]["result"]["changes"][generic.as_uri()]
    assert len(edits) == 3 and apply(generic.read_text(), edits) == generic.read_text().replace("identity", "pass_through")
    field = s.file("app/fields.aeth", "struct P{x:i32} struct Q{x:i32}\n"
                   "fn main()->i32{let p:P=P{x:1};let q:Q=Q{x:2};return p.x+q.x;}")
    by, notes = s.session("rename-field", opened(field), query(2, "rename", field, "x+q", newName="left"))
    assert not any(d["diagnostics"] for d in notes), notes
    edits = by[2]["result"]["changes"][field.as_uri()]
    assert apply(field.read_text(), edits) == (
        "struct P{left:i32} struct Q{x:i32}\n"
        "fn main()->i32{let p:P=P{left:1};let q:Q=Q{x:2};return p.left+q.x;}")


def formatting(s):
    options = dict(tabSize=2, insertSpaces=True, trimTrailingWhitespace=True, insertFinalNewline=True,
                   trimFinalNewlines=True)
    raw = ('fn  main( )->i32{\r\n'
           'let   msg:*u8="/* 😀   { } */\\n";  \r\n'
           '/* nested /* } */ { */\r\n'
           'let value:i32=1_000+(-2);\r\n'
           'if value>0 {\r\nreturn value;\r\n}\r\nreturn 0;\r\n}')
    expected = ('fn main() -> i32 {\r\n'
                '  let msg: *u8 = "/* 😀   { } */\\n";\r\n'
                '/* nested /* } */ { */\r\n'
                '  let value: i32 = 1_000 + (-2);\r\n'
                '  if value>0 {\r\n    return value;\r\n  }\r\n  return 0;\r\n}\r\n')
    cases = [("core.aeth", raw, expected),
             ("spaces.ath", 'def  value()->int:\n    # preserve   this\n    return   1+2   ',
              'def value() -> int:\n    # preserve   this\n    return 1 + 2\n'),
             ("empty.aeth", "", ""),
             ("tab.aeth", "fn main()->i32{\nreturn 1;\n}\n\n", "fn main() -> i32 {\n\treturn 1;\n}\n")]
    root = Path(__file__).resolve().parents[1]
    for name in ["stdlib/dense_layout.aeth", "stdlib/complex.aeth", "stdlib/tensor_accum.aeth",
                 "tests/regressions/tensor04/core.aeth", "examples/hello.ath"]:
        cases.append((name.replace("/", "-"), (root / name).read_bytes().decode(), None))
    for name, source, ideal in cases:
        path = s.file("format/" + name, source)
        opts = {**options, "insertSpaces": name != "tab.aeth"}
        by, _ = s.session("format-" + name, opened(path), query(2, "formatting", path, options=opts))
        assert by[1]["result"]["capabilities"]["documentFormattingProvider"]
        assert "result" in by[2], by
        edits = by[2]["result"]
        assert len(edits) <= 1
        value = apply(source, edits)
        assert ideal is None or value == ideal, (name, value, ideal)
        by, _ = s.session("idempotent-" + name, opened(path), changed(path, value),
                          query(2, "formatting", path, options=opts))
        assert by[2]["result"] == [], (name, by[2])
        if source:
            formatted = s.file("formatted/" + name, value)
            for p in (path, formatted):
                r = subprocess.run([s.compiler, "check", p, *s.flags], capture_output=True, timeout=30)
                assert r.returncode == 0, (name, r.stderr)
    invalid = s.file("format/invalid.aeth", 'fn main()->i32{return "unterminated; }')
    stale = query(4, "formatting", invalid, options=options)
    stale["params"]["textDocument"]["version"] = 7
    by, _ = s.session("format-invalid", opened(invalid), query(2, "formatting", invalid, options=options),
        query(3, "formatting", invalid, options=dict(tabSize=0)), stale)
    assert by[2]["error"]["code"] == by[3]["error"]["code"] == -32803
    assert by[4]["error"]["code"] == -32801


def linting(s):
    code = ('fn main()->i32{\r\n'
            '    let msg:*u8="😀 let mut x   "; let mut   x:i32=1;    \r\n'
            '    {let mut x:i32=2;x+=1;x;}\r\n'
            '    let mut a:i32=4; a=5;\r\n'
            '    let mut b:i32=8;let p:*i32=&mut b as *i32;\r\n'
            '    let mut /* keep */ blocked:i32=1;\r\n'
            '    // let mut note:i32=1;   \r\n'
            '    return x+a+*p+blocked;\t\r\n'
            '}\r\n')
    expected = code.replace("mut   x:", "x:").replace("=1;    \r", "=1;\r").replace(";\t\r", ";\r")
    p = s.file("lint/core.aeth", code)
    mut = position(code, code.index("mut   x"))
    selection = dict(start=mut, end=mut)
    def action(key, only, **args):
        return query(key, "codeAction", p, context=dict(only=[only], diagnostics=[]), **args)
    stale = action(6, "source")
    stale["params"]["textDocument"]["version"] = 2
    by, events = s.session("lint-core", opened(p, version=9),
        action(2, "quickfix"), action(3, "source.fixAll.aether"),
        action(4, "quickfix", range=selection), action(5, "refactor"), stale, versioned=True)
    assert by[1]["result"]["capabilities"]["codeActionProvider"]["codeActionKinds"] == [
        "quickfix", "source.fixAll.aether"]
    warnings = events[-1]["diagnostics"]
    assert [d["code"] for d in warnings] == ["unused_mut", "trailing_whitespace", "trailing_whitespace"], warnings
    assert all(d["severity"] == 2 for d in warnings) and warnings[0]["range"]["start"] == mut
    fixes = by[2]["result"]
    assert all(item["isPreferred"] and item["kind"] == "quickfix" for item in fixes)
    assert [item["diagnostics"][0] for item in fixes] == warnings
    assert by[4]["result"] == [fixes[0]] and by[5]["result"] == [] and by[6]["error"]["code"] == -32801
    batch = by[3]["result"]
    assert len(batch) == 1 and batch[0]["kind"] == "source.fixAll.aether"
    update, = batch[0]["edit"]["documentChanges"]
    assert update["textDocument"] == dict(uri=p.as_uri(), version=9)
    assert apply(code, update["edits"]) == expected
    assert apply(code, fixes[0]["edit"]["documentChanges"][0]["edits"]) == code.replace("mut   x:", "x:")
    fixed = s.file("lint/fixed.aeth", expected)
    subprocess.run([s.compiler, "check", fixed, *s.flags], capture_output=True, check=True, timeout=30)
    by, notes = s.session("lint-replay", opened(p, code), changed(p, expected), action(2, "source.fixAll"),
        action(3, "quickfix"))
    assert notes[-1]["diagnostics"] == [] and by[2]["result"] == by[3]["result"] == []
    bad = "fn main()->i32{let mut x:i32=1; return missing;}  "
    by, notes = s.session("lint-errors", opened(p, bad), action(2, "quickfix"), action(3, "source"))
    assert by[2]["result"] == by[3]["result"] == []
    diagnostic, = notes[-1]["diagnostics"]
    assert diagnostic["severity"] == 1 and diagnostic["range"]["start"] == position(bad, bad.index("missing"))
    script = s.file("lint/script.ath", "def f() -> int:\n    return 7   \n")
    by, notes = s.session("lint-script", opened(script), query(2, "codeAction", script))
    operation, = by[2]["result"]
    assert operation["diagnostics"][0]["code"] == "trailing_whitespace"
    assert apply(script.read_text(), operation["edit"]["changes"][script.as_uri()]) == "def f() -> int:\n    return 7\n"
    over = "fn f()->i32{\n" + "    1;  \n"*513 + "    return 0;\n}\n"
    by, notes = s.session("lint-limit", opened(p, over), action(2, "source.fixAll"), action(3, "quickfix"))
    assert len(notes[-1]["diagnostics"]) == len(by[3]["result"]) == 512
    assert by[2]["error"]["code"] == -32803


def owner_fields(s):
    text = ("struct Ticket{id:i32}\nstruct Pair{left:own Ticket,right:own Ticket}\n"
            "fn take(t:own Ticket){}\nfn move_one(a:own Ticket,b:own Ticket){\n"
            "let pair:own Pair=Pair{left:a,right:b};take(pair.left);}\nfn main(){}\n")
    p = s.file("app/owners.aeth", text)
    by, _ = s.session("owner-projections", opened(p),
        query(2,"definition",p,"pair.left",skip=5), query(3,"definition",p,"pair.left"),
        query(4,"rename",p,"pair.left",newName="duo"),
        query(5,"rename",p,"pair.left",skip=5,newName="first"),
        query(6,"rename",p,"pair.left",skip=5,newName="right"))
    for i, site in [(2,"left:own"),(3,"pair:own")]:
        assert by[i]["result"]["range"]["start"] == position(text,text.index(site))
    for i, token, replacement in [(4,"pair","duo"),(5,"left","first")]:
        edits = by[i]["result"]["changes"][p.as_uri()]
        assert [e["range"]["start"] for e in edits] == [
            position(text, j) for j in range(len(text)) if text.startswith(token,j)]
        assert all(e["newText"] == replacement for e in edits)
    assert by[6]["error"]["code"] == -32803


def main():
    if not __debug__:
        raise SystemExit("Run without Python -O to enable differential checks")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    args = parser.parse_args()
    suite = Suite(args.compiler, args.work_dir)
    navigation(suite)
    rename(suite)
    owner_fields(suite)
    formatting(suite)
    linting(suite)
    suite.results["passed"] = len(suite.results["checks"])
    suite.report.write_text(json.dumps(suite.results, indent=2) + "\n")
    print(f"{suite.results['passed']} editor sessions passed. {suite.report}")


if __name__ == "__main__":
    main()
