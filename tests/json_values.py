#!/usr/bin/env python3
"""Strict JSON input, exact integers, Unicode, round trips and allocation faults."""

import argparse
import json
import os
from pathlib import Path
import random
import re
import subprocess

from device_support import ROOT
from ir_toolchain import emitted_source_compiler

CASE = ROOT / "tests/regressions/text_map"


def samples():
    # Compare encoding and decoding to Python without using its permissive
    # options for NaN, duplicates, unpaired surrogates or raw control bytes.
    rng = random.Random(8259)
    table = [None, True, False, "", 0, -0.0, 1.125e38, 2**64 + 123, -(2**63)]
    text = "".join(map(chr, range(128))) + "\u07ff\u0800\uffff\u1000\U00010000\U0010ffff🦀"
    table += [text, {"a": [text, "\0", "\\u1234", {}], "a\0": [[[], {}]]}]
    table += [[i, rng.random(), {str(i): rng.choice(table)}] for i in range(150)]
    for ascii_only in [False, True]:
        document = json.dumps(table, ensure_ascii=ascii_only, indent=1).encode()
        yield document, 0, table
    for item in ([], {}, "\U0001f682\n", None, 17, False):
        yield json.dumps(item).encode(), 0, item
    for token in [b"-0", b"1.2500E+12", b"9999999999999999999999", b"1e-400", b"1e+400"]:
        yield b"\r\n " + token + b"\t", 0, token
    yield b"[" * 64 + b"0" + b"]" * 64, 0, b"[" * 64 + b"0" + b"]" * 64
    for raw in (
        b"",
        b" \t\r\n",
        b"00",
        b"-01",
        b"+1",
        b"1.",
        b".1",
        b"-",
        b"1e",
        b"1e-",
        b"1+2",
        b"nan",
        b"NaN",
        b"Infinity",
        b"-Infinity",
        b"true false",
        b"{}[]",
        b"n",
        b"nul",
        b"fals",
        b'["abc\\',
        b'"x',
        b'"\\q"',
        b'"\\u12g4"',
        b'"\\udfff"',
        b'"\\ud800"',
        b'"\\uD800\\u1234"',
        b'"\x00"',
        b'"\n"',
        b"[1,]",
        b"[,1]",
        b"[1 2]",
        b'{"x" 1}',
        b'{1:"x"}',
        b'{"k":false,}',
        b"{} \x00",
        b"\xef\xbb\xbf{}",
        b'["\\u123"]',
        b'{"key":',
        b"/*foo*/{}",
        b'["a",,2]',
    ):
        yield raw, 20, None
    for raw in (b'{"x":1,"\\u0078":3}', b'{"a\\u0000":1,"a\\u0000":5}', b'{"":[{"":1,"":2}]}'):
        yield raw, 22, None
    # Preserve byte offsets before and after the first decoded escape.
    for prefix in ('"中😀'.encode(), b'"abc', b'"xx\\u0041yy', b'{"a":"str\\n'):
        for suffix,offset in [(b'',len(prefix)),(b'\x01"',len(prefix)),(b'\\',len(prefix)+1)]:
            yield prefix + suffix, 20, f"offset={offset}\n".encode()
    # Verify the short-key list, promotion to a map, and duplicate rejection
    # across that boundary, before even looking at the later value.
    for n in (1, 15, 16, 17, 32, 4096):
        obj = {f"a{i}": {"a0": i} for i in range(n)}
        data = json.dumps(obj, separators=(",", ":")).encode()
        yield data, 0, obj
        prefix = data[:-1] + b", "
        bad = prefix + b'"\\u00610":}'  # the same decoded key as the first one
        yield bad, 21 if n==4096 else 22, f"offset={len(prefix)}\n".encode()
    # When the first 16 keys move into the map, the last sibling must
    # match the same code points even if the wire encodings differ.
    before = json.dumps({str(i): i for i in range(15)}).encode()[:-1]
    prefix = before + b',"\\ud83d\\ude00\\u0000x":0,'
    yield prefix + '"😀\\u0000x":}'.encode(), 22, f"offset={len(prefix)}\n".encode()
    for n in (64, 65, 2048):
        key = "q"*n
        obj = {"": 0, "a\0b": False, key: None, "next": []}
        data = json.dumps(obj, separators=(",", ":")).encode()
        yield data, 0, obj
        prefix = data[:-1] + b","
        for later in ('""', '"a\\u0000b"', json.dumps(key), '"next"'):
            yield prefix + later.encode() + b":1}", 22, f"offset={len(prefix)}\n".encode()
    for malformed in (b"\xc0\x80", b"\xed\xa0\x80", b"\xf5\x80\x80\x80", b"\x80", b"\xf0\x9f\x8d"):
        yield b'["a' + malformed + b'"]', 4, b"offset=3\n"
    yield b"[" * 65 + b"]" * 65, 21, None
    yield b"[" + b"0," * 131071 + b"0]", 21, None
    yield json.dumps(dict.fromkeys(map(str, range(4097)))).encode(), 21, None
    yield b" " * (8388608 + 1), 21, None


def shot_reports():
    def report(mask, counts, shots=4):
        return json.dumps(dict(shots=shots, mask=mask, counts=counts)).encode()

    yield report(5, [1, 0, 1, 2]), 0, b"0.5\n"
    yield report(1, [2, 1], 3), 0, b"0.33333333333333331\n"
    yield report(1 << 31, [0, 4]), 0, b"-1\n"
    yield report(65535, [0] * 65535 + [4]), 0, b"1\n"
    yield report(1, [2, 2]) + b"\x00", 1, b""
    yield b'{"shots":1,"shots":4,"mask":1,"counts":[1,3]}', 1, b""
    yield b" " * 8388609, 1, b""
    for mask, counts in [
        (0, [4]),
        (1 << 32, [1, 3]),
        (131071, [4]),
        (1, [1, -1]),
        (3, [2, 2]),
        (1, [1, 1, 2]),
        (3, [1, 1, 1, 0]),
        (1, [2.1, 1.9]),
        (1, "4"),
    ]:
        yield report(mask, counts), 2, b""


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler", type=Path, required=True)
    p.add_argument("--sysroot", type=Path, default=ROOT)
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--backends", nargs="+", choices=["c", "llvm"], default=["c", "llvm"])
    args = p.parse_args()
    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    cc = os.environ.get("CC", "clang")
    env = dict(os.environ, TMPDIR=str(work), UBSAN_OPTIONS="halt_on_error=1")
    compiler = [args.compiler.resolve(), "--sysroot", args.sysroot.resolve()]
    log = []

    def run(cmd, rc=0, data=None):
        r = subprocess.run(
            list(map(str, cmd)), input=data, env=env, capture_output=True, timeout=90, cwd=ROOT
        )
        if r.returncode != rc:
            raise AssertionError((cmd, r.returncode, rc, r.stdout[:120], r.stderr[-1600:]))
        return r.stdout

    for backend in args.backends:
        script = work / ("shot-parity-" + backend)
        run([*compiler, ROOT / "examples/vqpu/shot_parity.ath", "--backend", backend, "-O2", "-o", script])
        for i, (raw, rc, expected) in enumerate(shot_reports()):
            out = run([script], rc, raw)
            assert out == expected, (i, out[:60])
            log.append({"backend": backend, "case": f"shot-{i}", "bytes": len(raw), "expected_status": rc})

        binary = work / ("roundtrip-" + backend)
        run([*compiler, CASE / "json_roundtrip.aeth", "--backend", backend, "-O2", "-o", binary])
        run([binary])
        file = work / "JSON 输入.json"
        for i, (raw, rc, expected) in enumerate(samples()):
            file.write_bytes(raw)
            out = run([binary, file], rc)
            if isinstance(expected, bytes):
                assert out == expected, (i, out[:60], expected[:60])
            elif not rc:
                assert json.loads(out) == expected, i
            else:
                assert re.fullmatch(rb"offset=[0-9]+\n", out), (i, out[:60])
            log.append({"backend": backend, "case": i, "bytes": len(raw), "expected_status": rc})

        ext, flag = ("c", "--emit-c") if backend == "c" else ("ll", "--emit-llvm")
        source = work / ("json-fault." + ext)
        run([*compiler, CASE / "json_faults.aeth", flag, "-O0", "-o", source])
        code = source.read_text()
        prefix = "" if backend == "c" else "@"
        for call in ("malloc", "calloc", "realloc", "free"):
            pattern = rf"\b{call}\b" if not prefix else rf"@{call}\b"
            code = re.sub(pattern, prefix + "test_" + call, code)
        if backend == "c":
            code = (
                "#include <stdint.h>\nvoid *test_malloc(uint64_t); void *test_calloc(uint64_t,uint64_t); "
                "void *test_realloc(void*,uint64_t); void test_free(void*);\n" + code
            )
        source.write_text(code)
        faults = work / ("faults-" + backend)
        run(
            [
                *emitted_source_compiler(backend, cc),
                "-O1",
                "-g",
                "-fsanitize=address,undefined",
                source,
                ROOT / "tests/regressions/math/allocation_shim.c",
                "-lm",
                "-o",
                faults,
            ]
        )
        run([faults])
    (work / "results.json").write_text(json.dumps(log, indent=2) + "\n")
    print(f"JSON: {len(log)} documents, exact getters, UTF-8, emitters and allocation failure paths passed")


if __name__ == "__main__":
    main()
