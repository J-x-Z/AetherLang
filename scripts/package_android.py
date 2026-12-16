"""Cross-build a relocatable Android arm64 Core + JXZ + Vulkan toolchain."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = {
    "aethc": "core/aethc.aeth",
    "jxz": "jxz/src/main.aeth",
    "devicec": "core/devicec.aeth",
    "qisac": "core/qisac.aeth",
    "aether-equiv": "tools/quantum/equiv.aeth",
    "aether-schedule": "tools/quantum/schedule.aeth",
    "aether-qplugins": "tools/quantum/qplugins.aeth",
    **{name: f"tools/quantum/{name}.aeth" for name in ("vqrun", "vqsample", "vqobserve", "qresume")},
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(*args):
    subprocess.run([str(x) for x in args], check=True, cwd=ROOT)


def validate(path):
    # ELF64, little endian, ET_DYN, EM_AARCH64. Check all PT_LOAD segments.
    with path.open("rb") as stream:
        header = stream.read(64)
        if header[:6] != b"\x7fELF\x02\x01" or header[16:20] != b"\x03\x00\xb7\x00":
            raise ValueError(f"{path} is not AArch64 PIE")
        stream.seek(int.from_bytes(header[32:40], "little"))
        size = int.from_bytes(header[54:56], "little")
        loads = []
        for _ in range(int.from_bytes(header[56:58], "little")):
            ph = stream.read(size)
            if ph[:4] == b"\1\0\0\0":
                loads.append(int.from_bytes(ph[48:56], "little"))
        if not loads or min(loads) < 16384:
            raise ValueError(f"{path} missing 16 KiB segment alignment")


def revision():
    def git(*args):
        return subprocess.check_output(["git", *args], text=True, cwd=ROOT).strip()

    if git("status", "--porcelain", "--", "stdlib", "src_aether", "runtime", "scripts", "tools/quantum",
           "examples/vqpu", "examples/math", "tests/regressions/platform/errno.aeth", "tests/android_daily.sh", "jxz", "Cargo.toml", "tools/device"):
        raise ValueError("commit package inputs before building")
    return git("rev-parse", "HEAD")


def build(args, work, stage):
    triple = "aarch64-linux-android"
    commit = revision() if not args.development else "development"
    core = work / "core"
    shutil.copytree(ROOT / "src_aether/core", core)
    shutil.copyfile(core / "platform_bionic.aeth", core / "host_libc.aeth")
    for name, source in TOOLS.items():
        obj = work / f"{name}.o"
        src = (work if source.startswith("core/") else ROOT) / source
        run(args.compiler, src, "--sysroot", ROOT, "--target", triple, "--backend", "llvm",
            "-O2", "--emit-obj", "-o", obj)
        loader = [ROOT / "runtime/compute/loader.c"] if name in {
            "vqobserve", "vqsample", "aether-qplugins", "aether-schedule"
        } else []
        if name == "aether-schedule":
            loader.append(ROOT / "runtime/compute/metrics.c")
        run(args.cc, "-O2", "-s", "-fPIE", "-pie", "-Wl,-z,max-page-size=16384",
            "-Wl,-z,common-page-size=16384", obj, *loader, "-ldl", "-lm", "-o", stage / name)
        validate(stage / name)
    assets = stage / "runtime/device"
    assets.mkdir(parents=True)
    run(sys.executable, "-B", "scripts/build_vulkan.py", "--android", "--cc", args.cc,
        "--output", assets / "vulkan.so")
    validate(assets / "vulkan.so")
    pack = work / "aether-device"
    run(args.compiler, "build", ROOT / "tools/device/pack.aeth", "--sysroot", ROOT,
        "--backend", "llvm", "-O2", "-o", pack)
    for kernel in ("vqpu", "pauli", "sample", "parity", "born", "branch", "statevector"):
        run(pack, f"runtime/device/{kernel}.aeth",
            "--target", "vulkan", "--devicec", args.devicec, "--cache", args.work_dir / "adk",
            "-o", assets / f"{kernel}-vulkan.adk")
    (stage / "stdlib").mkdir()
    for src in (ROOT / "stdlib").glob("*.aeth"):
        shutil.copyfile(src, stage / "stdlib" / src.name)
    for src in ("LICENSE", "scripts/install_android.sh", "tests/android_daily.sh",
                "tests/regressions/platform/errno.aeth"):
        shutil.copyfile(ROOT / src, stage / Path(src).name)
    shutil.copytree(ROOT / "examples/vqpu", stage / "examples/vqpu",
                    ignore=shutil.ignore_patterns("*.aqi", "*.o", ".*"))
    (stage / "examples/math").mkdir()
    for name in ("native.json", "phase.aeth", "phase.json", "fit.aeth", "network.aeth"):
        shutil.copyfile(ROOT / "examples/math" / name, stage / "examples/math" / name)
    version = tomllib.loads((ROOT / "Cargo.toml").read_text())["package"]["version"]
    if not args.development and commit != revision():
        raise ValueError("source identity changed during the build")
    meta = {"version": version, "source_commit": commit, "target": triple, "compiler": "self-hosted Core",
            "commands": sorted(TOOLS), "seed_sha256": digest(args.compiler),
            "devicec_sha256": digest(args.devicec), "page_alignment": 16384}
    (stage / "android.json").write_text(json.dumps(meta, indent=2) + "\n")
    sums = stage / "SHA256SUMS"
    sums.write_text("".join(f"{digest(p)}  {p.relative_to(stage).as_posix()}\n"
                            for p in sorted(stage.rglob("*")) if p.is_file()))
    print("manifest", digest(sums), "commit", commit, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("compiler", "devicec", "work-dir", "output", "cc"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--development", action="store_true", help="unversioned integration tests only")
    args = parser.parse_args()
    for name, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, name, value.absolute())
    if args.output.exists() or args.output.is_symlink():
        parser.error("choose a new output directory")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.work_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.work_dir) as scratch, \
            tempfile.TemporaryDirectory(dir=args.output.parent) as depot:
        stage = Path(depot) / "kit"
        stage.mkdir()
        build(args, Path(scratch), stage)
        os.rename(stage, args.output)


if __name__ == "__main__":
    main()
