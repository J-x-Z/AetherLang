"""Build-only tools. The visitor runs neither the compiler nor Python."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "runtime/web"
VERSION = "0.3.3-dev"
ABI = 1
IMPORTS = "sin cos exp log pow atan2 tanh strtod aw_log aw_now aw_random aw_read aw_write aw_request aw_present".split()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(*args):
    subprocess.run([str(a) for a in args], check=True)


def compiler(path=None):
    sibling = ROOT / ("aethc.exe" if os.name == "nt" else "aethc-native")
    name = path or os.getenv("WEB_COMPILER") or (sibling if sibling.is_file() else "aethc-native")
    driver = shutil.which(str(name))
    if driver and subprocess.check_output([driver, "--version"], text=True).strip() == f"aethc {VERSION} (self-hosted)":
        return driver
    raise SystemExit(f"need the self-hosted {VERSION} compiler. Build it with scripts/build_web.sh compiler or set WEB_COMPILER.")


def generate(source, scratch, driver, target, includes=()):
    result = scratch / f"{target}.c"
    search = [a for d in includes for a in ("-I", Path(d).resolve())]
    run(driver, "build", source.resolve(), "--sysroot", ROOT, *search, "--backend", "c",
        "--target", target, "--emit-c", "-o", result)
    body = result.read_text(encoding="utf-8")
    if re.search(r"(?m)^int32_t aether_run\(\w+\*\s+\w+\)\s*\{", body):
        return result, []
    if target == "web" and "int aw_main(void)" in body:
        return result, ["-DAW_MAIN"]
    if target == "native" and "int main(int argc,char **argv)" in body:
        return result, None
    raise SystemExit("expected fn main() or #[no_mangle] fn aether_run(request:*WebRequest)->i32")


def native(source, dest, driver, includes=()):
    with tempfile.TemporaryDirectory() as temp:
        program, defines = generate(source, Path(temp), driver, "native", includes)
        parts = [] if defines is None else [RUNTIME / "reference.c"]
        link = (["-Wl,-dead_strip", "-lm"] if sys.platform == "darwin" else
                [] if os.name == "nt" else ["-Wl,--gc-sections", "-lm"])
        run(os.getenv("CC", "clang"), "-O3", "-std=gnu11", "-fno-builtin", "-ffp-contract=off",
            "-fno-math-errno", "-ffunction-sections", "-fdata-sections", program, *parts,
            *link, "-o", dest)


def modules(source, dest, driver, simd=True, includes=()):
    clang = os.getenv("AETHER_WEB_CC", "clang")
    linker = os.getenv("AETHER_WEB_LD", "wasm-ld")
    with tempfile.TemporaryDirectory() as temp:
        scratch = Path(temp)
        program, defines = generate(source, scratch, driver, "web", includes)
        allow = scratch / "allowed.txt"
        allow.write_bytes(("\n".join(IMPORTS) + "\n").encode("ascii"))
        for variant in (["scalar", "simd"] if simd else ["scalar"]):
            flags = ["--target=wasm32-unknown-unknown", "-mcpu=mvp", "-std=gnu11", "-O3",
                     "-ffreestanding", "-fno-builtin", "-fno-math-errno", "-ffp-contract=off",
                     "-fvisibility=hidden", "-ffunction-sections", "-fdata-sections"]
            if variant == "simd":
                flags += ["-msimd128"]
            run(clang, *flags, "-c", program, "-o", scratch / "program.o")
            run(clang, *flags, *defines, "-c", RUNTIME / "abi.c", "-o", scratch / "abi.o")
            run(linker, "--no-entry", "--export-memory", "--initial-memory=2097152",
                "--max-memory=536870912", "-z", "stack-size=1048576", "--gc-sections",
                "--fatal-warnings", "--strip-all", f"--allow-undefined-file={allow}",
                scratch / "program.o", scratch / "abi.o", "-o", dest / (variant + ".wasm"))
        return "main" if defines else "application"


def write_manifest(folder, fields):
    files = {p.name: {"sha256": digest(p), "bytes": p.stat().st_size}
             for p in sorted(folder.iterdir()) if p.is_file() and p.name != "manifest.json"}
    meta = dict(schema="aether.web/1", abi=ABI, version=VERSION, files=files, **fields)
    (folder / "manifest.json").write_bytes((json.dumps(meta, indent=2, ensure_ascii=False) + "\n").encode())
    return meta
