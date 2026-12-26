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

    def session(self, name, *messages, errors=0):
        init = request(1, "initialize", dict(rootUri=self.root.as_uri()))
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


def main():
    if not __debug__:
        raise SystemExit("Run without Python -O to enable differential checks")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    args = parser.parse_args()
    suite = Suite(args.compiler, args.work_dir)
    navigation(suite)
    suite.results["passed"] = len(suite.results["checks"])
    suite.report.write_text(json.dumps(suite.results, indent=2) + "\n")
    print(f"{suite.results['passed']} editor sessions passed. {suite.report}")


if __name__ == "__main__":
    main()
