#!/usr/bin/env python3
"""Check Core receiver completion and source navigation over real LSP frames."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile


def pos(text, needle, advance=0):
    offset = text.index(needle) + advance
    line = text[:offset].rsplit("\n", 1)[-1]
    return {"line": text.count("\n", 0, offset), "character": len(line.encode("utf-16-le")) // 2}


def span(text, needle, length):
    return {"start": pos(text, needle), "end": pos(text, needle, length)}


def frame(message):
    body = json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False).encode()
    return f"Content-Length: {len(body)}\r\n\r\n".encode() + body


class Requests:
    def __init__(self, path, text):
        path.write_bytes(text.encode())
        self.path, self.text, self.uri = path, text, path.as_uri()
        self.messages = [
            dict(id=1, method="initialize", params=dict(capabilities={})),
            dict(method="initialized", params={}),
            dict(method="textDocument/didOpen", params=dict(
                textDocument=dict(uri=self.uri, languageId="aether", version=1, text=text))),
        ]

    def ask(self, ident, method, needle, advance=0, **args):
        self.messages.append(dict(id=ident, method="textDocument/" + method, params=dict(
            textDocument=dict(uri=self.uri), position=pos(self.text, needle, advance), **args)))

    def change(self, version, text=None, changes=None):
        if text is not None:
            self.text = text
            changes = [dict(text=text)]
        self.messages.append(dict(method="textDocument/didChange", params=dict(
            textDocument=dict(uri=self.uri, version=version), contentChanges=changes)))

    def run(self, compiler, stderr=b""):
        original = self.path.read_bytes()
        messages = self.messages + [dict(id=999, method="shutdown"), dict(method="exit")]
        request = b"".join(map(frame, messages))
        result = subprocess.run([compiler, "lsp"], input=request, capture_output=True,
                                cwd=self.path.parent, timeout=40)
        assert result.returncode == 0 and result.stderr == stderr, (self.path, result.returncode, result.stderr)
        data, replies, diagnostics = result.stdout, {}, []
        while data:
            header, sep, body = data.partition(b"\r\n\r\n")
            assert sep and header.startswith(b"Content-Length: ")
            n = int(header.split(b":", 1)[1])
            assert len(body) >= n
            msg = json.loads(body[:n])
            data = body[n:]
            if "id" in msg:
                replies[msg["id"]] = msg
            elif msg.get("method") == "textDocument/publishDiagnostics" and msg["params"]["uri"] == self.uri:
                diagnostics.append([e for e in msg["params"]["diagnostics"] if e.get("severity") == 1])
        assert set(replies) == {m["id"] for m in messages if "id" in m}
        assert replies[1]["result"]["capabilities"]["positionEncoding"] == "utf-16"
        assert self.path.read_bytes() == original
        self.path.with_suffix(".messages.json").write_text(json.dumps(
            dict(replies=replies, diagnostics=diagnostics), ensure_ascii=False, indent=2) + "\n")
        return replies, diagnostics


def labels(replies, ident, expected):
    result = replies[ident]["result"]
    items = result["items"] if isinstance(result, dict) else result
    actual = {entry["label"]: entry["kind"] for entry in items}
    assert actual == expected and len(items) == len(actual), (ident, expected, items)


def points_to(replies, ident, file, text, needle, length):
    expected = dict(uri=file.as_uri(), range=span(text, needle, length))
    assert replies[ident]["result"] == expected, (ident, expected, replies[ident])


RECORD = (
    "#[repr(C)] pub struct 包 {长度:i32,capacity:i32}\r\n"
    "impl 包 {fn total(self:&Self)->i32{return self.长度;} fn make()->i32{return 5;}}\r\n"
    "fn take(p:&包)->i32{return p.长度;}\r\n"
    "fn main()->i32{let 值:包=包{长度:3,capacity:5};let 长度:i32=7;/* 长度 😀 */return 值.长度+长度;}\r\n"
)


def local(compiler, directory, native):
    text = RECORD
    req = Requests(directory / "用户.aeth", text)
    req.ask(2, "completion", "长度+长度")
    req.ask(3, "completion", "长度+长度", 1)
    req.ask(4, "definition", "长度+长度")
    req.ask(5, "definition", "包=包")
    req.ask(6, "definition", "包)->")
    req.ask(7, "references", "包=包", context=dict(includeDeclaration=True))
    req.ask(8, "definition", "+长度;}", 1)
    if native:
        req.ask(9, "rename", "长度+长度", newName="宽度")
        req.ask(10, "rename", "包=包", newName="容器")
        req.ask(11, "rename", "长度+长度", newName="capacity")
    # The first change would invalidate all uses. The second would split 😀.
    # Reject both without advancing the document version.
    split = pos(text, "😀")
    split["character"] += 1
    req.change(2, changes=[
        dict(range=span(text, "包 {", 1), text="坏"),
        dict(range=dict(start=split, end=split), text="bad"),
    ])
    req.ask(12, "definition", "包=包")
    req.change(2, text.replace("值.长度+长度", "值."))
    req.ask(13, "completion", "值.;", 2)
    req.ask(14, "definition", "值.;", 2)
    if native:
        req.ask(15, "rename", "包=包", newName="无效")
    req.change(3, text.replace("值.长度+长度", "值.长"))
    req.ask(16, "completion", "值.长;", 3)
    req.change(4, text)
    req.ask(17, "definition", "长度+长度")
    warning = b"aether-core lsp: invalid document update or document budget exceeded\n" if native else b""
    replies, diagnostics = req.run(compiler, warning)
    points_to(replies, 8, req.path, text, "长度:i32=7", 2)
    assert diagnostics[0] == diagnostics[-1] == [] and any(diagnostics), diagnostics
    expected = {"长度": 5, "capacity": 5, "total": 2}
    assert replies[14].get("result") is None, replies[14]
    for i in (2, 13):
        labels(replies, i, expected)
    for i in (3, 16):
        labels(replies, i, {"长度": 5})
    for i in (4, 17):
        points_to(replies, i, req.path, text, "长度:i32,", 2)
    for i in (5, 6, 12):
        points_to(replies, i, req.path, text, "包 {", 1)
    refs = replies[7]["result"]
    for use in ("包 {", "包=包", "包)->", "包{长度"):
        assert dict(uri=req.uri, range=span(text, use, 1)) in refs, refs
    if native:
        edits = replies[9]["result"]["changes"][req.uri]
        assert len(edits) == 5 and all(e["newText"] == "宽度" for e in edits)
        for use in ("长度:i32,", "长度:3", "长度+长度", "长度;} fn", "长度;}\r\nfn main"):
            assert span(text, use, 2) in [e["range"] for e in edits], edits
        for i in (10, 11, 15):
            assert replies[i]["error"]["code"] == -32803, replies[i]
    return len(replies) - 2


def imports(compiler, directory):
    src = ("#[repr(C)] pub struct Packet {size:i32}\n"
           "impl Packet {pub fn total(self:&Self)->i32{return self.size;}\n"
           "fn secret(self:&Self)->i32{return self.size;}\n"
           "pub fn make()->i32{return 9;}}\nfn private_fn()->i32{return 0;}\n")
    lib = directory / "library.aeth"
    lib.write_text(src)
    for ident, binding, name in (("qualified", "use library;", "library::Packet"),
                                 ("alias", "use library::Packet as Row;", "Row")):
        text = (binding + "\nstruct Packet {x:i32}\n"
                "fn inspect(a:&" + name + ")->i32{return a.size;}\nfn main()->i32{return 0;}\n")
        req = Requests(directory / (ident + ".aeth"), text)
        leaf = name.split("::")[-1]
        req.ask(2, "definition", leaf + ")->")
        req.ask(3, "completion", "size;")
        req.ask(4, "definition", "size;")
        if ident == "qualified":
            req.ask(6, "completion", "Packet)->")
            req.ask(7, "completion", "Packet)->", 2)
        req.change(2, text.replace("a.size", "a."))
        req.ask(5, "completion", "a.;", 2)
        if ident == "qualified":
            req.change(3, text.replace("library::Packet", "library::"))
            req.ask(8, "completion", "library::)", 9)
        replies, diagnostics = req.run(compiler)
        if ident == "qualified":
            for i in (6, 7, 8):
                labels(replies, i, {"Packet": 22})
        assert diagnostics[0] == [] and diagnostics[-1], diagnostics
        points_to(replies, 2, lib, src, "Packet {", 6)
        points_to(replies, 4, lib, src, "size:i32", 4)
        for i in (3, 5):
            labels(replies, i, {"size": 5, "total": 2})
    return 11


def nested(compiler, directory):
    text = ("@repr(C) struct Packet {size:i32}\nstruct Outer {inner:Packet}\n"
            "fn inspect(a:&Outer)->i32{return a.inner.size;}\n"
            "fn pass(x:Packet)->Packet{return x;}\nfn main()->i32{return 0;}\n")
    req = Requests(directory / "chain.aeth", text)
    req.ask(2, "completion", "size;")
    for ident, name in enumerate(("Packet}", "Packet)->", "Packet{return"), 3):
        req.ask(ident, "definition", name)
    req.change(2, text.replace("a.inner.size", "a.inner."))
    req.ask(6, "completion", "inner.;", 6)
    req.change(3, text.split("a.inner.size", 1)[0] + "a.inner.")
    req.ask(7, "completion", "inner.", 6)
    replies, diagnostics = req.run(compiler)
    assert diagnostics[0] == [] and diagnostics[-1], diagnostics
    for i in (2, 6, 7):
        labels(replies, i, {"size": 5})
    for i in (3, 4, 5):
        points_to(replies, i, req.path, text, "Packet {", 6)
    return 6


def negatives(compiler, directory):
    # No names from a previous overlay, a shadowed receiver or a nearby comment.
    text = ("struct Packet {size:i32}\n"
            "fn read(p:&Packet)->i32{/*p.*/let s:*u8=\"p.\";return p.size;}\n"
            "fn main()->i32{return 0;}\n")
    req = Requests(directory / "negative.aeth", text)
    req.ask(2, "completion", "p.*/", 2)
    req.ask(3, "completion", 'p."', 2)
    req.ask(4, "definition", "i32}")
    req.ask(5, "completion", "p.size", 2)
    for i, (snippet, needle, advance) in enumerate((
        ("return missing.;", "missing.;", 8),
        ("let p2:i32=3; return p2.;", "p2.;", 3),
        ("{let p:i32=3;p.;}return 0;", "p.;", 2),
        ("return p.zz;", "p.zz", 4),
    ), 6):
        req.change(i, text.replace("return p.size;", snippet))
        req.ask(i, "completion", needle, advance)
    replies, diagnostics = req.run(compiler)
    assert diagnostics[0] == [] and diagnostics[-1], diagnostics
    assert replies[4]["result"] is None, replies[4]
    labels(replies, 5, {"size": 5})
    for i in (2, 3, 6, 7, 8, 9):
        labels(replies, i, {})
    return 8


def type_origins(compiler, directory):
    # The marker is after a non-BMP scalar. Its byte, scalar and UTF-16
    # columns are distinct. The call belongs to another file.
    decl = "pub fn needs<T:/* 🦀 */Tagged>(x:&T)->i32{42}"
    (directory / "specs.aeth").write_text("pub interface Tagged{}\n" + decl + "\n")
    bound = ("use specs::needs;\nstruct Counter{n:i32}\n"
             "fn main()->i32{let n:Counter=Counter{n:9};return needs(&n);}\n")
    fixed = bound.replace("use specs::needs;", "use specs::{needs,Tagged};impl Tagged for Counter{}")
    nested = ("trait Read{fn value(self:&Self)->i32;}\ninterface Tagged{}\n"
              "struct Counter{n:i32}\nimpl Read for Counter{fn value(self:&Self)->i32{self.n}}\n\n"
              "fn needs<T:Read+Tagged>(x:&T)->i32{x.value()}\n"
              "fn relay<T:Read>(x:&T)->i32{\n let run:_=||->i32{needs(x)};return run();}\n"
              "fn main()->i32{let n:Counter=Counter{n:9};return relay(&n);}\n")
    inline = ("mod left { pub struct Cell { x:i32 } pub fn get()->Cell { Cell{x:1} } }\n"
              "mod right { pub struct Cell { x:i32 } pub fn set(c:Cell)->i32 { c.x } }\n"
              "use left::get;use right::set;\nfn main()->i32 {set(get())}\n")
    single = "fn f(n:i32){let t:(i32,)=n;}\nfn main(){}\n"
    boxed = "struct Boxed<T>{x:T}\nfn f(p:Boxed<(i32,)>){let n:Boxed<i32>=p;}\nfn main(){}\n"
    callback = "fn main()->i32{let n:i32=41;let f:fn(i32)->i32=|x:i32|x+n;f(1)-42}\n"
    attribute = "/* 😀 */ #[no_mangle] pub struct Packet{x:u8}\nfn main(){}\n"
    duplicate = "@repr(C) /* 布局 */ #[repr(packed)] pub struct Packet{x:u8}\nfn main(){}\n"
    returning = 'fn main()->i32{let s:*u8="😀é中"; return true;}\n'
    unfinished = 'struct Point{x:i32}\nfn main()->i32{let p:Point=Point{x:3};/* 😀 */return p.;}\n'
    for file, src, repaired, token, code, details in (
        ("caller.aeth", bound, fixed, "needs(&n)", "E2104",
         ("Tagged", f"required at specs.aeth:2:{decl.index('Tagged')+1}")),
        ("relay.aeth", nested, nested+"impl Tagged for Counter{}\n", "needs(x)", "E2104",
         ("Tagged", "required at relay.aeth:6:17")),
        ("inline.aeth", inline, inline.replace("set(get())", "get().x"), "get())", "E2100",
         ("expected right::Cell, got left::Cell",)),
        ("tuple.aeth", single, single.replace("=n;", "=(n,);"), "n;}", "E2100",
         ("expected (i32,), got i32",)),
        ("boxed.aeth", boxed, boxed.replace("Boxed<i32>", "Boxed<(i32,)>"), "p;}", "E2100",
         ("expected Boxed<i32>, got Boxed<(i32,)>",)),
        ("callback.aeth", callback, callback.replace("fn(i32)->i32", "_"), "fn(i32)", "E2403",
         ("function pointer", "let f: _", "local closure")),
        ("attribute.aeth", attribute, attribute.replace("no_mangle", "repr(C)"), "no_mangle", "E1000",
         ("no_mangle requires a function or static definition",)),
        ("duplicate.aeth", duplicate, duplicate.replace("@repr(C)", ""), "repr(packed)", "E1000",
         ("duplicate record representation",)),
        ("returning.aeth", returning, returning.replace("true", "0"), "true", "E2100",
         ("expected i32, got bool",)),
        ("unfinished.aeth", unfinished, unfinished.replace("p.;", "p.x;"), ";}", "E1000",
         ("identifier",)),
    ):
        req = Requests(directory / file, src)
        p = subprocess.run([compiler,"check","--error-format","json",req.path],
                           cwd=directory, capture_output=True, timeout=30)
        assert p.returncode == 1, p
        cli = json.loads(p.stderr)
        assert cli["code"] == code and all(s in cli["message"] for s in details), cli
        loc = cli["location"]
        assert loc["start"] == len(src[:src.index(token)].encode()), cli
        req.change(2, repaired)
        _, messages = req.run(compiler)
        assert len(messages[0]) == 1 and not messages[-1], messages
        d = messages[0][0]
        assert d["code"] == code and d["message"] == cli["message"], d
        assert d["range"] == dict(start=pos(src, token),
                                  end=dict(line=loc["end_line"]-1,character=loc["end_utf16_column"])), d
    return 10


def diagnostic(compiler, directory):
    for name, text, token, code, repair in (
        ("unicode.aeth", 'fn main()->i32{let s:*u8="😀é";return 缺失;}\n', "缺失", "E2001", ("缺失", "1")),
        ("script.ath", 'def calc() -> int:\n    名 = 3\n    return 名 + 缺失\n', "缺失", "E2001", ("缺失", "1")),
        ("naked.aeth", "#[naked]\npub fn /* 😀 */ 入口()->i32{return 1;}\nfn main(){}\n",
         "入口", "E2402", ("#[naked]", "")),
    ):
        req = Requests(directory / name, text)
        result = subprocess.run([compiler, "check", "--error-format", "json", req.path],
                                cwd=directory, capture_output=True, timeout=30)
        assert result.returncode == 1
        cli = json.loads(result.stderr)
        loc = cli["location"]
        expected = dict(start=dict(line=loc["line"]-1, character=loc["utf16_column"]),
                        end=dict(line=loc["end_line"]-1, character=loc["end_utf16_column"]))
        assert cli["code"] == code and expected == span(text, token, len(token)), cli
        assert text.encode()[loc["start"]:loc["end"]] == token.encode(), cli
        req.change(2, text.replace(*repair))
        _, diagnostics = req.run(compiler)
        assert len(diagnostics[0]) == 1 and diagnostics[-1] == []
        first = diagnostics[0][0]
        assert first["code"] == cli["code"] and first["range"] == expected, first
    return 3


def main():
    if not __debug__:
        raise SystemExit("Run without Python -O to enable parity checks")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, help="self-hosted aethc-native")
    parser.add_argument("--seed", type=Path, help="Rust aethc")
    parser.add_argument("--work-dir", type=Path, required=True)
    args = parser.parse_args()
    if not args.compiler and not args.seed:
        parser.error("provide --compiler, --seed or both")
    root = args.work_dir.resolve()
    root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="editor-", dir=root))
    report = {}
    for label, path in [("native", args.compiler), ("seed", args.seed)]:
        if not path:
            continue
        compiler = path.resolve()
        out = work / label
        out.mkdir()
        report[label] = dict(sha256=sha256(compiler.read_bytes()).hexdigest(),
                             local=local(compiler, out, label == "native"),
                             imports=imports(compiler, out), nested=nested(compiler, out),
                             negatives=negatives(compiler, out), diagnostics=diagnostic(compiler, out),
                             type_origins=type_origins(compiler,out))
    result = dict(work_dir=str(work), checks=report)
    (root / "editor-parity.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
