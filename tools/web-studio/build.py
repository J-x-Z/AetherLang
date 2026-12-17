"""Build the optional static browser development page in a fresh directory."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile

TOOL = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOL.parents[1] / "scripts"))
from web_build import ROOT, RUNTIME, IMPORTS, compiler, native, run

CC = os.getenv("AETHER_WEB_CC", "clang")
LD = os.getenv("AETHER_WEB_LD", "wasm-ld")
NPM = TOOL / "node_modules"
CLANG = NPM / "@live-codes/clang-wasm"
WASI = NPM / "@bjorn3/browser_wasi_shim"


def save_json(file, data):
    file.write_bytes(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())


def samples(root):
    web = root / "examples" / "web"
    bell = json.loads((web / "bell.json").read_bytes())
    bell["budget"] = 64 * 1024 * 1024
    return {
        "core": {
            "mode": "main",
            "hint": "修改最后一行调用的参数，计算从 1 到 n 的和。",
            "source": """fn sum_to(n: i32) -> i32 {
    let mut i: i32 = 1;
    let mut total: i32 = 0;
    while i <= n {
        total += i;
        i += 1;
    }
    total
}

fn main() -> i32 {
    sum_to(100)
}
""",
        },
        "script": {
            "script": True,
            "mode": "main",
            "hint": "每一项是前两项之和。修改迭代次数再运行。",
            "source": """def main():
    a = 0
    b = 1
    i = 0
    while i < 10:
        next_value = a + b
        a = b
        b = next_value
        i = i + 1
    return a
""",
        },
        "fit": {
            "mode": "floats",
            "hint": "输入为 JSON 数组。前五项是横坐标 −2 到 2 的观测值，最后一项为 0 至 128 的整数。",
            "source": (web / "fit.aeth").read_text(encoding="utf-8"),
            "input": "[-4.5, -2.5, -0.5, 1.5, 3.5, 48]",
        },
        "lab": {
            "mode": "task",
            "hint": "修改 gates 或 shots，观察态矢量与采样。只改输入会复用已编译的模块。",
            "source": (web / "lab.aeth").read_text(encoding="utf-8"),
            "input": json.dumps(bell, indent=2),
        },
    }


def build_compiler(out, work):
    # The desktop compiler only builds this host tool. The tool compiles
    # studio.aeth and its transitive compiler modules with wasm32 layout.
    tool = work / ("make-wasi.exe" if os.name == "nt" else "make-wasi")
    core = ROOT / "src_aether/core"
    native(TOOL / "make-wasi.aeth", tool, compiler(), [core])
    generated = work / "studio.c"
    run(tool, TOOL / "studio.aeth", core, ROOT / "stdlib", generated)

    sysroot = work / "sysroot"
    with tarfile.open(CLANG / "assets/bin/sysroot.tar.gz", "r:gz") as archive:
        archive.extractall(sysroot, filter="data")
    resource = sysroot / "lib/clang/22"
    libc = sysroot / "lib/wasm32-wasi"
    flags = ["--target=wasm32-wasi", "-mcpu=mvp", "-Oz", "-ffunction-sections",
             "-fdata-sections", "-std=gnu11", "-fno-builtin", "-ffp-contract=off",
             "--sysroot=" + str(sysroot), "-isystem", resource / "include"]
    names = "realloc memcmp fread fwrite fseek ftell snprintf write read realpath".split()
    aliases = [f"-D{name}=ac_{name}" for name in names]
    run(CC, *flags, *aliases, "-c", generated, "-o", work / "studio.o")
    run(CC, *flags, "-c", TOOL / "compat.c", "-o", work / "compat.o")
    run(LD, "--gc-sections", "--fatal-warnings", "--strip-all", "--max-memory=201326592",
        "-z", "stack-size=4194304", libc / "crt1.o", work / "studio.o", work / "compat.o",
        libc / "libc.a", resource / "lib/wasi/libclang_rt.builtins-wasm32.a",
        "-o", out / "compiler.wasm")


def install_assets(out):
    for file in (TOOL / "site").iterdir():
        if file.suffix in (".html", ".css", ".js", ".mjs"):
            shutil.copyfile(file, out / file.name)
    shutil.copyfile(RUNTIME / "core.mjs", out / "core.mjs")
    save_json(out / "examples.json", samples(ROOT))
    save_json(out / "stdlib.json", {p.name: p.read_text(encoding="utf-8")
                                    for p in sorted((ROOT / "stdlib").glob("*.aeth"))})
    (out / "allowed.txt").write_bytes(("\n".join(IMPORTS) + "\n").encode("ascii"))
    for entry, defines in (("main", ["-DAW_MAIN"]), ("request", [])):
        run(CC, "--target=wasm32-unknown-unknown", "-mcpu=mvp", "-std=gnu11", "-O3",
            "-ffreestanding", "-fno-builtin", "-fno-math-errno", "-ffp-contract=off",
            "-fvisibility=hidden", "-ffunction-sections", "-fdata-sections", *defines,
            "-c", RUNTIME / "abi.c", "-o", out / (entry + ".o"))

    shutil.copyfile(CLANG / "dist/clang-wasm-toolchain.global.js", out / "toolchain.js")
    assets = out / "assets"
    shutil.copytree(CLANG / "assets/bin", assets / "bin")
    shutil.copyfile(CLANG / "assets/runtime-manifest.v1.json", assets / "runtime-manifest.v1.json")
    (out / "wasi").mkdir()
    for source in (WASI / "dist").glob("*.js"):
        shutil.copyfile(source, out / "wasi" / source.name)
    notices = out / "licenses"
    notices.mkdir()
    shutil.copyfile(ROOT / "LICENSE", notices / "AetherLang.txt")
    shutil.copyfile(CLANG / "LICENSE", notices / "clang-wasm.txt")
    shutil.copyfile(CLANG / "THIRD-PARTY-NOTICES.md", notices / "THIRD-PARTY-NOTICES.md")
    shutil.copyfile(WASI / "LICENSE-MIT", notices / "browser-wasi-shim.txt")
    shutil.copyfile(NPM / "fflate/LICENSE", notices / "fflate.txt")
    for file in (NPM / "@wasm-idle/llvm-core").glob("LICENSE*.txt"):
        shutil.copyfile(file, notices / file.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new static site directory")
    dest = parser.parse_args().output.resolve()
    if dest.exists():
        parser.error(f"choose an unused directory: {dest}")
    if not hasattr(tarfile, "data_filter"):
        parser.error("Python 3.12+ or a Python with tarfile.data_filter is required")
    if not (CLANG / "assets/bin/sysroot.tar.gz").is_file():
        parser.error("run npm ci --ignore-scripts --prefix tools/web-studio first")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as d:
        work = Path(d)
        out = work / "out"
        out.mkdir()
        build_compiler(out, work)
        install_assets(out)
        files = sorted(f for f in out.rglob("*") if f.is_file())
        hashes = [hashlib.sha256(f.read_bytes()).hexdigest() + "  " +
                  f.relative_to(out).as_posix() + "\n" for f in files]
        (out / "SHA256SUMS").write_bytes("".join(hashes).encode())
        out.rename(dest)
    print(f"Static development page ready in {dest}")


if __name__ == "__main__":
    main()
