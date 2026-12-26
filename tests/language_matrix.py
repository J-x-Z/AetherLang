"""Shared two-driver C/LLVM execution and diagnostic matrix for language checks."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

REPO = Path(__file__).resolve().parents[1]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def options(description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--seed", type=Path, required=True)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--sanitize", action="store_true")
    parser.add_argument("--cc", default=os.environ.get("CC", "clang"))
    return parser.parse_args()


class Matrix:
    def __init__(self, args):
        self.work = args.work_dir.resolve()
        self.work.mkdir(parents=True, exist_ok=True)
        self.drivers = {"seed": args.seed.resolve(), "native": args.compiler.resolve()}
        self.cc = args.cc
        self.sanitize = args.sanitize
        self.modules = {}
        self.env = dict(os.environ, TMPDIR=str(self.work), UBSAN_OPTIONS="halt_on_error=1",
                        ASAN_OPTIONS="detect_stack_use_after_return=1")
        self.report = dict(commands=[], files={}, compilers={str(p): digest(p) for p in self.drivers.values()})

    def run(self, stage, cmd, expected=0, output=None):
        args = list(map(str, cmd))
        start = time.monotonic()
        result = subprocess.run(args, capture_output=True, text=True, timeout=120, env=self.env)
        self.report["commands"].append(dict(stage=stage, cmd=args, exit=result.returncode,
                                            expected=expected, elapsed=round(time.monotonic()-start, 4),
                                            stdout=result.stdout, stderr=result.stderr))
        if result.returncode != expected:
            raise RuntimeError(f"{args} returned {result.returncode}\n{result.stderr[:800]}")
        if output is not None and (result.stdout != output or result.stderr):
            pos = next((i for i,(a,b) in enumerate(zip(output,result.stdout)) if a!=b),
                       min(len(output),len(result.stdout)))
            raise RuntimeError(f"{args} output mismatch at {pos}\n{result.stderr[:800]}")
        return result

    def flags(self, path):
        flags = [path, "--sysroot", REPO]
        for name, source in self.modules.get(path, {}).items():
            self.report["files"][str(source)] = digest(source)
            flags.extend(["--module", f"{name}={source}"])
        return flags

    def positive(self, path, expected):
        print(f"Run {path.name}", flush=True)
        self.report["files"][str(path)] = digest(path)
        for name, driver in self.drivers.items():
            flags = self.flags(path)
            self.run("check", [driver, "check", *flags])
            for backend, suffix in (("c", "c"), ("llvm", "ll")):
                stem = f"{path.stem}-{name}-{backend}"
                cmd = [driver, "build", *flags, "--backend", backend]
                unit = self.work / f"{stem}.{suffix}"
                self.run("emit", [*cmd, "-O0", "--emit-"+backend, "-o", unit])
                if not unit.stat().st_size:
                    raise ValueError(f"empty output {unit}")
                for level in (0, 2):
                    binary = self.work / f"{stem}-O{level}"
                    self.run("build", [*cmd, f"-O{level}", "-o", binary])
                    self.run("run", [binary], output=expected)
                if self.sanitize:
                    binary = self.work / f"{stem}-san"
                    self.run("san.build", [self.cc, "-O1", "-g", "-fsanitize=address,undefined",
                                            "-fno-sanitize-recover=all", "-fno-omit-frame-pointer",
                                            unit, "-lm", "-o", binary])
                    self.run("san.run", [binary], output=expected)

    def negative(self, path, seed, native, message):
        self.report["files"][str(path)] = digest(path)
        for name, driver in self.drivers.items():
            flags = [*self.flags(path), "--error-format", "json"]
            out = self.work / f"rejected-{name}"
            marker = b"previous artifact\n"
            for stage in ("check", "c", "llvm"):
                if stage == "check":
                    cmd = [driver, "check", *flags]
                else:
                    out.write_bytes(marker)
                    cmd = [driver, "build", *flags, "--emit-"+stage, "-o", out]
                result = self.run("reject."+stage, cmd, expected=1)
                diagnostic = json.loads(result.stderr)
                code = seed if name == "seed" else native
                if diagnostic.get("code") != code or message not in diagnostic["message"]:
                    raise RuntimeError(f"{name} {path.name} expected {code} {message}, got {diagnostic}")
                if not diagnostic.get("location", {}).get("line"):
                    raise RuntimeError(f"missing diagnostic location for {path}")
                if stage != "check" and out.read_bytes() != marker:
                    raise RuntimeError(f"failed emission changed the old artifact for {path}")

    def execute(self, positives, negatives, **metadata):
        try:
            self.report.update(positive_sources=len(positives), negative_sources=len(negatives), **metadata)
            for tool in [*self.drivers.values(), self.cc]:
                self.run("version", [tool, "--version"])
            for p, output in positives:
                self.positive(p, output)
            print(f"Check {len(negatives)} rejections and artifact preservation", flush=True)
            for source in negatives:
                self.negative(*source)
            self.report["passed"] = True
        finally:
            self.report["counts"] = dict(Counter(c["stage"] for c in self.report["commands"]))
            (self.work / "results.json").write_text(json.dumps(self.report, indent=2)+"\n")
        print(f"{len(self.report['commands'])} language commands passed")
