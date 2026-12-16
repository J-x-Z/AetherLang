#!/usr/bin/env python3
"""Fresh SDK-free bootstrap, optional broker visibility and process restart."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def sha(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--seed", type=Path, required=True)
    ap.add_argument("--work-dir", type=Path, required=True)
    ap.add_argument("--cudaq", type=Path, action="append", default=[], help="optional actual state provider")
    ap.add_argument("--device", choices=["metal", "vulkan"])
    ap.add_argument("--provider", type=Path)
    args = ap.parse_args()
    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix="isolation-", dir=work))
    print(path, flush=True)
    source = path / "source"
    tools = path / "bin"
    tools.mkdir()
    tmp = path / "tmp"
    tmp.mkdir()
    home = path / "home"
    home.mkdir()
    report = {"commands": [], "links": {}, "sdk": [], "passed": False}

    def save():
        (path / "result.json").write_text(json.dumps(report, indent=2))

    # Minimal source projection. Neither the CUDA-Q host SDK headers nor the
    # Python adapters nor the SDK-specific Aether modules are available here.
    for folder in [
        "src_aether/core",
        "jxz/src",
        "stdlib",
        "tools/quantum",
        "tools/device",
        "runtime/device",
        "runtime/llvm",
        "runtime/compute",
        "runtime/metal",
        "runtime/vulkan",
        "tests/regressions/devbus",
        "tests/regressions/vqpu",
        "examples/vqpu",
    ]:
        for f in (ROOT / folder).rglob("*"):
            if not f.is_file() or f.suffix not in (".aeth", ".h", ".c", ".m", ".comp", ".ath"):
                continue
            if f.name.startswith("quantum_cudaq") or "quake" in f.name:
                continue
            dest = source / f.relative_to(ROOT)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(f, dest)
    for file in [
        "scripts/build_selfhost.py",
        "scripts/build_qisa.sh",
        "scripts/device.py",
        "scripts/build_vulkan.py",
        "tests/device_service.py",
        "tests/device_support.py",
        "tests/vqpu.py",
        "examples/quantum/ghz1024.aeth",
    ]:
        dest = source / file
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / file, dest)
    env = dict(
        PATH=os.pathsep.join([str(tools), "/usr/bin", "/bin", "/usr/sbin", "/sbin"]),
        TMPDIR=str(tmp),
        HOME=str(home),
        XDG_CACHE_HOME=str(path / "cache"),
        PYTHONNOUSERSITE="1",
        PYTHONDONTWRITEBYTECODE="1",
        CLANG_MODULE_CACHE_PATH=str(path / "modules"),
        AETHER_SYSROOT=str(source),
        AETHER_BACKEND="llvm",
        LC_ALL="C",
    )
    if sys.platform != "darwin" and not Path("/usr/bin/clang").exists():
        clang = shutil.which(os.environ.get("CC", "clang"))
        if clang:
            env["PATH"] += os.pathsep + str(Path(clang).resolve().parent)

    def run(*args, expect=0, extra=None):
        cmd = list(map(str, args))
        start = time.monotonic()
        r = subprocess.run(
            cmd, cwd=source, env={**env, **(extra or {})}, capture_output=True, text=True, timeout=300
        )
        report["commands"].append(
            dict(
                cmd=cmd,
                status=r.returncode,
                stdout=r.stdout,
                stderr=r.stderr[-2500:],
                elapsed=time.monotonic() - start,
            )
        )
        save()
        if r.returncode != expect:
            raise AssertionError((cmd, r.returncode, r.stdout[-600:], r.stderr[-1100:]))
        return r.stdout

    seed = tools / "aethc"
    shutil.copy2(args.seed.resolve(), seed)
    native = tools / "aethc-native"
    run(
        sys.executable,
        "-I",
        "scripts/build_selfhost.py",
        "--seed",
        seed,
        "--work-dir",
        path / "boot",
        "--output",
        native,
        "--backend",
        "llvm",
    )
    report["bootstrap"] = json.loads((path / "boot/regular-bootstrap.json").read_bytes())["fixed_point"]
    print("PASS self-hosted stage1/stage2 C and LLVM fixed points", flush=True)
    run("sh", "scripts/build_qisa.sh", tools, extra={"AETHC": str(native)})

    def build(src, name, backend):
        run(native, "build", src, "--sysroot", source, "--backend", backend, "-O2", "-o", tools / name)

    build("jxz/src/main.aeth", "jxz", "llvm")
    build("tools/quantum/qresume.aeth", "qresume-c", "c")
    build("examples/quantum/ghz1024.aeth", "ghz1024", "llvm")
    assert "X_odd=0" in run(tools / "ghz1024")
    run(
        sys.executable,
        "-B",
        "tests/vqpu.py",
        "--compiler",
        native,
        "--work-dir",
        path / "core",
        "--only",
        "snapshot",
        "--backends",
        "llvm",
        "--no-sanitize",
    )
    image = path / "tp.aqi"
    listing = run(tools / "jxz", "qisa", "build", "examples/vqpu/teleport.aeth", image, "1.325", "-0.812")
    assert listing == run(tools / "qisac", "dump", image)
    assert "live=0" in run(tools / "jxz", "qisa", "run", image, "731")
    assert "shots=64" in run(tools / "jxz", "qisa", "sample", "blocks", image, "64", "731", "3")
    resume = tools / "qresume"
    initial = sha(resume)
    for exe in tools.iterdir():
        if not exe.is_file():
            continue
        text = run("otool", "-L", exe) if sys.platform == "darwin" else run("ldd", exe)
        links = "\n".join(text.splitlines()[1:] if sys.platform == "darwin" else text.splitlines())
        assert not re.search(
            r"cudaq|libcuda\b|libcuquantum|libpython|nvqir|qiskit|libstim|pennylane", links, re.I
        ), links
        report["links"][exe.name] = links

    def normalized(text):
        return "\n".join(
            re.sub(r" epoch=[0-9]+", "", l) for l in text.splitlines() if not l.startswith("compared=")
        )

    for boundary in (1, 2):
        checkpoint = path / f"reference-{boundary}.aqs"
        saved = run(resume, "save", image, checkpoint, boundary)
        answer = run(tools / "qresume-c", "resume", image, checkpoint)
        assert normalized(saved) == normalized(answer) and "epoch=2" in answer
        truncated = path / "truncated.aqs"
        truncated.write_bytes(checkpoint.read_bytes()[:-1])
        assert "status=24" in run(resume, "resume", image, truncated, expect=24)
    print("PASS no SDK, linked dependencies, C/LLVM AQS1 restart on both sides of measurement", flush=True)
    if args.cudaq:
        # Only this temporary visibility directory contains installed plugin
        # links. No alteration of the original SDK, bridge or user install.
        cc = os.environ.get("CC", "clang")
        broker = path / "aq-broker"
        run(cc, "-O2", ROOT / "runtime/cudaq/broker.c", "-ldl", "-lm", "-o", broker)
        for i, dylib in enumerate(args.cudaq):
            original = dylib.resolve(strict=True)
            cp = path / f"with-{i}.aqs"
            with tempfile.TemporaryDirectory(prefix="mounted-", dir=path) as mount:
                plug = Path(mount) / original.name
                plug.symlink_to(original)
                result = run(resume, "save", image, cp, 2, broker, plug)
                assert "compared=1" in result
            assert not plug.exists()
            assert sha(resume) == initial and sha(cp) == sha(path / "reference-2.aqs")
            assert "status=40" in run(resume, "save", image, path / "unused.aqs", 1, broker, plug, expect=40)
            assert not (path / "unused.aqs").exists()
            restarted = run(resume, "resume", image, cp)
            assert normalized(restarted) == normalized(result)
            report["sdk"].append(dict(sha256=sha(original), reply=result.splitlines()[0]))
        print("PASS removal and unchanged checkpoint across", len(args.cudaq), "providers", flush=True)
    if args.device:
        # The hardware provider is a general Metal/Vulkan provider only.
        # It is not a quantum plugin.
        if args.device == "vulkan":
            glslc = shutil.which("glslc")
            if glslc:
                env["PATH"] += os.pathsep + str(Path(glslc).parent)
        run(
            sys.executable,
            "-B",
            "tests/device_service.py",
            "--compiler",
            native,
            "--device",
            args.device,
            "--work-dir",
            path / "resident",
            "--backends",
            "llvm",
            *(["--provider", args.provider.resolve()] if args.provider else []),
        )
        print("PASS device service without quantum SDK", args.device, flush=True)
    report.update(passed=True, core=initial, image=sha(image), checkpoint=sha(path / "reference-2.aqs"))
    save()
    print("qresume", initial)


if __name__ == "__main__":
    main()
