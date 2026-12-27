"""Check dynamic signed division and remainder with the compilers shipped in an SDK."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile


def sha(path):
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
        return digest.hexdigest()


def cases():
    # docs/BOOTSTRAP.md specifies a trap for both operations at MIN/-1.
    # The adjacent odd dividend uses truncation toward zero, so r is -1.
    for bits in (8, 64):
        limit = 1 << (bits - 1)
        for x, y, quotient, remainder in (
            (-limit + 1, -1, limit - 1, 0),
            (-limit, -2, limit // 2, 0),
            (-limit, 1, -limit, 0),
            (-limit + 1, 2, 1 - limit // 2, -1),
            (-limit, -1, None, None),
        ):
            for op, expected in enumerate((quotient, remainder)):
                yield [str(bits), str(op), str(x), str(y)], expected


def no_core():
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def check(exe, env, args, expected):
    # Match the native bootstrap trap tests. An ordinary nonzero exit, SIGFPE
    # or an unrelated crash is not evidence that the compiler emitted a guard.
    opts = {"preexec_fn": no_core} if os.name == "posix" else {}
    p = subprocess.run([exe, *args], cwd=exe.parent, env=env, capture_output=True,
                       timeout=10, **opts)
    if expected is None:
        # On Win64 the explicit trap uses UD2 (STATUS_ILLEGAL_INSTRUCTION).
        # In particular, reject the processor's implicit integer divide exception.
        trapped = (p.returncode == 0xc000001d if os.name == "nt"
                   else p.returncode in (-signal.SIGILL, -signal.SIGTRAP))
        ok = trapped and not p.stdout
    else:
        ok = p.returncode == 0 and p.stdout == f"{expected}{os.linesep}".encode()
    # Decimal strings keep full i64 precision in JSON consumers.
    return dict(args=args, expected="trap" if expected is None else str(expected),
                exit=p.returncode, stdout=p.stdout.decode(errors="replace").strip(),
                stderr=p.stderr.decode(errors="replace")[:512], passed=ok and not p.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kit", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    args = parser.parse_args()
    kit = args.kit.resolve(strict=True)
    if os.name != "nt" and not (kit/"aethc-native").is_file():
        kit = (kit/"bin").resolve(strict=True)
    manifest = json.loads((kit/"manifest.json").read_bytes())
    src = Path(__file__).resolve().with_suffix(".aeth")
    if os.name == "nt":
        if manifest.get("target") != "x86_64-windows-gnu":
            parser.error("expected a Windows x64 SDK")
        tools = {"native": kit/"aethc.exe"}
    else:
        tools = {"seed": kit/"aethc", "native": kit/"aethc-native"}
    args.work_dir.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="signed-edges-", dir=args.work_dir.resolve()))
    print(root, flush=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AETHER_", "AETHC"))}
    env.update(AETHER_SYSROOT=str(kit), AETHER_PATH=str(kit/"stdlib"), TMPDIR=str(root))
    files = [src, Path(__file__), kit/"manifest.json", *tools.values()]
    if (kit/"aether-cc").is_file():
        files.append(kit/"aether-cc")
        env.update(CC=str(kit/"aether-cc"), AETHER_IR_CC=str(kit/"aether-cc"))
    report = dict(schema="aether.signed-edges/1", version=manifest["version"],
                  commit=manifest["source_commit"], sha256={p.name: sha(p) for p in files},
                  argv=["bits", "0=div,1=rem", "dividend", "divisor"], builds={}, complete=False)
    if os.name == "nt":
        # Inherit no error dialog only within this test process and its children.
        import ctypes
        kernel = ctypes.WinDLL("kernel32", winmode=0x800)
        previous = kernel.SetErrorMode(kernel.GetErrorMode() | 0x0002)
    try:
        for role, cc in tools.items():
            for backend in ("c", "llvm"):
                for opt in ("-O0", "-O3"):
                    tag = f"{role}-{backend}{opt}"
                    exe = root/(tag + ".exe" if os.name == "nt" else tag)
                    subprocess.run([cc, "build", src, "--sysroot", kit, "--backend", backend,
                                    opt, "-o", exe], cwd=root, env=env, timeout=120, check=True)
                    rows = [check(exe, env, *case) for case in cases()]
                    report["builds"][tag] = dict(sha256=sha(exe), cases=rows)
        failures = [(tag, row) for tag, build in report["builds"].items()
                    for row in build["cases"] if not row["passed"]]
        if failures:
            raise SystemExit(f"{len(failures)} failures, first {failures[0]}")
        report["complete"] = True
    finally:
        if os.name == "nt":
            kernel.SetErrorMode(previous)
        (root/"report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(len(report["builds"]), "builds,", len(list(cases())), "cases per build passed")


if __name__ == "__main__":
    main()
