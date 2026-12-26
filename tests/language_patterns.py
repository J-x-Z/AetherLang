#!/usr/bin/env python3
"""Check pattern coverage, guards and ownership using both frontends and emitters."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import time

REPO = Path(__file__).resolve().parents[1]
ROOT = REPO / "tests/regressions/language04"
COVERAGE = "E2104"
UNREACHABLE = "unreachable match arm"
HOLE = "non-exhaustive match"
LIMIT = "pattern coverage complexity exceeds limit"
FLOAT = "floating-point patterns require an explicit guard"
CELL = "enum Cell{Pair((u8,bool)),Empty}\n"
DOMAIN = [None] + [(i, flag) for i in range(256) for flag in (False, True)]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def generate_rows(rng, kind):
    """Use sets of concrete values, independent of either interval algorithm."""
    rows = []
    covered = set()
    missing = rng.choice(DOMAIN) if kind == HOLE else None

    def add(pattern, values, guard=False):
        if not values - covered or (kind == HOLE and missing in values and not guard):
            return
        rows.append((pattern, values, guard))
        if not guard:
            covered.update(values)

    def interval(lo, hi, flag, guard=False):
        if lo > hi:
            return
        if lo == hi:
            bounds = str(lo)
        elif hi < 255 and rng.choice([False, True]):
            bounds = f"{lo}..{hi+1}"
        else:
            bounds = f"{lo}..={hi}"
        flags = [False, True] if flag is None else [flag]
        fs = "_" if flag is None else str(flag).lower()
        add(f"Cell::Pair(({bounds},{fs}))",
            {(i, b) for i in range(lo, hi + 1) for b in flags}, guard)

    for _ in range(10):
        lo, hi = sorted(rng.choices(range(256), k=2))
        interval(lo, hi, rng.choice([False, True, None]), rng.randrange(3) == 0)
    for flag in (False, True):
        if kind == HOLE and missing and missing[1] == flag:
            interval(0, missing[0] - 1, flag)
            interval(missing[0] + 1, 255, flag)
        else:
            pivot = rng.randrange(1, 256)
            interval(0, pivot - 1, flag)
            interval(pivot, 255, flag)
    add("Cell::Empty", {None})
    if kind == UNREACHABLE:
        rows.append(("Cell::Pair((_,true))", {(i, True) for i in range(256)}, True))
    # Classify each generated source from first principles before compiling it.
    seen = set()
    for _, values, guard in rows:
        if values <= seen:
            assert kind == UNREACHABLE
            return rows
        if not guard:
            seen.update(values)
    assert kind != UNREACHABLE
    assert set(DOMAIN) - seen == ({missing} if kind == HOLE else set())
    return rows


def function(name, rows):
    arms = [f"  {pat}{' if gate' if guard else ''}=>{65+i},"
            for i, (pat, _, guard) in enumerate(rows)]
    return f"fn {name}(c:Cell,gate:bool)->i32{{match c{{\n" + "\n".join(arms) + "\n}}\n"


def matrices(work):
    rng = random.Random(4309)
    path = work / "matrices.aeth"
    source = [CELL, 'extern "C"{fn putchar(c:i32)->i32;}\n']
    main = ["fn main()->i32{"]
    expected = []
    for n in range(12):
        name = f"matrix{n}"
        rows = generate_rows(rng, None)
        source.append(function(name, rows))
        for gate in (False, True):
            literal = str(gate).lower()
            main.extend([f" putchar({name}(Cell::Empty,{literal}));",
                         " {let mut i:i32=0;while i<256{",
                         f"  putchar({name}(Cell::Pair((i as u8,false)),{literal}));",
                         f"  putchar({name}(Cell::Pair((i as u8,true)),{literal}));",
                         "  i+=1;}}"])
            for value in DOMAIN:
                index = next(i for i, (_, values, guard) in enumerate(rows)
                             if value in values and (gate or not guard))
                expected.append(chr(65 + index))
        main.append(" putchar(10);")
        expected.append("\n")
    main.append(" return 0;}")
    path.write_text("".join(source) + "\n".join(main) + "\n")
    (work / "oracle.txt").write_text("".join(expected))
    invalid = []
    for prefix, kind in (("hole", HOLE), ("covered", UNREACHABLE)):
        for n in range(24):
            bad = work / f"{prefix}{n}.aeth"
            bad.write_text(CELL + function("classify", generate_rows(rng, kind)) + "fn main(){}\n")
            invalid.append((bad, COVERAGE, COVERAGE, kind))
    return path, "".join(expected), invalid


def checked_rejections(work):
    # Older diagnostics have distinct seed and bootstrap codes. New coverage
    # failures share a code and message fragment in both public drivers.
    codes = {}
    for name in ("escape_arm_tuple", "guard_direct_mut_reuse", "guard_loan_later_arm",
                 "guard_loan_later_arm_alias", "guard_loan_fallback", "guard_temporary_later",
                 "guard_temporary_same", "expr_loan_body", "tuple_alias", "tuple_mut"):
        codes[name] = ("E2302", "CORE", "")
    for name in ("owner_guard", "owner_whole", "tuple_owner"):
        codes[name] = ("E2405", "CORE", "")
    for name in ("duplicate_literal", "wildcard_guard", "union_bool", "union_correlated"):
        codes[name] = (COVERAGE, COVERAGE, UNREACHABLE)
    codes.update(correlated_hole=(COVERAGE, COVERAGE, HOLE),
                 float_nested=(COVERAGE, COVERAGE, FLOAT),
                 string_nested=(COVERAGE, "CORE", "pattern"),
                 int_overflow=("E1000", "CORE", "integer literal"),
                 uint_negative=("E1000", "CORE", "integer"),
                 guard_owner=("E2301", "CORE", "moved"))
    paths = sorted((ROOT / "reject").glob("*.aeth"))
    if set(codes) != {p.stem for p in paths}:
        raise ValueError("rejection fixtures and codes must agree")
    for path in paths:
        yield path, *codes[path.stem]

    invalid = {
        "empty": ("u8", "1..1=>0,_=>1", "non-empty"),
        "reversed": ("i64", "0..=-9223372036854775808=>0,_=>1", "non-empty"),
        "high_reversed": ("u64", "18446744073709551615..0=>0,_=>1", "non-empty"),
        "max_hole": ("u64", "0..18446744073709551615=>1", HOLE),
        "min_hole": ("i64", "-9223372036854775807..=9223372036854775807=>1", HOLE),
        "overlap": ("u8", "0..128=>1,120..=255=>2,127..=130=>3", UNREACHABLE),
        "guard_hole": ("i8", "-128..=127 if true=>0", HOLE),
        "guard_after_full": ("i8", "-128..=127=>0,_ if false=>1", UNREACHABLE),
        "guard_after_union": ("u8", "0..120=>1,120..=255=>2,x if x>0=>3", UNREACHABLE),
        "tuple_hole": ("(bool,bool)", "(true,_)=>1,(_,true)=>2", HOLE),
        "negative_float": ("f64", "-0.0=>1,_=>0", FLOAT),
        "budget": ("u32", "".join(f"{i}=>1," for i in range(1100)) + "_=>0", LIMIT),
    }
    ty = "(" + ",".join(["bool"] * 260) + ")"
    prefix = "(" + "_," * 259
    invalid["width"] = (ty, prefix + "true)=>1," + prefix + "false)=>0", LIMIT)
    for name, (ty, arms, message) in invalid.items():
        path = work / f"{name}.aeth"
        path.write_text(f"fn f(x:{ty})->i32{{match x{{{arms}}}}}fn main(){{}}\n")
        yield path, COVERAGE, COVERAGE, message
    for name, ty, pattern, seed in [
        ("narrow", "u8", "0..256", "E1000"),
        ("underflow", "i8", "-129..=0", "E1000"),
        ("overflow", "u64", "0..=18446744073709551616", "E1000"),
        ("bool_range", "bool", "0..=1", "E2104"),
        ("arity", "(i32,bool)", "(value,)", "E2104"),
        ("not_tuple", "i32", "(value,)", "E2104"),
        ("missing_end", "i32", "1..", "E1000"),
    ]:
        path = work / f"{name}.aeth"
        path.write_text(f"fn f(x:{ty})->i32{{match x{{{pattern}=>1,_=>0}}}}fn main(){{}}\n")
        yield path, seed, "CORE", ""


class Suite:
    def __init__(self, args):
        self.work = args.work_dir.resolve()
        self.work.mkdir(parents=True, exist_ok=True)
        self.drivers = {"seed": args.seed.resolve(), "native": args.compiler.resolve()}
        self.cc = args.cc
        self.sanitize = args.sanitize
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

    def positive(self, path, expected):
        print(f"Run {path.name}", flush=True)
        self.report["files"][str(path)] = digest(path)
        for name, driver in self.drivers.items():
            flags = [path, "--sysroot", REPO]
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
            flags = [path, "--sysroot", REPO, "--error-format", "json"]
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

    def execute(self):
        try:
            for tool in [*self.drivers.values(), self.cc]:
                self.run("version", [tool, "--version"])
            path, expected, invalid = matrices(self.work)
            self.report["oracle_cases"] = len(expected.replace("\n", ""))
            literals = self.work / "all_literals.aeth"
            arms = "".join(f"{i}=>{i}," for i in range(256))
            literals.write_text("fn f(x:u8)->i32{match x{" + arms + "}}\n" +
                                "fn main()->i32{let mut i:i32=0;while i<256{" +
                                "if f(i as u8)!=i{return 1;}i+=1;}return 0;}\n")
            positives = [(p, p.stem.replace("_", "-")+"=ok\n") for p in sorted(ROOT.glob("pattern_*.aeth"))]
            positives.extend([(literals, ""), (path, expected)])
            negatives = list(checked_rejections(self.work)) + invalid
            self.report.update(positive_sources=len(positives), negative_sources=len(negatives))
            for p, output in positives:
                self.positive(p, output)
            print(f"Check {len(negatives)} rejections and artifact preservation", flush=True)
            for source in negatives:
                self.negative(*source)
            self.report["passed"] = True
        finally:
            self.report["counts"] = dict(Counter(c["stage"] for c in self.report["commands"]))
            (self.work / "results.json").write_text(json.dumps(self.report, indent=2)+"\n")
        print(f"{len(self.report['commands'])} pattern commands passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=Path, required=True)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--sanitize", action="store_true")
    parser.add_argument("--cc", default=os.environ.get("CC", "clang"))
    Suite(parser.parse_args()).execute()
