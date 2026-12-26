"""Check the POSIX JSON examples and a C11 host linked to the real graphics modules."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from measure import ROOT, build, checksum, sample

SRC = ROOT / "examples/language04"
GFX = ROOT / "runtime/graphics"
LIMIT = (1 << 63) - 1


def config(*pairs, limit=8):
    rows = [dict(key=key, count=count) for key, count in pairs]
    return json.dumps(dict(max_chars=limit, items=rows)).encode()


def check_config(exe, work):
    # Exercise the redirected file as well as pipe input. Object order is observable.
    with (SRC / "config.json").open("rb") as source:
        r = subprocess.run([exe], stdin=source, capture_output=True, timeout=5)
    assert r.returncode == 0 and not r.stderr, r
    assert r.stdout == '{"图形":8,"Café":7,"🧪":1}\n'.encode(), r
    keys = ("𠮷", "é", "e\u0301", "a\0b", "a", '"\\\n')
    positive = [
        (config(), []),
        (config(*[(k, 1) for k in keys], ("𠮷", 2)), [(k, 3 if i == 0 else 1) for i, k in enumerate(keys)]),
        (config(("🧪", LIMIT), ("🧪", 0), limit=1), [("🧪", LIMIT)]),
        (config(*[(str(i % 32), i) for i in range(64)]), [(str(i), 32 + 2*i) for i in range(32)]),
    ]
    for raw, expected in positive:
        r = subprocess.run([exe], input=raw, capture_output=True, timeout=5)
        assert r.returncode == 0 and not r.stderr and r.stdout.count(b"\n") == 1, r
        assert json.loads(r.stdout, object_pairs_hook=list) == expected, r
    utf = b'{"items":[{"key":"\xc0\xaf","count":1}],"max_chars":1}'
    negative = [
        (b"{", 20, b"JSON error"),
        (utf, 4, f"invalid UTF-8 at byte {utf.index(0xc0)}".encode()),
        (b'{"max_chars":1,"items":[],"items":[]}', 22, b"duplicate field"),
        (config(limit=0), 23, b"positive max_chars"),
        (config(("a", 3), ("", 1)), 21, b"items[1] key"),
        (config(("e\u0301", 3), limit=1), 21, b"items[0] key"),
        (config(("x", 2.5)), 23, b"items[0] expected"),
        (config(("x", -1)), 24, b"items[0] negative"),
        (config(("x", LIMIT+1)), 24, b"items[0] negative"),
        (config(("x", LIMIT), ("x", 1)), 24, b"items[1] negative"),
    ]
    for raw, code, message in negative:
        r = subprocess.run([exe], input=raw, capture_output=True, timeout=5)
        assert r.returncode == code and not r.stdout and message in r.stderr, r
    # Pass descriptors opened in the wrong direction. No device access is needed.
    with (work / "empty").open("wb") as sink:
        r = subprocess.run([exe], stdin=sink, capture_output=True, timeout=5)
        assert r.returncode == 27 and not r.stdout and b"read error" in r.stderr, r
    with (work / "empty").open("rb") as source:
        r = subprocess.run([exe], input=config(), stdout=source, stderr=subprocess.PIPE, timeout=5)
        assert r.returncode == 27 and b"output failed" in r.stderr, r
    return dict(accepted=1 + len(positive), rejected=len(negative), io_errors=2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", required=True, type=Path)
    parser.add_argument("--seed", type=Path)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--backends", nargs="+", choices=("llvm", "c"), default=("llvm", "c"))
    parser.add_argument("--opts", nargs="+", choices=("0", "2"), default=("0", "2"))
    parser.add_argument("--cc", default=shutil.which("clang") or "cc")
    args = parser.parse_args()
    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    compilers = {"native": args.compiler.resolve()}
    if args.seed:
        compilers["seed"] = args.seed.resolve()
    files = [SRC / name for name in ("config.aeth", "config.ath", "config_ops.aeth", "config.json",
                                     "pixels.aeth", "pixels.c")]
    report = dict(sources={p.name: checksum(p) for p in files}, runs=[],
                  tools={name: checksum(cc) for name, cc in compilers.items()})
    with TemporaryDirectory(dir=work) as tmp, patch.dict(os.environ, {"TMPDIR": tmp}):
        out = Path(tmp)
        cc = [args.cc]
        if sys.platform == "darwin":
            root = os.environ.get("SDKROOT") or sample(["xcrun", "--sdk", "macosx", "--show-sdk-path"])[0].decode().strip()
            cc.extend(["-isysroot", root])
        host = out / "host.o"
        sample([*cc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                "-I", GFX, "-c", SRC / "pixels.c", "-o", host])
        for role, compiler in compilers.items():
            for backend in args.backends:
                for opt in args.opts:
                    label = f"{role}-{backend}-O{opt}"
                    result = dict(id=label)
                    for suffix in ("aeth", "ath"):
                        exe = out / f"{label}-{suffix}"
                        build(compiler, SRC / f"config.{suffix}", exe, backend, opt)
                        result[suffix] = check_config(exe, out)
                    obj = out / f"{label}.o"
                    exe = out / f"{label}-pixels"
                    build(compiler, SRC / "pixels.aeth", obj, backend, opt, ("--emit-obj",))
                    sample([*cc, host, obj, "-lm", "-o", exe])
                    text = sample([exe], cwd=out)[0].decode().strip()
                    assert text == "BGRA 16 bytes, 2 spans, 24 byte target, two leases reclaimed", text
                    report["runs"].append(dict(**result, pixels=text))
                    print(label, "config Core + Script, pixels ABI ok", flush=True)
    assert report["sources"] == {p.name: checksum(p) for p in files}
    (work / "ordinary_language.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
