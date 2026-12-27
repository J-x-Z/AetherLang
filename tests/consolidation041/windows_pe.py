#!/usr/bin/env python3
"""Verify and run the Windows x64 matrix from portable.py (C/LLVM, O0/O3).

Use Python 3.10+ with -I -B. Supply --pe-dir, --dll-dir, --out, an independently
recorded --manifest-sha256 for portable.json and the full OpenSSL_version(0)
line as --expect-version. Keep pqkat.py and pqkat.json beside this script or
pass --fixtures. On any host --check-only verifies and stages the inputs.
It never starts the PE files or verifies the runtime library version.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

# The helper can be supplied separately on a machine without a source checkout.
# Review and update this digest when changing pqkat.py. It pins its own JSON.
HELPER_PIN = "065053363d3ffde0f007827be0c9dd515bf7e7b14317acb3b3786f75f683de5e"
FAMILIES = ("ordered", "secret", "provider", "ed", "pq")
NAMES = [f"{family}-{backend}-{level}" for backend in ("c", "llvm")
         for level in (0, 3) for family in FAMILIES]
# The same negative control as provider.py, active in only one child at a time.
NULL_CONFIG = b"openssl_conf = init\n[init]\nproviders = p\n[p]\nnull = n\n[n]\nactivate = 1\n"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def checked(path, pin):
    data = path.read_bytes()
    if sha(data) != pin:
        raise ValueError("SHA-256 mismatch: " + path.name)
    return data


def public_vectors(source, work, report):
    helpers = work / "fixtures"
    helpers.mkdir()
    helper = helpers / "pqkat.py"
    helper.write_bytes(checked(source / helper.name, HELPER_PIN))
    report["verified"][helper.name] = HELPER_PIN
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location("portable_pqkat", helper)
    kat = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(kat)
    kat.FIXTURE.write_bytes(checked(source / "pqkat.json", kat.PIN))
    report["verified"]["pqkat.json"] = kat.PIN
    cases = kat.prepare(work, None)
    report["public_vectors"] = [[c["tgId"], c["tcId"]] for c in cases]


def stage(args, work, report):
    manifest = json.loads(checked(args.pe_dir / "portable.json", args.manifest_sha256))
    if (manifest["target"] != "x86_64-pc-windows-gnu" or sorted(manifest["level"]) != [0, 3]
            or set(manifest["linked"]) != set(NAMES)):
        raise ValueError("expected all Windows x64 C and LLVM O0/O3 programs")
    dlls = [name for name in manifest["providers"]
            if re.fullmatch(r"libcrypto-[a-zA-Z0-9._-]+-x64\.dll", name)]
    if len(dlls) != 1:
        raise ValueError("expected one libcrypto x64 DLL in portable.json")
    dll = dlls[0]
    report.update(target=manifest["target"], sdk_manifest=manifest["sdk_manifest"],
                  compiler=manifest["compiler"], tests=manifest["tests"], provider_dll=dll)
    # Stage the checked bytes only. The input directories never go on PATH.
    files = [(args.pe_dir / (s + ".exe"), manifest["linked"][s]) for s in NAMES]
    files.append((args.dll_dir / dll, manifest["providers"][dll]))
    for source, pin in files:
        (work / source.name).write_bytes(checked(source, pin))
        report["verified"][source.name] = pin
    public_vectors(args.fixtures, work, report)
    (work / "default.cnf").write_bytes(b"# built-in default provider\n")
    (work / "null.cnf").write_bytes(NULL_CONFIG)


def run_one(work, stem, control, env, expected):
    cmd = [str(work / (stem + ".exe"))]
    if control:
        cmd.append("--expect-unavailable")
    row = dict(program=stem, case="null-provider" if control else "normal", passed=False,
               expected_exit=0, expected_stdout_sha256=sha(expected))
    try:
        # portable.py supplies the same synthetic 5 x 257 bytes to each child.
        proc = subprocess.run(cmd, cwd=work, input=b"Q" * 1285, capture_output=True, timeout=45,
                              env=dict(env, OPENSSL_CONF="null.cnf" if control else "default.cnf"))
        out = proc.stdout.replace(b"\r\n", b"\n")
        row.update(exit=proc.returncode, stdout_sha256=sha(out), stderr_bytes=len(proc.stderr),
                   passed=proc.returncode == 0 and out == expected and not proc.stderr)
        if proc.returncode == 77 and stem.startswith("pq-"):
            row["error"] = "required provider type unavailable"
    except subprocess.TimeoutExpired:
        row["error"] = "timeout"
    except OSError as exc:
        row.update(error=type(exc).__name__, os_error=getattr(exc, "winerror", exc.errno))
    return row


def execute(work, report):
    if sys.platform != "win32":
        raise ValueError("Windows required for execution, use --check-only to verify files")
    root = Path(os.environ["SystemRoot"])
    env = dict(SystemRoot=str(root), WINDIR=str(root), TEMP=str(work), TMP=str(work),
               PATH=os.pathsep.join(map(str, (work, root / "System32", root))))
    # The answers are independent of the tested programs and of each other.
    version = report["expected_library"]
    ed = dict(library=version, external_Ed25519_RFC8032=True, invalid_rejected=3,
              external_SHA256_abc=True, native_SHA256_abc=True)
    expected = dict(ordered=b"pairs 5439\n", secret=b"", provider=b"",
                    ed=(json.dumps(ed, separators=(",", ":")) + "\n").encode(),
                    pq=(version + "\n").encode())
    report.update(windows_version=list(sys.getwindowsversion()[:3]),
                  host_arch=os.environ.get("PROCESSOR_ARCHITEW6432") or os.environ.get("PROCESSOR_ARCHITECTURE"),
                  expected_ed=ed, expected_pairs=5439)
    rows = report["rows"]
    for stem in NAMES:
        family = stem.split("-")[0]
        rows.append(run_one(work, stem, False, env, expected[family]))
        if family == "provider":
            rows.append(run_one(work, stem, True, env, expected[family]))
    report.update(host_executed=any("exit" in r for r in rows),
                  programs_passed=sum(r["passed"] for r in rows if r["case"] == "normal"),
                  null_controls_passed=sum(r["passed"] for r in rows if r["case"] == "null-provider"))
    if len(rows) != 24 or not all(r["passed"] for r in rows):
        raise ValueError("one or more runtime checks failed")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("pe-dir", "dll-dir", "out"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--manifest-sha256", type=str.lower, required=True)
    p.add_argument("--expect-version", required=True, help="full expected OpenSSL library version line")
    p.add_argument("--fixtures", type=Path, default=Path(__file__).resolve().parent)
    p.add_argument("--check-only", action="store_true", help="stage and verify files without executing PE")
    a = p.parse_args()
    if not __debug__:
        p.error("run without -O so pqkat.prepare validates its inputs")
    if not re.fullmatch(r"[0-9a-f]{64}", a.manifest_sha256):
        p.error("--manifest-sha256 requires exactly 64 hexadecimal digits")
    if not a.expect_version.startswith("OpenSSL ") or not a.expect_version.isprintable():
        p.error("--expect-version requires the OpenSSL version string on one line")
    if a.out.suffix.lower() != ".json" or a.out.name.lower() in ("portable.json", "pqkat.json"):
        p.error("choose a separate .json result file")
    a.out.parent.mkdir(parents=True, exist_ok=True)
    report = dict(schema="aether.win-portable.v1", status="failed", host_executed=False,
                  platform=sys.platform, python=sys.version.split()[0], check_only=a.check_only,
                  portable_manifest_pin=a.manifest_sha256, expected_library=a.expect_version,
                  script_sha256=sha(Path(__file__).read_bytes()), verified={}, rows=[],
                  scope="Public fixtures. SECRET_TEST_DIRECT checks five fills and scope behavior. "
                        "No pre-free observer, private identity, CMS or certification.")
    try:
        with tempfile.TemporaryDirectory(prefix="pe-", dir=a.out.parent.resolve()) as tmp:
            work = Path(tmp)
            stage(a, work, report)
            if not a.check_only:
                execute(work, report)
        report["status"] = "verified_only" if a.check_only else "passed"
    except (ValueError, OSError, AssertionError, KeyError, TypeError) as exc:
        report["error"] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        if isinstance(exc, OSError) and exc.filename:
            report["file"] = Path(exc.filename).name
    a.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(report["status"], report.get("programs_passed", 0), "PE passes,",
          report.get("null_controls_passed", 0), "null-provider passes")
    return int(report["status"] == "failed")


if __name__ == "__main__":
    raise SystemExit(main())
