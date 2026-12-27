#!/usr/bin/env python3
"""POSIX lifetime checks. Pass --kit DIR containing aethc and aethc-native.

Run in a checkout with Python 3, Clang, SQLite and an OpenSSL CLI/libcrypto
pair supporting ML-KEM CMS. --core-only omits only the linked inference run.
A compiler-only kit uses the checkout's stdlib unless --sysroot is supplied.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE.parent / "engineering04"))
from deployment_types import SOURCE, variants
from language_compare import FILES, FILES_CALLER, TASKS
from legacy_examples import EXPECTED
from measure import checksum
from provider import Rig
from training import reference_forward

REG = ROOT / "tests/regressions"
FIXTURES = [
    ROOT / "examples/ownership.aeth",
    *(REG / "bootstrap/owned" / (name + ".aeth")
      for name in ("cleanup", "error_paths", "result", "temporary_arguments")),
    REG / "owned_resources.aeth", REG / "owned_fd_cleanup.aeth",
    *(REG / "async04" / (name + ".aeth")
      for name in ("arg_owner", "owner_transfer", "borrow_short", "propagate")),
]
PIXELS = ROOT / "examples/language04/pixels.aeth"
PIXEL_LINE = "BGRA 16 bytes, 2 spans, 24 byte target, two leases reclaimed\n"


def process(work, *cmd):
    p = subprocess.run(cmd, cwd=work, capture_output=True, timeout=90, text=True)
    if p.returncode:
        raise RuntimeError((Path(cmd[0]).name, p.returncode, p.stderr[:1600]))
    return p


def prepare(work, cc):
    # Stage each standalone fixture as its own module. Keep its main body,
    # globals and drop registrations intact. One native link per matrix cell.
    imports = ["use paired::read_pair;", "use pixels::{pixels_target_size,pixels_convert};"]
    calls = []
    for i, src in enumerate(FIXTURES, 1):
        text = src.read_text()
        name = "check_" + src.stem
        assert text.count("fn main(") == 1, src
        (work / ("v_" + src.name)).write_text(text.replace("fn main(", "pub fn " + name + "("))
        imports.append(f"use v_{src.stem}::{name};")
        calls.append(f"if {name}()!=0 {{return {i};}}")
    imports.append('extern "C" {fn lifetime_files()->i32; fn lifetime_pixels()->i32;}')
    main = ["fn main()->i32 {", *calls, "if lifetime_files()!=0 {return 61;}",
            "if lifetime_pixels()!=0 {return 62;}", "0", "}"]
    source = work / "probes.aeth"
    source.write_text("\n".join(imports + main) + "\n")

    (work / "paired.aeth").write_text(FILES["aeth"].source())
    # C's implicit success exit only applies to main, not to a renamed entry.
    assert FILES_CALLER.rstrip().endswith("}")
    (work / "files.c").write_text(FILES_CALLER.rstrip()[:-1] + "return 0;\n}\n")
    for name, data in (("a", b"\x07"), ("b", b"\x0b"), ("empty", b"")):
        (work / (name + ".bin")).write_bytes(data)
    extra = ["-I", PIXELS.parent]
    for name, src in (("files", work / "files.c"), ("pixels", PIXELS.with_suffix(".c"))):
        obj = work / (name + ".o")
        process(work, cc, "-std=c11", "-O2", "-UNDEBUG", "-Wall", "-Wextra", "-Werror",
                "-Dmain=lifetime_" + name, "-I", ROOT / "runtime/graphics", "-c", src, "-o", obj)
        extra.extend(("--link-object", obj))
    expected = EXPECTED["ownership.aeth"]
    expected += "".join(" ".join(map(str, row)) + "\n" for row in TASKS["files"][3])
    return source, extra, expected + PIXEL_LINE


def diagnostics(work, tool, root):
    cases = {}
    owner = FIXTURES[0].read_text()
    move = "consume_point(p);"
    assert owner.count(move) == 1
    shared = "use vec::Vec;\nfn count(v:shared Vec<i32>)->u64{v.len}\nfn main()->i32{0}\n"
    probes = [
        ("after_move", owner.replace(move, move + "print_point(&p);"), "E2301"),
        ("legacy_ai", (ROOT / "examples/ai_native_test.aeth").read_text(), "reject"),
        ("shared_vec", shared, "reject"),
        ("borrowed_vec", shared.replace("shared ", "&"), None),
    ]
    for name, code in (("duplicate_move", "E2301"), ("moved_input", "E2301"), ("view_direct", "E2405")):
        probes.append((name, (REG / "async04/reject" / (name + ".aeth")).read_text(), code))
    for name, text, code, anchors, reasons in [
        *((n, t, c, (), ()) for n, t, c in probes), *variants(SOURCE.read_text())
    ]:
        path = work / (name + ".aeth")
        path.write_text(text)
        cmd = [tool, "check", path, "--sysroot", root, "-I", SOURCE.parent, "--error-format", "json"]
        p = subprocess.run(cmd, cwd=work, capture_output=True, text=True, timeout=30)
        assert p.returncode == int(code is not None), (tool.name, name, p.returncode, p.stderr[:500])
        row = cases[name] = {"exit": p.returncode}
        if code is None:
            continue
        d = json.loads(p.stderr)
        loc = d["location"]
        start, end = loc["start"], loc["end"]
        raw = text.encode()
        assert Path(loc["file"]).resolve() == path and 0 <= start < end <= len(raw), (name, d)
        assert d["severity"] == "error" and (code == "reject" or d["code"] == code), (name, d)
        assert all(term in d["message"].lower() for term in reasons), (name, d)
        if anchors:
            assert any(raw.count(a) == 1 and raw.index(a) <= start < raw.index(a) + len(a)
                       for a in map(str.encode, anchors)), (name, d)
        if name == "shared_vec":
            assert raw[start:end].startswith(b"shared"), d
        row.update(code=d["code"], line=loc["line"], start=start, end=end, message=d["message"])
    return cases


def build(work, tool, root, source, output, backend, opt, extra=()):
    process(work, tool, "build", source, "--sysroot", root, "--backend", backend,
            "-O" + str(opt), *extra, "-o", output)
    return checksum(output)


def public_store(work, tool, root, ssl, crypto):
    # Same protected storage boundary as engineering04/locker.py, without
    # training or starting a server. Consume the two public demo models.
    provider, locker = work / "evp", work / "locker"
    extra = ("--link-object", crypto)
    build(work, tool, root, SOURCE.with_name("provider.aeth"), provider, "llvm", 0, extra)
    link = (*extra, "-l", "sqlite3")
    build(work, tool, root, SOURCE.with_name("locker.aeth"), locker, "llvm", 0, link)
    r = Rig(work, ssl, provider)
    version = r.op("version").decode().strip()
    assert version in r.tool("version").decode(), "OpenSSL CLI and library must match"
    publisher = r.generate("ED25519", "issuer.pub")
    recipient = r.recipient()
    db = work / "store.sqlite"
    metadata = {"openssl": version, "libcrypto_sha256": checksum(crypto), "public_models": {}}
    models = (ROOT / "examples/web/hybrid/models.mjs").read_text()
    for ident, name in ((12, "hybrid"), (15, "mlp")):
        path = work / (name + ".anm")
        raw = re.search('export const ' + name + '="([^"]+)"', models)[1]
        path.write_bytes(base64.b64decode(raw, validate=True))
        metadata["public_models"][name] = checksum(path)
        r.op("seal", "recipient.der", path, "asset.cms")
        r.call(locker, "inventory", ident, 2, 1, "recipient.pub", "asset.cms", "inventory.json")
        r.op("sign", "inventory.json", "sig", data=publisher)
        result = r.call(locker, "install", ident, 2, 1, "issuer.pub", db,
                        "inventory.json", "sig", "asset.cms", data=recipient)
        assert json.loads(result)["generation"] == 1

    return r, db, recipient, metadata


def inference_fixture(work, tool, root, ssl, crypto):
    r, db, recipient, metadata = public_store(work, tool, root, ssl, crypto)
    other = r.recipient("other")
    link = ("--link-object", crypto, "-l", "sqlite3")

    def exercise(exe):
        checks = {}

        def request(name, code, xy=(370, -250), ident=12, floor=1, polls=3, ns=5000000000, key=recipient):
            # Rig never logs stdin or data returned by a failed operation.
            data = r.call(exe, db, "issuer.pub", ident, floor, ns, polls, *xy, data=key, code=code)
            row = checks[name] = {"exit": code}
            if code:
                assert not data, name
                return
            reply = json.loads(data)
            assert reply["generation"] == 1 and reply["polls"] == 3 and reply["released"] == 1, name
            ref = reference_forward(work / "hybrid.anm", xy[0] / 1000, xy[1] / 1000)[0]
            assert abs(reply["probability"] - ref) < 2e-12, name
            row.update(reply, reference=ref)

        request("ok", 0)
        request("bounds", 0, xy=(-4000, 4000))
        request("zero_deadline", 75, ns=0)
        for n in range(3):
            request("cancel_" + str(n), 75, polls=n)
        request("shape_error", 42, xy=(370,))
        request("schema_after_decode", 40, ident=15)
        request("floor", 67, floor=2)
        request("other_recipient", 65, key=other)
        request("too_many_coordinates", 64, xy=(370, -250, 1))
        request("no_coordinates", 64, xy=())
        request("outside_domain", 64, xy=(4001, 0))
        request("invalid_coordinate", 64, xy=(370, "bad"))
        request("negative_budget", 64, ns=-1)
        request("budget_overflow", 64, polls=1 << 63)
        return checks

    return exercise, link, metadata


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kit", type=Path, required=True)
    p.add_argument("--sysroot", type=Path)
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--cc", default=os.environ.get("CC", "clang"))
    p.add_argument("--core-only", action="store_true")
    p.add_argument("--openssl", type=Path)
    p.add_argument("--libcrypto", type=Path)
    a = p.parse_args()
    if not __debug__:
        p.error("assertions required")
    kit = a.kit.resolve(strict=True)
    root = (a.sysroot or (kit if (kit / "stdlib").is_dir() else ROOT)).resolve(strict=True)
    tools = [(kit / n).resolve(strict=True) for n in ("aethc", "aethc-native")]
    folder = a.work_dir.resolve()
    folder.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="lifetime-", dir=folder))
    print(out, flush=True)
    for var in ("AETHER_PATH", "AETHER_BACKEND", "AETHER_SYSROOT"):
        os.environ.pop(var, None)
    report = dict(status="running", tools={}, cells=[], async_infer=not a.core_only,
                  sysroot="kit" if root == kit else "checkout" if root == ROOT else "explicit",
                  sources={str(f.relative_to(ROOT)): checksum(f)
                           for f in [*FIXTURES, PIXELS, PIXELS.with_suffix(".c"), SOURCE,
                                     HERE / "lifetime.py", HERE.parent / "engineering04/language_compare.py"]},
                  stdlib={name: checksum(root / "stdlib" / (name + ".aeth"))
                          for name in ("owned_vec", "owned_quantum", "owned_fd", "gfx_pool", "parse_int")})

    def save():
        (out / "results.json").write_text(json.dumps(report, indent=2) + "\n")

    with tempfile.TemporaryDirectory(dir=out) as tmp:
        work = Path(tmp)
        os.environ["TMPDIR"] = tmp
        source, flags, expected = prepare(work, a.cc)
        report["expected_stdout"] = expected
        for tool in tools:
            report["tools"][tool.name] = dict(sha256=checksum(tool),
                version=process(work, tool, "-V").stdout.strip(), diagnostics=diagnostics(work, tool, root))
        save()
        if not a.core_only:
            ssl = (a.openssl or Path(shutil.which("openssl") or "openssl")).resolve(strict=True)
            lib = "libcrypto.dylib" if sys.platform == "darwin" else "libcrypto.so"
            crypto = (a.libcrypto or ssl.parent.parent / "lib" / lib).resolve(strict=True)
            exercise, link, report["fixture"] = inference_fixture(work, tools[0], root, ssl, crypto)
        for tool in tools:
            for backend in ("c", "llvm"):
                for opt in (0, 2, 3):
                    name = f"{tool.name}-{backend}-O{opt}"
                    cell = dict(id=name, status="building")
                    report["cells"].append(cell)
                    save()
                    exe = work / name
                    cell["core_sha256"] = build(work, tool, root, source, exe, backend, opt, flags)
                    run = process(work, exe)
                    assert run.stdout == expected and not run.stderr, (name, run.stdout, run.stderr)
                    cell["core_stdout"] = run.stdout
                    cell["status"] = "core_passed"
                    if not a.core_only:
                        save()
                        cell["inference_sha256"] = build(work, tool, root, SOURCE, exe, backend, opt, link)
                        cell["inference"] = exercise(exe)
                    cell["status"] = "passed"
                    save()
                    print(name, "passed", flush=True)
        assert len(report["cells"]) == 12
        assert all(checksum(t) == report["tools"][t.name]["sha256"] for t in tools)
        report["status"] = "passed"
        save()


if __name__ == "__main__":
    main()
