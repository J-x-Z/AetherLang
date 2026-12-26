"""Exercise read-only CLI edits, package resolution and incomplete scans."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from measure import ROOT, checksum


def run(a):
    out = a.work_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    base = Path(tempfile.mkdtemp(prefix="grammar Ω = ", dir=out))
    tool, jxz = a.compiler.resolve(), a.jxz.resolve()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("JXZ_", "AETHER_"))}
    env.update(AETHC=str(tool), AETHER_PATH=str(ROOT / "stdlib"))
    results = []

    def call(*cmd, status=0, cwd=base, error=False, diagnostic=False):
        p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, timeout=30)
        assert p.returncode == status, (cmd, p.returncode, p.stderr[:600], p.stdout[:200])
        if error or diagnostic:
            assert not p.stdout and json.loads(p.stderr)["severity"] == "error", p
            if Path(cmd[-1]).name == "over.aeth":
                assert "incomplete lint scan" in json.loads(p.stderr)["message"]
        results.append(dict(args=[Path(x).name for x in cmd], status=status,
                            bytes=len(p.stdout), sha256=sha256(p.stdout).hexdigest()))
        return json.loads(p.stderr) if diagnostic else p.stdout

    def write(name, data):
        path = base / name
        path.write_bytes(data)
        return path

    # Report the actual name and span, including after Script lowering and
    # generic instantiation. A shortened label cannot split a UTF-8 scalar.
    for name, program, unknown in [
        ("value.aeth", "fn main()->i32{/* 😀 */return 缺失;}", "缺失"),
        ("call.aeth", "fn main()->i32{return 未知();}", "未知"),
        ("typevar.aeth", "fn f<T>(x:T)->T{absent}fn main()->i32{f(2)}", "absent"),
        ("name.ath", "def calc() -> int:\n    名 = 3\n    return 名 + 缺失\n", "缺失"),
        ("large.aeth", "fn main()->i32{" + "词"*99 + "}", "词"*99),
    ]:
        data = program.encode()
        path = write(name, data)
        d = call(tool, "check", "--error-format", "json", path, status=1, diagnostic=True)
        label = unknown if len(unknown.encode()) <= 128 else "词"*42 + "..."
        assert d["code"] == "E2001" and d["message"].endswith("'" + label + "'"), d
        loc = d["location"]
        assert data[loc["start"]:loc["end"]] == unknown.encode(), d
        assert path.read_bytes() == data

    core = ('fn  main( )->i32{\r\n'
            'let tag:*u8="😀 let mut x";let mut   x:i32=2;   \r\n'
            '/* nested /* { */ } */\r\n'
            '{let mut x:i32=1;x+=2;x;}\r\n'
            'let mut a:i32=4;let p:*i32=&mut a as *i32;\r\n'
            'let mut /* keep */ blocked:i32=1;\r\n'
            'return x+*p+blocked;\t\r\n}').encode()
    script = b"def  value()->int:\n    # keep  this\n    return   1+2   "
    for name, data in [("sample.aeth", core), ("module.ath", script)]:
        path = write(name, data)
        assert not call(tool, "fmt", "--check", path, status=2)
        formatted = call(tool, "fmt", path)
        other = write("pretty-" + name, formatted)
        assert not call(tool, "fmt", "--check", other)
        assert call(tool, "fmt", other) == formatted
        report = json.loads(call(tool, "lint", path, status=2))
        assert (report["schema"], report["encoding"]) == ("aether.lint.v1", "utf-16")
        assert Path(report["path"]).samefile(path)
        warnings = report["diagnostics"]
        fixed = call(tool, "lint", "--fix", path)
        if data == core:
            assert formatted.startswith(b"fn main() -> i32 {\r\n    let tag: *u8")
            assert b"/* nested /* { */ } */" in formatted and formatted.count(b"\n") == formatted.count(b"\r\n")
            assert [w["code"] for w in warnings] == ["unused_mut"] + ["trailing_whitespace"] * 2
            col = len(core.decode().splitlines()[1].split("mut   x")[0].encode("utf-16-le")) // 2
            assert warnings[0]["range"] == dict(start=dict(line=1, character=col),
                                                end=dict(line=1, character=col + 6))
            assert fixed == core.replace(b"mut   x", b"x").replace(b";   \r", b";\r").replace(b";\t\r", b";\r")
        else:
            assert formatted == b"def value() -> int:\n    # keep  this\n    return 1 + 2\n"
            assert [w["code"] for w in warnings] == ["trailing_whitespace"]
            assert fixed == script.rstrip()
        other = write("fixed-" + name, fixed)
        assert json.loads(call(tool, "lint", other))["diagnostics"] == []
        assert call(tool, "lint", "--fix", other) == fixed
        assert path.read_bytes() == data

    # The LSP message budget does not truncate CLI edits.
    many = b"fn f()->i32{\n" + b"1; \n" * 513 + b"return 0;}\n"
    path = write("many.aeth", many)
    assert len(json.loads(call(tool, "lint", path, status=2))["diagnostics"]) == 513
    assert call(tool, "lint", "--fix", path) == many.replace(b" \n", b"\n")
    spaces = write("spaces.aeth", b" \n" * 262145 + b"fn main()->i32{return 0;}\n")
    assert call(tool, "lint", "--fix", spaces) == spaces.read_bytes()
    over = write("over.aeth", b"fn f()->i32{\n" + b"; \n" * 262145 + b"return 0;}\n")
    call(tool, "lint", "--fix", "--error-format", "json", over, status=1, error=True)
    protected = write("previous", b"keep me")
    broken = write("broken.aeth", b'fn f()->i32{return "bad";}\n')
    for options in [("fmt", broken), ("lint", "--fix", broken), ("fmt", "--fix", path),
                    ("fmt", "--check", "--check", path), ("lint", "--fix", "--fix", path),
                    ("fmt", "--target", "web", path), ("lint", "-O2", path),
                    ("fmt", "-o", protected, path), ("lint", "--fix", "-o", protected, path)]:
        call(tool, options[0], "--error-format", "json", *options[1:], status=1, error=True)
    assert protected.read_bytes() == b"keep me" and path.read_bytes() == many

    project = base / "verified"
    shutil.copytree(ROOT / "examples/verified", project, ignore=shutil.ignore_patterns("target", ".jxz*"))
    root = project / "app"
    main = root / "src/main.aeth"
    original = main.read_bytes().replace(b"return Result::Err(3);", b"return Result::Err(3);   ")
    assert b";   \n" in original
    main.write_bytes(original)
    workspace = (jxz, "workspace", "app")
    assert not call(*workspace, "fmt", "--check", "--frozen", cwd=project, status=2)
    fmt = call(*workspace, "fmt", "--frozen", cwd=project)
    assert fmt == call(jxz, "fmt", "--frozen", "src/main.aeth", cwd=root)
    assert fmt == call(jxz, "fmt", "--frozen", "--target", "x86_64-w64-windows-gnu", cwd=root)
    assert json.loads(call(jxz, "lint", "--frozen", cwd=root, status=2))["diagnostics"][0]["code"] == "trailing_whitespace"
    assert call(*workspace, "lint", "--fix", "--frozen", cwd=project) == original.replace(b";   \n", b";\n")
    assert not call(jxz, "fmt", "--fix", cwd=root, status=2)
    assert not call(jxz, "workspace", "--all", "lint", cwd=project, status=2)
    edge = root / "-dash.aeth"
    edge.write_bytes(core)
    assert call(jxz, "fmt", "--", edge.name, cwd=root) == (base / "pretty-sample.aeth").read_bytes()
    assert main.read_bytes() == original and not (root / "target").exists()
    report = dict(compiler=checksum(tool), jxz=checksum(jxz), cases=results)
    (out / "source-tools.json").write_text(json.dumps(report, indent=2) + "\n")
    print(len(results), "source tool calls passed")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for flag in ("compiler", "jxz", "work-dir"):
        p.add_argument("--" + flag, required=True, type=Path)
    run(p.parse_args())
