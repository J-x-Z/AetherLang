#!/usr/bin/env python3
"""Compare host optimization passes on public MLP inference and FP64 tensor updates."""

import argparse
import array
from bisect import bisect_right
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import re
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile

from measure import ROOT, checksum, sample

sys.path.insert(0, str(ROOT / "tests"))
from ir_toolchain import emitted_source_compiler

C_FP = (ROOT / "stdlib/native_cc.flags").read_text().split()
BASE = ["-O2", *C_FP, "-fvectorize", "-fslp-vectorize"]
VARIANTS = {
    "base": BASE,
    "scalar": BASE[:-2] + ["-fno-vectorize", "-fno-slp-vectorize"],
    "strict": ["-O2", *C_FP, "-ffp-model=strict"],
    "lto": BASE + ["-flto=full"],
    "thin": BASE + ["-flto=thin"],
    "pgo": BASE,
    "llvm": ["-O2", "-fno-fast-math", "-ffp-contract=off"],
}
MODES = {"public": 0, "flat": 1, "reuse": 2, "single": 3, "cursor": 4, "into": 5}
WORKLOADS = {"tensor": tuple(MODES), "deploy": ("fp32", "int8")}
LEARN = ROOT / "examples/learning"


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def inputs(work, steps, seed):
    rng = random.Random(seed)
    n = 256 * 256
    x = [rng.uniform(-1, 1) for _ in range(n)]
    factor = [rng.uniform(.98, 1.0) for _ in range(n)]
    bias = [rng.uniform(-.01, .01) for _ in range(n)]
    # Negative zero, a product whose separate rounding changes the sum,
    # and the smallest positive subnormal exercise the actual inner loop.
    x[:3] = [-0., 1 + 2.**-27, 2.**-1074]
    factor[:3] = [1., 1 - 2.**-27, 1.]
    bias[:3] = [-0., -1., 0.]
    (work / "input.bin").write_bytes(array.array("d", x + factor + bias).tobytes())
    for step in range(1, steps + 1):
        x = [a*b+c for a, b, c in zip(x, factor, bias)]
        if step in (1, steps):
            raw = array.array("d", x).tobytes()
            if step == 1:
                require(raw[:24] == struct.pack("=3Q", 1 << 63, 0, 1), "unexpected host FP64 semantics")
            (work / f"expected-{step}.bin").write_bytes(raw)


def llvm_tool(name):
    path = shutil.which(name)
    if path is None and sys.platform == "darwin":
        path = subprocess.check_output(["xcrun", "--find", name], text=True).strip()
    require(path, f"missing LLVM tool {name}")
    return path


def ir_metrics(path):
    ir = path.read_text()
    def count(pattern):
        return len(re.findall(pattern, ir, re.M))
    return dict(bytes=path.stat().st_size, functions=count("^define "),
                memcpy=count(r"\bcall\b[^\n]+@llvm\.memcpy\."),
                memset=count(r"\bcall\b[^\n]+@llvm\.memset\."),
                allocator=count(r"\bcall\b[^\n]+@(?:malloc|calloc|realloc)\("),
                traps=count(r"\bcall\b[^\n]+@llvm\.trap\("),
                vector_products=count(r"\bfmul\s+<\d+ x (?:double|float)>"),
                vector_sums=count(r"\bfadd\s+<\d+ x (?:double|float)>"),
                relaxed=count(r"\b(?:fadd|fsub|fmul|fdiv|fcmp) (?:fast|reassoc|contract|nsz|nnan|ninf|afn|arcp)\b"),
                fused=count(r"\bcall\b[^\n]+@llvm\.(?:fma|fmuladd)\."),
                constrained=count(r"\bcall\b[^\n]+@llvm\.experimental\.constrained\.f"))


def marker_path(name):
    # debug_c.aeth emits simple C escapes. Older SDKs used three octal
    # digits. Decode in one pass so a literal backslash cannot start a
    # second escape, and leave unescaped Unicode code points intact.
    escapes = dict(zip('abtnvfr"\\?', '\a\b\t\n\v\f\r"\\?'))

    def decode(m):
        token = m[1]
        return escapes[token] if len(token) == 1 else chr(int(token, 8))

    return Path(re.sub(r'\\([abtnvfr"\\?]|[0-3][0-7]{2})', decode, name))


def source_instances(path):
    # Restrict specialization counts to explicitly generic source functions.
    # Exclude prototypes and distinguish same-spelled functions across modules.
    # Only physical newlines advance C line numbers. For example U+2028
    # is permitted in a file name and str.splitlines() would split it.
    lines = path.read_text().split("\n")
    instances = defaultdict(list)
    files = {}
    function = "preamble"
    source, line = None, 0
    events = []
    for i, text in enumerate(lines, 1):
        marker = re.match(r'^#line (\d+)(?: "(.*)")?', text)
        if marker:
            line = int(marker[1])
            if marker[2]:
                source = marker_path(marker[2])
            continue
        match = re.match(r"^static .*?\b(a\d+_f\d+__(\w+))\(", text)
        if match and not text.endswith(";"):
            function = match[2]
            if source and source.suffix == ".aeth" and source.is_file():
                if source not in files:
                    files[source] = source.read_text().split("\n")
                if 0 < line <= len(files[source]) and re.search(r"\bfn\s+\w+\s*<", files[source][line-1]):
                    instances[f"{source.name}:{line}:{function}"].append(match[1])
        if text.startswith("__builtin_memcpy("):
            events.append((i, function, "explicit_copies"))
        if text.startswith("if((uint64_t)") and text.endswith(")__builtin_trap();"):
            events.append((i, function, "array_guards"))
        line += 1
    return events, instances


def source_metadata(path, optimized):
    events, instances = source_instances(path)
    retained = set(re.findall(r"^define .*?@(a\d+_f\d+__\w+)\(", optimized.read_text(), re.M))
    generics = {key: dict(emitted=len(names), remaining_definitions=len(set(names) & retained))
                for key, names in sorted(instances.items()) if len(names) > 1}
    return events, generics


def observed_counts(events, coverage, functions, path):
    # Use only unambiguous region counts at the start of generated statements.
    # These are source-level observations, not retired instruction counts.
    files = [entry for entry in coverage["data"][0]["files"]
             if Path(entry["filename"]).resolve() == path]
    require(len(files) == 1, "expected one coverage entry for emitted C")
    segments = files[0]["segments"]
    starts = [(s[0], s[1]) for s in segments]
    counts = {"explicit_copies": Counter(), "array_guards": Counter()}
    for line, function, kind in events:
        index = bisect_right(starts, (line, 1)) - 1
        if index >= 0 and segments[index][3] and not segments[index][5]:
            counts[kind][function] += segments[index][2]
    calls = Counter()
    for name, count in re.findall(r"^  (.+):\n\s*Hash:.*\n\s*Counters:.*\n\s*Function count: (\d+)", functions, re.M):
        calls[name.split(":")[-1].rsplit("__", 1)[-1]] += int(count)
    selected = ["alloc_bytes", "alloc_zeroed", "tensor_zeros", "tensor_free", "binary",
                "tensor_broadcast_advance", "matches_linear_span", "tensor_mul_add_into", "nn_infer", "nn_infer_mode", "score32", "score8"]
    return dict(calls={name: calls[name] for name in selected if name in calls},
                hottest=dict(calls.most_common(10)),
                **{key: dict(total=sum(group.values()), functions=dict(group.most_common(8)))
                   for key, group in counts.items()})


class Experiment:
    def __init__(self, args):
        self.args = args
        args.work_dir.mkdir(parents=True, exist_ok=True)
        self.w = Path(tempfile.mkdtemp(prefix="profile04-", dir=args.work_dir.resolve()))
        self.report = args.report or self.w / "report.json"
        self.report.parent.mkdir(parents=True, exist_ok=True)
        self.compiler = args.compiler.resolve()
        self.sysroot = ["--sysroot", args.sysroot.resolve()]
        if args.sysroot.resolve() != ROOT:
            self.sysroot[:0] = ["-I", ROOT / "stdlib"]
        if "pgo" in args.variants:
            self.cov = llvm_tool("llvm-cov")
            self.profdata = llvm_tool("llvm-profdata")
        self.cc = args.cc
        self.data = dict(work=str(self.w), system=platform.platform(), machine=platform.machine(),
                         revision=args.revision, compiler=checksum(self.compiler), source_root=str(ROOT),
                         tensor_source=checksum(ROOT / "stdlib/tensor.aeth"),
                         inference_source=checksum(ROOT / "stdlib/nn_infer.aeth"),
                         deploy_source=checksum(LEARN / "deploy.aeth"),
                         steps=args.steps, repeats=args.repeats, samples=args.samples,
                         commands=[], builds={}, profile={}, ir={}, timing={}, output={}, status="running")
        self.exe = {}
        print(self.w, flush=True)

    def save(self):
        data = json.dumps(self.data, indent=2) + "\n"
        self.report.write_text(data)
        if self.report != self.w / "report.json":
            (self.w / "report.json").write_text(data)

    def call(self, tag, cmd, env=None):
        out, meta = sample(cmd, cwd=self.w, env=env)
        row = dict(tag=tag, argv=list(map(str, cmd)), **meta)
        if env and "LLVM_PROFILE_FILE" in env:
            row["profile_file"] = env["LLVM_PROFILE_FILE"]
        self.data["commands"].append(row)
        return out, row

    def emit(self, app, source):
        cmd = [self.compiler, "build", source, *self.sysroot]
        self.call(app + "/emit-c", [*cmd, "-g", "--emit-c", "-o", self.w / (app + ".c")])
        if app != "train" and "llvm" in self.args.variants:
            self.call(app + "/emit-ir", [*cmd, "-O0", "--emit-llvm", "-o", self.w / (app + ".ll")])

    def build(self, app, name, flags):
        tag = app + "-" + name
        dest = self.w / tag
        c = self.w / (app + ".c")
        if name == "llvm":
            args = [*emitted_source_compiler("llvm", self.cc), *flags, c.with_suffix(".ll")]
        else:
            args = [self.cc, "-std=c11", *flags, c]
        _, stats = self.call(tag + "/build", [*args, "-lm", "-o", dest])
        self.data["builds"][tag] = dict(ms=stats["ms"], rss_bytes=stats["rss_bytes"],
                                        bytes=dest.stat().st_size, flags=flags, sha256=checksum(dest))
        self.exe[app, name] = dest
        return dest

    def inspect(self, app):
        c = self.w / (app + ".c")
        metrics = self.data["ir"][app] = {}
        choices = {"before": ["-O0", *C_FP], "base": BASE}
        choices.update({v: VARIANTS[v] for v in ("scalar", "strict") if v in self.args.variants})
        for name, flags in choices.items():
            path = self.w / f"{app}-{name}.ll"
            cmd = [self.cc, "-std=c11", *flags, "-Rpass=loop-vectorize", "-S", "-emit-llvm", c, "-o", path]
            log = subprocess.run(cmd, text=True, capture_output=True, timeout=90)
            (self.w / f"{app}-{name}.log").write_text(log.stderr)
            require(log.returncode == 0, log.stderr[-1200:])
            metrics[name] = ir_metrics(path)
            metrics[name]["vectorized_loops"] = log.stderr.count("remark: vectorized loop")
            require(metrics[name]["relaxed"] == 0, f"relaxed arithmetic in {app}/{name}")
        if "llvm" in self.args.variants:
            metrics["native_ir"] = ir_metrics(c.with_suffix(".ll"))
            require(metrics["native_ir"]["relaxed"] == 0, "unexpected relaxed native IR")
        if app == "tensor":
            require(metrics["base"]["fused"] == 0, "unexpected contracted operations")
        events, metrics["specializations"] = source_metadata(c, self.w / (app + "-base.ll"))
        return events

    def arguments(self, app, lane, *, steps=None):
        if app == "tensor":
            return [str(MODES[lane]), str(steps or self.args.steps), self.w / "input.bin", self.w / "actual.bin"]
        return ["bench", self.w / "public.anm", lane, str(self.args.repeats)]

    def check(self, app, lane, stdout, steps=None):
        if app == "tensor":
            actual = checksum(self.w / "actual.bin")
            expected = self.data["output"]["tensor"][str(steps or self.args.steps)]
            require(expected == actual, f"FP64 output mismatch for {lane}, {actual}")
            return int(stdout)
        result = json.loads(stdout)
        require(result["rows"] == 128 and result["width"] == 3 and
                result["dtype"] == (2 if lane == "fp32" else 3) and result["repeats"] == self.args.repeats,
                "unexpected inference workload")
        values = result["probabilities"]
        require(len(values) == 128 and all(0 <= x <= 1 for x in values), "invalid probabilities")
        record = {key: result[key] for key in ("width", "rows", "clipped", "dtype", "checksum", "calibration")}
        raw = struct.pack("<128f", *values)
        record["probabilities"] = hashlib.sha256(raw).hexdigest()
        if lane not in self.data["output"]:
            total = 0.
            rounded = struct.unpack("<128f", raw)
            for i in range(self.args.repeats):
                total += rounded[i % 128]
            require(total == record["checksum"], f"wrong inference checksum for {lane}")
        self.data["output"].setdefault(lane, record)
        require(record == self.data["output"][lane], f"inference changed for {lane}")
        return result["inference_ns"]

    def profiles(self, app, events):
        if "pgo" not in self.args.variants:
            return
        binary = self.build(app, "instrument", [*BASE, "-fprofile-instr-generate", "-fcoverage-mapping"])
        raw = []
        cost = 0.
        for lane in (("public", "single", "into") if app == "tensor" else WORKLOADS[app]):
            path = self.w / f"{app}-{lane}-train.profraw"
            if app == "tensor":
                args = [str(MODES[lane]), "8", self.w / "train-input/input.bin", self.w / "actual.bin"]
            else:
                data = {"rows": [[.1, .3], [.2, -.4], [1., 0.], [-.8, .6]]}
                if lane == "int8":
                    data["calibration"] = 1.5
                args = ["predict", self.w / "public.anm", lane, json.dumps(data), "1024"]
            out, stats = self.call(f"{app}/{lane}/train", [binary, *args], dict(os.environ, LLVM_PROFILE_FILE=str(path)))
            if app == "tensor":
                require(checksum(self.w / "actual.bin") == checksum(self.w / "train-input/expected-8.bin"),
                        "PGO training result mismatch")
            else:
                rows = json.loads(out)
                require(rows["rows"] == 4 and rows["repeats"] == 1024 and
                        rows["dtype"] == (2 if lane == "fp32" else 3), "PGO inference training mismatch")
            cost += stats["ms"]
            raw.append(path)
        profile = self.w / f"{app}-train.profdata"
        _, stats = self.call(app + "/merge", [self.profdata, "merge", *raw, "-o", profile])
        self.data["builds"][app + "-instrument"].update(training_ms=cost, merge_ms=stats["ms"],
                                                        profile_bytes=profile.stat().st_size)
        self.build(app, "pgo", [*BASE, "-fprofile-instr-use=" + str(profile),
                                "-Werror=profile-instr-out-of-date", "-Werror=profile-instr-unprofiled"])
        # Observation uses different profiles and fresh processes. None of
        # these counts can enter PGO training or the timed process set.
        for lane in WORKLOADS[app]:
            tag = app + "-" + lane
            trace = self.w / (tag + ".profraw")
            merged = trace.with_suffix(".profdata")
            out, _ = self.call(tag + "/observe", [binary, *self.arguments(app, lane)],
                               dict(os.environ, LLVM_PROFILE_FILE=str(trace)))
            self.check(app, lane, out)
            self.call(tag + "/merge", [self.profdata, "merge", trace, "-o", merged])
            functions, _ = self.call(tag + "/calls", [self.profdata, "show", "--all-functions", "--counts", merged])
            raw, _ = self.call(tag + "/coverage", [self.cov, "export", "-skip-functions", binary,
                                                   "-instr-profile", merged])
            counts = observed_counts(events, json.loads(raw), functions.decode(), self.w / (app + ".c"))
            self.data["profile"][tag] = counts
            if app == "tensor":
                expected = self.args.steps * 2 * 65536 if lane == "cursor" else 0
                require(counts["calls"].get("tensor_broadcast_advance", 0) == expected, "wrong traversal")
                if lane == "into":
                    require(counts["calls"]["tensor_mul_add_into"] == self.args.steps, "wrong update count")
                    require(counts["calls"]["alloc_bytes"] == 12, "unexpected scratch allocation")
            else:
                require(counts["calls"]["nn_infer"] == self.args.repeats + 1, "wrong batch count")

    def run(self):
        w = self.w
        tools = {"compiler": self.compiler, "cc": self.cc}
        if "pgo" in self.args.variants:
            tools.update(profdata=self.profdata, cov=self.cov)
        for label, tool in tools.items():
            out, _ = self.call(label + "/version", [tool, "--version"])
            self.data[label + "_version"] = out.decode().strip()[:300]
        inputs(w, self.args.steps, 20261226)
        if "pgo" in self.args.variants:
            (w / "train-input").mkdir()
            inputs(w / "train-input", 8, 20261227)
        self.data["input"] = checksum(w / "input.bin")
        self.data["output"]["tensor"] = {str(n): checksum(w / f"expected-{n}.bin")
                                           for n in (1, self.args.steps)}
        self.emit("train", LEARN / "train.aeth")
        train = self.build("train", "base", BASE)
        self.call("fit", [train, "fit", "1", "1", "127", "2", w / "checkpoint.anm"])
        self.call("export", [train, "export", w / "checkpoint.anm", "1", w / "public.anm"])
        self.data["public_model"] = checksum(w / "public.anm")
        (w / "affine.aeth").write_text(TENSOR_SOURCE)
        for app, path in (("tensor", w / "affine.aeth"), ("deploy", LEARN / "deploy.aeth")):
            self.emit(app, path)
            events = self.inspect(app)
            for name in self.args.variants:
                if name != "pgo":
                    self.build(app, name, VARIANTS[name])
            if app == "deploy":
                for lane in WORKLOADS[app]:
                    out, _ = self.call(f"{app}/{lane}/reference",
                                       [self.exe[app, "base"], *self.arguments(app, lane)])
                    self.check(app, lane, out)
            self.profiles(app, events)
            print("Prepared", app, flush=True)
            self.save()
        for name in self.args.variants:
            for lane in ("public", "single", "into"):
                out, _ = self.call(f"probe/{name}/{lane}", [self.exe["tensor", name],
                                  *self.arguments("tensor", lane, steps=1)])
                self.check("tensor", lane, out, 1)
        schedule = [(app, name, lane) for app, lanes in WORKLOADS.items()
                    for name in self.args.variants for lane in lanes]
        rng = random.Random(20261226)
        raw = defaultdict(list)
        for i in range(self.args.samples + 1):
            rng.shuffle(schedule)
            for app, name, lane in schedule:
                tag = app + "/" + name + "/" + lane
                out, _ = self.call(tag, [self.exe[app, name], *self.arguments(app, lane)])
                duration = self.check(app, lane, out)
                require(duration > 0, f"timer too coarse for {tag}")
                if i:
                    raw[tag].append(duration)
            print(f"Completed round {i}", flush=True)
        for key, values in sorted(raw.items()):
            app, _, lane = key.split("/")
            baseline = statistics.median(raw[app + "/base/" + lane])
            center = statistics.median(values)
            self.data["timing"][key] = dict(ns=values, median_ns=center, versus_base=center / baseline)
        self.data["status"] = "passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", required=True, type=Path)
    parser.add_argument("--sysroot", type=Path, default=ROOT)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--revision")
    parser.add_argument("--cc", default=os.getenv("CC", "clang"))
    parser.add_argument("--steps", type=int, default=128)
    parser.add_argument("--repeats", type=int, default=12000)
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--variants", nargs="+", choices=VARIANTS, default=list(VARIANTS))
    args = parser.parse_args()
    args.variants = list(dict.fromkeys(["base", *args.variants]))
    if not (1 <= args.steps <= 4096 and 1 <= args.repeats <= 100000 and 1 <= args.samples <= 31):
        parser.error("expected steps 1..4096, repeats 1..100000 and samples 1..31")
    exp = Experiment(args)
    try:
        exp.run()
    except Exception as exc:
        exp.data.update(status="failed", error=str(exc))
        raise
    finally:
        exp.save()
    print(exp.report)


TENSOR_SOURCE = r'''// Fixed-shape, disjoint, contiguous FP64 state updates. Each step consumes
// the entire preceding result. The clock excludes setup, parsing and I/O.
use tensor::*;
use result::Result;
use posix_clock::{posix_monotonic_clock,posix_monotonic_ns};
extern "C" {
    fn fopen(path:*u8,mode:*u8)->*void;
    fn fclose(file:*void)->i32;
    fn fread(dst:*void,size:usize,count:usize,file:*void)->usize;
    fn fwrite(src:*void,size:usize,count:usize,file:*void)->usize;
    fn atoi(text:*u8)->i32;
    fn printf(fmt:*u8,...)->i32;
}
struct Buffers { x:*Tensor, factor:*Tensor, bias:*Tensor, temp:*Tensor, next:*Tensor }
fn matrix()->Result<*Tensor,i32> {
    let shape:[u64;2]=[256,256];
    tensor_zeros(2,&shape[0] as *u64)
}
fn read_matrix(file:*void)->Result<*Tensor,i32> {
    let t:*Tensor=matrix()?;
    if fread(t.storage.data as *void,8,65536,file)!=65536 {tensor_free(t);return Result::Err(5);}
    Result::Ok(t)
}
fn read_inputs(b:*Buffers,file:*void)->Result<(),i32> {
    b.x=read_matrix(file)?;
    b.factor=read_matrix(file)?;
    b.bias=read_matrix(file)?;
    Result::Ok(())
}
fn two_pass(x:*f64,factor:*f64,bias:*f64,temp:*f64,out:*f64) {
    let mut i:u64=0;
    while i<65536 {temp[i]=x[i]*factor[i];i+=1;}
    i=0;
    while i<65536 {out[i]=temp[i]+bias[i];i+=1;}
}
fn one_pass(x:*f64,factor:*f64,bias:*f64,out:*f64) {
    let mut i:u64=0;
    while i<65536 {
        let product:f64=x[i]*factor[i];
        out[i]=product+bias[i];
        i+=1;
    }
}
fn evaluate(b:*Buffers,kind:i32,steps:i32)->Result<u64,i32> {
    let mode:i32=if kind==4 {0} else {kind};
    if mode==2 {b.temp=matrix()?;}
    if mode>=2 {b.next=matrix()?;}
    let clock:i32=posix_monotonic_clock()?;
    let start:u64=posix_monotonic_ns(clock)?;
    let mut step:i32=0;
    while step<steps {
        if mode==0 {
            if kind==4 {
                b.temp=tensor_mul_mode(b.x,b.factor,false)?;
                b.next=tensor_add_mode(b.temp,b.bias,false)?;
            }else{
                b.temp=tensor_mul(b.x,b.factor)?;
                b.next=tensor_add(b.temp,b.bias)?;
            }
        }else{
            if mode==1 {b.temp=matrix()?;b.next=matrix()?;}
            if mode==5 {tensor_mul_add_into(b.x,b.factor,b.bias,b.next)?;}
            else if mode==3 {one_pass(b.x.storage.data,b.factor.storage.data,b.bias.storage.data,b.next.storage.data);}
            else{two_pass(b.x.storage.data,b.factor.storage.data,b.bias.storage.data,b.temp.storage.data,b.next.storage.data);}
        }
        let old:*Tensor=b.x;b.x=b.next;b.next=old;
        if mode<2 {
            tensor_free(b.temp);b.temp=0 as *Tensor;
            tensor_free(b.next);b.next=0 as *Tensor;
        }
        step+=1;
    }
    let end:u64=posix_monotonic_ns(clock)?;
    Result::Ok(end-start)
}
fn run(b:*Buffers,args:**u8)->Result<(),i32> {
    let mode:i32=atoi(args[1]);
    let steps:i32=atoi(args[2]);
    if mode<0 || mode>5 || steps<1 || steps>4096 {return Result::Err(6);}
    let input:*void=fopen(args[3],"rb");
    if input==0 as *void {return Result::Err(7);}
    let loaded:Result<(),i32>=read_inputs(b,input);
    if fclose(input)!=0 {return Result::Err(8);}
    loaded?;
    let elapsed:u64=evaluate(b,mode,steps)?;
    let output:*void=fopen(args[4],"wb");
    if output==0 as *void {return Result::Err(9);}
    let count:usize=fwrite(b.x.storage.data as *void,8,65536,output);
    if fclose(output)!=0 || count!=65536 {return Result::Err(10);}
    printf("%llu\n",elapsed);
    Result::Ok(())
}
fn main(argc:i32,argv:**u8)->i32 {
    if argc!=5 {return 11;}
    let nil:*Tensor=0 as *Tensor;
    let mut b:Buffers=Buffers{x:nil,factor:nil,bias:nil,temp:nil,next:nil};
    let result:Result<(),i32>=run(&mut b as *Buffers,argv);
    tensor_free(b.temp);tensor_free(b.next);tensor_free(b.bias);tensor_free(b.factor);tensor_free(b.x);
    match result {Result::Ok(_)=>0,Result::Err(e)=>e}
}
'''


if __name__ == "__main__":
    main()
