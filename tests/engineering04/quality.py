#!/usr/bin/env python3
"""Focused compiler and runtime quality gate. See docs/QUALITY04.md."""

import argparse
import collections
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import traceback

from measure import ROOT, checksum, sample
from quality_data import arithmetic, channel, fp64_payload, frontend, models, quantum
from quality_failure import observe, reduce_case, retain

sys.path.insert(0, str(ROOT / "tests"))
from ir_toolchain import emitted_source_compiler

FIX = ROOT / "tests/regressions"
ASAN = ["-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-fno-omit-frame-pointer"]


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def tool(name):
    path = shutil.which(name)
    if not path and sys.platform == "darwin":
        probe = subprocess.run(["xcrun", "--find", name], capture_output=True, text=True)
        if probe.returncode == 0:
            path = probe.stdout.strip()
    return path


def sources():
    files = [*ROOT.glob("src_aether/core/*.aeth"), *ROOT.glob("stdlib/*.aeth"),
             *FIX.glob("quality04/*.aeth"), *ROOT.glob("tests/engineering04/quality*.py"),
             ROOT / "runtime/tasks/platform.c"]
    h = hashlib.sha256()
    for path in sorted(files):
        h.update(f"{path.relative_to(ROOT)}\t{checksum(path)}\n".encode())
    return h.hexdigest()


class Quality:
    def __init__(self, args):
        self.args = args
        args.work_dir.mkdir(parents=True, exist_ok=True)
        self.work = Path(tempfile.mkdtemp(prefix="quality04-", dir=args.work_dir.resolve()))
        self.env = dict(os.environ, ASAN_OPTIONS="halt_on_error=1:exitcode=86",
                        UBSAN_OPTIONS="halt_on_error=1:exitcode=87", TSAN_OPTIONS="halt_on_error=1:exitcode=88")
        self.search = ["--sysroot", args.sysroot.resolve()]
        if args.sysroot.resolve() != ROOT:
            self.search[:0] = ["-I", ROOT / "stdlib"]
        self.compilers = {"seed": args.seed_compiler.resolve(), "native": args.compiler.resolve()}
        self.binaries = {}
        self.profdata, self.cov = tool("llvm-profdata"), tool("llvm-cov")
        self.opt = args.opt or tool("opt")
        if not self.opt and os.environ.get("LLVM_SYS_211_PREFIX"):
            opt = Path(os.environ["LLVM_SYS_211_PREFIX"]) / "bin/opt"
            if opt.is_file():
                self.opt = str(opt)
        self.info = dict(work=str(self.work), root=str(ROOT), revision=args.revision, sources=sources(),
                         system=platform.platform(), machine=platform.machine(), python=sys.version.split()[0],
                         seed=args.seed, rounds=args.rounds, tools={}, commands=[], corpus=[], failures=[],
                         stages={}, coverage={}, performance={}, blocked=[])
        self.report = args.report or self.work / "report.json"
        self.report.parent.mkdir(parents=True, exist_ok=True)
        print(f"Quality artifacts {self.work}", flush=True)

    def profile(self, name):
        path = self.work / "profiles" / name
        path.mkdir(parents=True, exist_ok=True)
        return dict(self.env, LLVM_PROFILE_FILE=str(path / "%m.profraw"))

    def command(self, tag, args, env=None, timeout=90):
        out, meta = sample(args, cwd=self.work, env=env or self.env, timeout=timeout)
        self.info["commands"].append(dict(tag=tag, argv=list(map(str, args)), **meta))
        return out

    def write(self):
        self.info["cases"] = dict(collections.Counter(row["domain"] for row in self.info["corpus"]))
        self.info["totals"] = dict(collections.Counter(row["status"] for row in self.info["stages"].values()))
        self.info["failure_count"] = len(self.info["failures"])
        data = json.dumps(self.info, indent=2, ensure_ascii=False) + "\n"
        self.report.write_text(data)
        (self.work / "report.json").write_text(data)

    def stage(self, name, run):
        before = len(self.info["failures"])
        record = {}
        try:
            available = run()
            record["status"] = "failed" if len(self.info["failures"]) != before else "passed"
            if available is False:
                record["status"] = "blocked"
        except Exception as error:
            record = dict(status="failed", error=str(error), traceback=traceback.format_exc())
        self.info["stages"][name] = record
        self.write()
        print(name, record["status"], record.get("error", "")[:300], flush=True)

    def instrument(self, label, source, extra=()):
        cfile, binary = self.work / (label + ".c"), self.work / label
        self.command(label + "/emit", [self.compilers["native"], "build", source, *self.search,
                                       "--emit-c", "-g", "-o", cfile])
        flags = ["-fprofile-instr-generate", "-fcoverage-mapping"] if self.profdata and self.cov else []
        if flags and extra:
            flags.append("-fprofile-update=atomic")
        self.command(label + "/build", [self.args.cc, "-std=c11", "-O0", *ASAN, *flags, cfile,
                                        *extra, "-lm", "-o", binary])
        self.binaries[label] = binary
        return binary

    def compiler(self):
        tools = {**self.compilers, "cc": self.args.cc, "profdata": self.profdata, "cov": self.cov,
                 "opt": self.opt}
        if self.args.reference_compiler:
            tools["reference"] = self.args.reference_compiler.resolve()
        for label, path in tools.items():
            if path:
                raw = self.command("version/" + label, [path, "--version"])
                self.info["tools"][label] = dict(path=str(path), version=raw.decode(errors="replace").strip()[:300],
                                                  sha256=checksum(shutil.which(str(path)) or path))
        if not self.profdata or not self.cov:
            self.info["blocked"].append("Clang source coverage tools unavailable")
        if not self.opt:
            self.info["blocked"].append("LLVM opt verifier unavailable, IR still compiled and executed")
        self.compilers["instrumented"] = self.instrument("compiler", ROOT / "src_aether/core/aethc.aeth")
        require(reduce_case(b"012x345y67", lambda b: b"x" in b and b"y" in b)[::2] == (b"xy", True),
                "reducer self-check failed")

    def case(self, domain, name, data, plans, expect, profile, output=None):
        path = self.work / "corpus" / domain / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        env = self.profile(profile)
        observations, results = zip(*(observe(cmd, path, env) for cmd in plans))
        statuses = [r["status"] for r in observations]
        codes = [r["code"] for r in observations]
        reason = None
        if any(s != "accepted" and not s.startswith("rejected") for s in statuses):
            reason = "process"
        elif len(set(codes)) > 1:
            reason = "differential"
        elif expect is not None and codes[0] != int(not expect):
            reason = "oracle"
        elif output is not None and results[0] != output:
            reason = "stdout"
        entry = dict(domain=domain, name=name, input_sha256=checksum(path), size=len(data),
                     expected=expect, observed=statuses, failure=reason)
        if output is not None:
            entry["expected_sha256"] = hashlib.sha256(output).hexdigest()
        self.info["corpus"].append(entry)
        if reason:
            folder = self.work / "failures" / domain / name
            failure = retain(folder, path, plans, observations, reason, env,
                             shrink=reason in ("process", "differential"))
            self.info["failures"].append(failure)
            self.write()
            print("Retained", domain, name, statuses, failure["replay"], flush=True)

    def front(self):
        plans = [[self.compilers[name], "check", "@input", *self.search]
                 for name in ("seed", "native", "instrumented")]
        self.info["frontends"] = [list(map(str, p)) for p in plans]
        for name, data, expected in frontend(ROOT, self.args.seed, self.args.rounds):
            self.case("frontend", name, data, plans, expected, "compiler")

    def ir(self):
        data, expected = arithmetic(self.args.seed, self.args.rounds * 8)
        source = self.work / "reference.aeth"
        source.write_bytes(data)
        (self.work / "reference.stdout").write_bytes(expected)
        results = self.info["arithmetic"] = dict(input=checksum(source), inputs=self.args.rounds * 8,
                                                expected=hashlib.sha256(expected).hexdigest(), outputs={})
        for backend, suffix in [("c", "c"), ("llvm", "ll")]:
            for name in ("seed", "native", "instrumented"):
                compiler = self.compilers[name]
                tag = f"{name}-{backend}"
                generated = self.work / f"{tag}.{suffix}"
                self.command(tag + "/emit", [compiler, "build", source, *self.search, "--backend", backend,
                                             "--emit-" + backend, "-O0", "-o", generated], self.profile("compiler"))
                results["outputs"][tag] = {"source": checksum(generated)}
                if name == "instrumented":
                    require(generated.read_bytes() == (self.work / f"native-{backend}.{suffix}").read_bytes(),
                            f"sanitizer compiler changed {backend} output")
                    continue
                if backend == "llvm" and self.opt:
                    self.command(tag + "/verify", [self.opt, "-passes=verify", "-disable-output", generated])
                    invalid, changes = re.subn(rb"(?m)^  ret i32 [^\n]+", b"  ret i64 0", generated.read_bytes(), count=1)
                    require(changes == 1, f"missing integer return in {tag}")
                    self.case("ir", tag + "-bad-return.ll", invalid,
                              [[self.opt, "-passes=verify", "-disable-output", "@input"]], False, "ir")
                exe = self.work / tag
                reader = emitted_source_compiler(backend, self.args.cc)
                flags = ["-O1", *ASAN] if backend == "c" else ["-O2"]
                self.command(tag + "/link", [*reader, *flags, generated, "-lm", "-o", exe])
                out = self.command(tag + "/execute", [exe])
                (self.work / (tag + ".stdout")).write_bytes(out)
                results["outputs"][tag]["result"] = hashlib.sha256(out).hexdigest()
                require(out == expected, f"incorrect generated program result for {tag}")

    def codecs(self):
        exe = self.instrument("decoder", FIX / "quality04/decode.aeth")
        for name, mode, data, expected in models(self.args.seed, self.args.rounds):
            self.case("anm1", name + ".anm", data, [[exe, mode, "@input"]], expected, "decoder",
                      fp64_payload(data) if expected else None)
        for name, data, expected in quantum(self.args.seed, self.args.rounds):
            self.case("qisa", name + ".aqi", data, [[exe, "quantum", "@input"]], expected, "decoder")
        for name, data, expected in channel(self.args.seed, self.args.rounds):
            self.case("channel", name + ".bin", data, [[exe, "channel", "@input"]], True, "decoder", expected)

    def runtime(self):
        for label, source, extra in [
            ("queue", "tasks04/queue.aeth", []),
            ("workers", "quality04/workers.aeth", [ROOT / "runtime/tasks/platform.c", "-pthread"]),
        ]:
            binary = self.instrument(label, FIX / source, extra)
            self.command(label + "/run", [binary], self.profile(label))

    def thread(self):
        out = self.work / "workers-tsan"
        compiler = self.args.cc
        command = [compiler, "-std=c11", "-O1", "-gline-tables-only", "-fsanitize=thread",
                   "-fno-omit-frame-pointer", self.work / "workers.c", ROOT / "runtime/tasks/platform.c",
                   "-pthread", "-lm", "-o", out]
        try:
            self.command("tsan/build", command)
            self.command("tsan/run", [out], timeout=20)
        except RuntimeError as error:
            if re.search(r"unsupported argument .thread.|cannot find .*tsan|unexpected memory mapping|"
                         r"unable to find library .*tsan|not supported on this platform", str(error), re.I):
                self.info["blocked"].append("ThreadSanitizer unavailable: " + str(error)[:900])
                return False
            raise
        self.info["thread"] = dict(workers=2, submitted=1024, succeeded=896, cancelled=128, released=1024)

    def coverage(self):
        if not self.profdata or not self.cov:
            return False
        targets = {"compiler": ["boot_lex", "boot_parse", "boot_check", "boot_emit", "boot_emit_llvm"],
                   "decoder": ["anm_decode", "qisa_load", "qisa_verify", "channel_receive"],
                   "queue": ["task_cancel", "task_device_lost"],
                   "workers": ["at_launch", "aether_task_worker", "task_finish"]}
        for label, names in targets.items():
            binary = self.binaries[label]
            folder = self.work / "profiles" / label
            raw = sorted(folder.glob("*.profraw"))
            require(raw, f"no raw profiles for {label}")
            profile = folder / "merged.profdata"
            self.command(label + "/merge", [self.profdata, "merge", "-sparse", *raw, "-o", profile])
            blob = self.command(label + "/summary", [self.cov, "export", "-summary-only", binary,
                                                     "-instr-profile", profile])
            (folder / "coverage.json").write_bytes(blob)
            data = json.loads(blob)["data"][0]
            functions = self.command(label + "/counts", [self.profdata, "show", "--all-functions",
                                                          "--counts", profile]).decode()
            counts = collections.Counter()
            for func, number in re.findall(r"^  (.+):\n\s*Hash:.*\n\s*Counters:.*\n\s*Function count: (\d+)", functions, re.M):
                short = func.split(":")[-1].rsplit("__", 1)[-1]
                if short in names:
                    counts[short] += int(number)
            self.info["coverage"][label] = dict(
                unit="Physical generated C, including #line directives, and linked host C",
                summary=data["totals"], files={item["filename"]: item["summary"] for item in data["files"]},
                calls={name: counts[name] for name in names})
            require(all(counts[name] for name in names), f"missing {label} entry coverage: {counts}")

    def performance(self):
        data, _ = arithmetic(self.args.seed, 2048)
        source = self.work / "timed.aeth"
        source.write_bytes(data)
        compilers = [("candidate", self.compilers["native"])]
        if self.args.reference_compiler:
            compilers.append(("reference", self.args.reference_compiler.resolve()))
        metrics = self.info["performance"]
        metrics.update(input=checksum(source), input_bytes=len(data), limit=self.args.max_slowdown)
        regressions = []
        for lane in ("check", "emit-llvm"):
            samples = {name: [] for name, _ in compilers}
            for i in range(6):
                for name, compiler in (compilers if i % 2 == 0 else list(reversed(compilers))):
                    cmd = [compiler, "check" if lane == "check" else "build", source, *self.search]
                    if lane != "check":
                        cmd += ["-O0", "--emit-llvm", "-o", self.work / "timed.ll"]
                    self.command(f"performance/{lane}/{name}", cmd)
                    if i:
                        samples[name].append(self.info["commands"][-1]["ms"])
            medians = {name: statistics.median(values) for name, values in samples.items()}
            row = metrics[lane] = dict(wall_ms=samples, median_ms=medians)
            if "reference" in medians:
                ratio = medians["candidate"] / medians["reference"]
                row["ratio"] = ratio
                if self.args.max_slowdown and ratio > self.args.max_slowdown:
                    regressions.append(lane)
        require(not regressions, f"timing threshold exceeded for {regressions}")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler", type=Path, required=True, help="Self-hosted compiler from the source under test")
    p.add_argument("--seed-compiler", type=Path, required=True)
    p.add_argument("--sysroot", type=Path, default=ROOT)
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--report", type=Path)
    p.add_argument("--revision", help="Revision label for an exported source tree")
    p.add_argument("--rounds", type=int, default=32)
    p.add_argument("--seed", type=int, default=20261226)
    p.add_argument("--cc", default=os.environ.get("CC", "clang"))
    p.add_argument("--opt", help="LLVM verifier compatible with the emitted IR")
    p.add_argument("--reference-compiler", type=Path)
    p.add_argument("--max-slowdown", type=float, help="Maximum candidate/reference median wall-time ratio")
    args = p.parse_args()
    if not 1 <= args.rounds <= 1024:
        p.error("--rounds must be between 1 and 1024")
    if args.max_slowdown is not None and (not args.reference_compiler or
                                         not math.isfinite(args.max_slowdown) or args.max_slowdown <= 0):
        p.error("--max-slowdown needs a positive finite ratio and --reference-compiler")
    gate = Quality(args)
    for stage in ("compiler", "front", "ir", "codecs", "runtime", "thread", "coverage", "performance"):
        gate.stage(stage, getattr(gate, stage))
    print(json.dumps({key: gate.info[key] for key in ("totals", "cases", "failure_count", "blocked")}))
    return int(bool(gate.info["totals"].get("failed")))


if __name__ == "__main__":
    raise SystemExit(main())
