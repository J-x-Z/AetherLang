"""Run graphics source regressions or validate a built graphics SDK in isolation."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from sdk_manifest import verify_sdk

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parents[1]
PY = [sys.executable, "-B"]
LIB = "libaether_graphics." + ("dylib" if sys.platform == "darwin" else "so")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", help="Self-hosted Aether compiler for source tests")
    parser.add_argument("--devicec", help="Self-hosted device compiler for source tests")
    parser.add_argument("--work-dir", type=Path, required=True, help="New or empty output directory")
    parser.add_argument("--sdk", type=Path, help="Graphics SDK root. Omit both compilers for a package smoke test.")
    parser.add_argument("--hardware", choices=["none", "metal", "vulkan", "both"], default="none")
    parser.add_argument("--rotation", action="store_true", help="Also run the long Metal rotation test from source")
    args = parser.parse_args()
    if bool(args.compiler) != bool(args.devicec) or not (args.compiler or args.sdk):
        parser.error("pass --compiler and --devicec together, or --sdk alone")
    if args.rotation and not args.compiler:
        parser.error("--rotation requires --compiler and --devicec")
    out = args.work_dir.resolve()
    sdk = args.sdk.resolve() if args.sdk else None
    if sdk and out.is_relative_to(sdk):
        parser.error("keep the work directory outside the SDK")
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        parser.error("use a new or empty work directory")
    tmp = out / "tmp"
    tmp.mkdir()
    env = dict(os.environ, TMPDIR=str(tmp), PYTHONDONTWRITEBYTECODE="1",
               CLANG_MODULE_CACHE_PATH=str(tmp/"clang"), SWIFT_MODULE_CACHE_PATH=str(tmp/"swift"))
    env.pop("PYTHONOPTIMIZE", None)
    start = time.monotonic()
    report = dict(status="running", sdk=str(sdk) if sdk else None, hardware=args.hardware,
                  rotation=args.rotation, checks=[])

    def record(name, status, **detail):
        report["checks"].append(dict(name=name, status=status, **detail))
        report["seconds"] = time.monotonic()-start
        if status == "failed":
            report["status"] = "failed"
        (out / "check.json").write_text(json.dumps(report, indent=2)+"\n")
        print(status, name, detail.get("reason", ""), flush=True)

    def run(name, *command, verify=None):
        argv = list(map(str, command))
        log = out / (name+".log")
        before = time.monotonic()
        try:
            proc = subprocess.run(argv, cwd=ROOT, env=env, text=True, capture_output=True)
            log.write_text(proc.stdout + proc.stderr, encoding="utf-8")
            proc.check_returncode()
            if verify and not verify(json.loads(proc.stdout)):
                raise ValueError("unexpected result")
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            record(name, "failed", argv=argv, seconds=time.monotonic()-before, log=log.name, reason=str(error))
            raise SystemExit(f"{name} failed, see {log}") from error
        record(name, "passed", argv=argv, seconds=time.monotonic()-before, log=log.name)

    def test(name, *flags):
        run(name, *PY, TESTS / (name+".py"), "--work-dir", out/name, *flags)

    def image(name, package, cases):
        run(name, *PY, TESTS/"image.py", package/"lib"/LIB, "--cases", cases,
            verify=lambda data: data["cases"] == cases and data["words"] > 0)
        run(name+"-policy", *PY, TESTS/"policy.py", package/"lib"/LIB)

    def manifest(package, hardware):
        try:
            kit = verify_sdk(package, hardware)
        except (OSError, ValueError, KeyError, TypeError) as error:
            record("sdk-manifest", "failed", reason=str(error))
            raise SystemExit(str(error)) from error
        record("sdk-manifest", "passed", verified=len(kit["files"]), devices=kit["devices"])

    if sdk:
        manifest(sdk, args.hardware)

    source = []
    if args.compiler:
        compiler, devicec = [Path(shutil.which(v) or v).resolve() for v in (args.compiler, args.devicec)]
        source = ["--compiler", compiler, "--devicec", devicec]
        for name in ("core", "graph", "pool", "commands", "cli"):
            test(name, *(source[:2] if name == "pool" else source))
        test("equiv", *source[:2])
        test("transfer", *(source if args.hardware in ("metal","both") else source[:2]))
        for backend in ("c", "llvm"):
            package = out / ("sdk-"+backend)
            hardware = args.hardware if backend == "llvm" and not sdk else "none"
            run("build-"+backend, *PY, ROOT/"scripts/build_graphics.py", *source, "--out", package,
                "--backend", backend, "--opt", 2, "--hardware", hardware)
            manifest(package, hardware)
            image("image-"+backend, package, 136)
        if not sdk:
            sdk = out/"sdk-llvm"
    else:
        record("source", "skipped", reason="SDK-only smoke test")

    if args.sdk:
        run("sdk-devicec", sdk/"bin/devicec", "core", sdk/"kernels/gfx_image.aeth", out/"map.aeth",
            verify=lambda data: data["target"] == 5 and data["buffers"] == 4)
        run("sdk-plan", sdk/"bin/aether-graphics", "plan", "--width", 64, "--height", 32,
            "--ops", 73, "--mode", "fused", "--json",
            verify=lambda data: data["steps"] == 1 and data["bytes"] == 0 and data["passes"] == 3)
        image("sdk-image", sdk, 136)
        for name in ("graph", "commands"):
            binary = out/("sdk-"+name)
            run("link-"+name, os.getenv("CC", "clang"), "-std=c11", "-I", sdk/"include",
                TESTS/(name+".c"), sdk/"lib/libaether_graphics.a", "-o", binary)
            run("sdk-"+name, binary)

    for target, ext in (("metal", "metal"), ("vulkan", "spv")):
        if args.hardware not in (target, "both"):
            record(target, "skipped", reason="hardware test not selected")
            continue
        if source:
            test(target, *source)
            if target == "metal":
                test("swift", *source)
        else:
            record(target+"-source", "skipped", reason="testing packaged backend")
        if target == "vulkan":
            test("replay", "--sdk", sdk)
        if target == "metal":
            test("present", "--sdk", sdk)
        kernels = sdk/"kernels"
        run("gpu-image-"+target, *PY, TESTS/"gpu_image.py", sdk/"lib"/LIB, target,
            kernels/("gfx_image."+ext), "--tile", kernels/("gfx_tile."+ext),
            "--cases", 136)
    if args.rotation:
        test("rotation", *source)
    else:
        record("rotation", "skipped", reason="enable separately with --rotation")
    if args.hardware in ("metal","both"):
        test("hosts", "--sdk", sdk)
    report["status"] = "passed"
    record("complete", "passed")
    print(out / "check.json")


if __name__ == "__main__":
    main()
