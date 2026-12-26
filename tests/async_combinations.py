#!/usr/bin/env python3
"""Cross-check cooperative tasks, lifetimes and failure paths with both compilers."""
import argparse
import hashlib
import itertools
import json
import os
from pathlib import Path
import platform
import signal
import subprocess
import sys
import time


REPO = Path(__file__).resolve().parents[1]
ROOT = REPO / "tests/regressions/async04"
CASES = (
    "tail.aeth", "expressions.aeth", "propagate.aeth", "try_width.aeth",
    "try_condition.aeth", "generics.aeth", "generic_composition.aeth",
    "imports/call.aeth", "closures.aeth", "try_local.aeth", "script_await.ath",
    "borrow_short.aeth", "borrow_iteration.aeth", "reborrow.aeth", "owner_transfer.aeth",
    "arg_owner.aeth", "recursive_box.aeth", "generic_recursive.aeth",
    "depth_limit.aeth", "value_join.aeth", "selection.aeth", "branch_args.aeth",
)
SMOKE = ("tail.aeth", "generic_composition.aeth", "recursive_box.aeth", "reborrow.aeth")


def oracle(op, left, right, fail, cancel):
    """Compute observable polls, outcome, payload, evaluation and cleanup order."""
    polls = events = drops = 0
    if cancel == 0:  # The unpolled parent has acquired no resources.
        return 0, 0, 0, 0, 0
    both = left if op == "&&" else not left
    selected = (left and right) if op == "&&" else (left or right)
    path = [1] + ([2] if both else []) + ([4] if selected else [])
    for child in path:
        if child == 4:
            events = events * 10 + 3
        events = events * 10 + child
        polls += 1
        drops = drops * 10 + child
        if polls == cancel:
            return polls, 0, 0, events, drops * 10 + 9
        if child == fail:
            return polls, 2, child, events, drops * 10 + 9
    if selected:
        events = events * 10 + 5
    return polls, 1, (345 if selected else 0), events, drops * 10 + 9


def generate(path):
    source = r'''
use result::Result;
extern "C"{fn printf(fmt:*u8,...)->i32;}
struct Guard{id:i32}
static mut events:i32=0;
static mut drops:i32=0;
fn mark(n:i32)->i32{events=events*10+n;return n;}
fn guard(id:i32)->own Guard{unsafe{Guard{id:id} as own Guard}}
@drop fn release(t:own Guard){drops=drops*10+t.id;}
fn pack(a:i32,b:i32,c:i32)->i32{return a*100+b*10+c;}
fn observe(n:i32,code:i32,value:i32){
 printf("%d %d %d %d %d\n",n,code,value,events,drops);
}
async fn probe<T>(v:T,id:i32,fail:i32)->Result<T,i32>{
 let token:own Guard=guard(id);
 mark(id);
 await yield_now();
 if fail==id{return Result::Err(token.id);}
 return Result::Ok(v);
}
'''
    template = '''
async fn job_NAME(a:bool,b:bool,fail:i32)->Result<i32,i32>{
 let owner:own Guard=guard(9);
 if (await probe(a,1,fail))? OP (await probe(b,2,fail))? {
  return Result::Ok(pack(mark(3),(await probe(4 as i32,4,fail))?,mark(5)));
 }
 return Result::Ok(0);
}
fn examine_NAME(a:bool,b:bool,fail:i32,stop:i32)->i32{
 events=0;
 drops=0;
 let mut t:_=job_NAME(a,b,fail);
 let mut n:i32=0;
 loop{
  if n==stop{t.cancel();observe(n,0,0);return 0;}
  match t.poll(){
   Pending()=>{n+=1;if n>3{return 1;}},
   Ready(value)=>{
    match value{Result::Ok(v)=>{observe(n,1,v);},Result::Err(e)=>{observe(n,2,e);}}
    match t.poll(){Finished()=>{return 0;},_=>{return 2;}}
   },
   Finished()=>{return 3;}
  }
 }
}
'''
    calls, expected = [], []
    for name, op in (("and", "&&"), ("or", "||")):
        source += template.replace("NAME", name).replace("OP", op)
        for a, b, fail, stop in itertools.product((False, True), (False, True), (0, 1, 2, 4), range(-1, 4)):
            args = f"{str(a).lower()},{str(b).lower()},{fail},{stop}"
            calls.append(f" if examine_{name}({args})!=0{{return 1;}}")
            expected.append(" ".join(map(str, oracle(op, a, b, fail, stop))))
    path.write_text(source + "fn main()->i32{\n" + "\n".join(calls) + "\n return 0;\n}\n")
    return "\n".join(expected) + "\n"


def limits(work):
    generated = {
        "too_many_yields": "async fn f(){" + "await yield_now();" * 65 + "}fn main(){}"
    }
    leaf = "async fn leaf()->i32{1}"
    calls = [
        f"async fn p{i}()->i32{{return await " + (f"p{i-1}" if i else "leaf") + "();}"
        for i in range(32)
    ]
    generated["depth_forward"] = leaf + "".join(calls) + "fn main(){}"
    generated["depth_reverse"] = "".join(reversed(calls)) + leaf + "fn main(){}"
    for name, source in generated.items():
        path = work / f"{name}.aeth"
        path.write_text(source + "\n")
        yield path


# Each negative must fail at its intended boundary. Existing Core errors
# tagged CORE are accepted only with a matching, specific diagnostic.
GROUPS = {
    ("E2302", "E2302", "live reference loan"): (
        "bad_alias", "borrow_inner_loop", "borrow_outer_loop", "borrow_same_loop"),
    ("E2302", "E2302", "outlives its local storage"): ("borrow_escape_loop",),
    ("E2301", "E2301", "moved owned"): ("moved_input", "duplicate_move"),
    ("E2202", "CORE", "target C ABI"): ("abi_size",),
    ("E2100", "CORE", "conflicting generic type"): ("generic_conflict",),
    ("E2100", "CORE", "cannot infer all generic"): ("generic_noninfer",),
    ("E2100", "CORE", "condition must be bool"): ("wrong_await_condition",),
    ("E2100", "E2100", "type mismatch"): ("wrong_await_return", "mismatch_error", "join_type", "sel_typen", "arg_type", "arg_module"),
    ("E2104", "E2104", "non-exhaustive"): ("sel_missing",),
    ("E2104", "E2104", "unreachable match arm"): ("sel_redundant",),
    ("E2406", "E2406", "suspension-free match guard"): ("sel_guard", "arg_guard"),
    ("E2406", "E2406", "typed subject"): ("sel_ref",),
    ("E2405", "E2405", "owned values cannot enter"): ("owner_result",),
    ("E2405", "E2405", "checked references"): (
        "ref_mut", "borrow_nested", "generic_ref", "arg_reference",
        "view_var", "view_rebind", "view_field", "view_owner", "view_again"),
    ("E2302", "E2302", "checked reference"): ("view_return",),
    ("E2405", "E2405", "raw address conversion"): (
        "view_direct", "view_ptr", "view_nested", "view_arg", "view_retptr", "view_arm", "view_guard"),
    ("E2405", "E2406", "checked references"): ("capture_nested_ref",),
    ("E2406", "CORE", "closure capture requires copyable"): ("closure_owner",),
    ("E2406", "CORE", "await requires an async function"): ("closure_sync", "sync_closure_await"),
    ("E2406", "E2406", "closure"): ("closure_escape", "closure_ref", "closure_result", "closure_mut"),
    ("E2406", "E2406", "explicit by-value"): ("closure_cross",),
    ("E2406", "E2406", "async function"): ("box_sync", "box_yield", "nested_bad_child"),
    ("E2406", "E2406", "Result or Option"): ("mismatch_family", "non_result"),
    ("E2406", "E2406", "shadow"): ("const_shadow", "fake_yield", "shadow_box"),
    ("E2406", "E2406", "box_task"): ("box_zero", "box_nostd", "direct_cycle", "depth_forward", "depth_reverse"),
    ("E2406", "E2406", "value or control transfer"): ("join_missing",),
    ("E2406", "E2406", "else arm"): ("join_one_arm",),
    ("E2406", "E2406", "suspension"): ("unsafe", "contract_while", "too_many_yields"),
}
REJECTIONS = {name: group for group, names in GROUPS.items() for name in names}
TRAPS = {-int(getattr(signal, sig)) for sig in ("SIGABRT", "SIGTRAP", "SIGILL") if hasattr(signal, sig)}
if os.name == "nt":
    TRAPS.update((0x80000003, 0xC000001D))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_location(path, diagnostic):
    """The lowering may choose a different extent, but never a virtual file."""
    expected = path.parent / "origin/mod.aeth" if path.stem == "arg_module" else path
    location = diagnostic.get("location")
    if not location or Path(location["file"]).resolve() != expected.resolve():
        raise RuntimeError(f"missing or wrong source for {path}: {diagnostic}")
    data = expected.read_bytes()
    start, end = location["start"], location["end"]
    if not 0 <= start < end <= len(data):
        raise RuntimeError(f"bad source range for {path}: {location}")
    for prefix, offset in [("", start), ("end_", end)]:
        head = data[:offset].decode("utf-8")
        row = head.rsplit("\n", 1)[-1]
        for key, value in (("line", head.count("\n")+1), ("column", len(row)+1),
                           ("utf16_column", len(row.encode("utf-16-le"))//2)):
            if location[prefix+key] != value:
                raise RuntimeError(f"wrong {prefix}{key} for {path}: {location}")
    if path.stem in ("arg_module", "arg_type") and start != data.rindex(b"flag()"):
        raise RuntimeError(f"wrong await origin for {path}: {location}")
    return location


class Matrix:
    def __init__(self, args):
        self.work = args.work_dir.resolve()
        self.work.mkdir(parents=True, exist_ok=True)
        self.drivers = {"seed": args.seed.resolve(), "native": args.compiler.resolve()}
        self.cc = os.environ.get("CC", "clang")
        self.sanitize = args.sanitize
        self.quick = args.quick
        self.commands = []
        self.summary = {
            "platform": platform.platform(), "argv": sys.argv,
            "driver_sha256": {name: sha(path) for name, path in self.drivers.items()},
            "files": {}, "commands": self.commands, "success": False,
        }
        self.env = dict(os.environ, TMPDIR=str(self.work), ASAN_OPTIONS="detect_stack_use_after_return=1",
                        UBSAN_OPTIONS="halt_on_error=1", AETH_TEST_ASYNC_OOM="0")
        self.flags = ["-O1", "-g", "-fsanitize=address,undefined",
                      "-fno-omit-frame-pointer", "-fno-sanitize-recover=all"]

    def run(self, stage, cmd, status=0, stdout=None, oom=False):
        args = list(map(str, cmd))
        env = dict(self.env, AETH_TEST_ASYNC_OOM="1") if oom else self.env
        start = time.monotonic()
        try:
            result = subprocess.run(args, text=True, capture_output=True, timeout=120, env=env)
        except subprocess.TimeoutExpired:
            self.commands.append(dict(stage=stage, command=args, status="timeout", expected=status,
                                      seconds=round(time.monotonic()-start, 5)))
            raise
        self.commands.append(dict(stage=stage, command=args, status=result.returncode, expected=status, oom=oom,
                                  seconds=round(time.monotonic()-start, 5),
                                  stdout=result.stdout, stderr=result.stderr))
        ok = result.returncode in TRAPS if status == "trap" else result.returncode == status
        if not ok or (stdout is not None and (stdout != result.stdout or result.stderr)):
            raise RuntimeError(f"{stage} failed ({result.returncode}) {args}\n"
                               f"{result.stderr[:1000]}\n{result.stdout[:300]}")
        return result

    def allocations(self, unit, stem):
        obj = self.work / f"{stem}-allocations.o"
        exe = self.work / f"{stem}-allocations"
        self.run("count.compile", [self.cc, "-O1", "-Dmalloc=async_checked_malloc",
                                   "-Dfree=async_checked_free", "-c", unit, "-o", obj])
        self.run("count.link", [self.cc, obj, ROOT/"allocations.c", "-lm", "-o", exe])
        # visit(4) completes with three boxes. Cancelling visit(5) after
        # 0..5 polls creates 0 + 0 + 1 + 2 + 3 + 4 more boxes.
        self.run("count.run", [exe], stdout="allocations=13 live=0\n")
        self.run("count.oom", [exe], status="trap", oom=True)

    def positive(self, path, expected=""):
        print(f"  {path.name}", flush=True)
        self.summary["files"][str(path)] = sha(path)
        trap = path.name == "depth_limit.aeth"
        for name, driver in self.drivers.items():
            self.run("check", [driver, "check", path, "--sysroot", REPO])
            for backend, suffix in (("c", "c"), ("llvm", "ll")):
                stem = f"{path.stem}-{name}-{backend}"
                unit = self.work / f"{stem}.{suffix}"
                cmd = [driver, "build", path, "--sysroot", REPO, "--backend", backend]
                self.run("emit", [*cmd, "-O0", "--emit-"+backend, "-o", unit])
                if not unit.is_file() or not unit.stat().st_size:
                    raise RuntimeError(f"no generated code at {unit}")
                self.commands[-1].update(bytes=unit.stat().st_size, sha256=sha(unit))
                for level in ([0] if self.quick else [0, 2]):
                    exe = self.work / f"{stem}-O{level}"
                    self.run("build", [*cmd, f"-O{level}", "-o", exe])
                    if trap:
                        self.run("depth.trap", [exe], status="trap")
                    else:
                        self.run("run", [exe], stdout=expected)
                if self.sanitize and not trap:
                    exe = self.work / f"{stem}-san"
                    self.run("san.build", [self.cc, *self.flags, unit, "-lm", "-o", exe])
                    self.run("san.run", [exe], stdout=expected)
                if backend == "c" and path.name == "recursive_box.aeth":
                    self.allocations(unit, stem)

    def negative(self, path):
        self.summary["files"][str(path)] = sha(path)
        seed_code, native_code, native_text = REJECTIONS[path.stem]
        for name, driver in self.drivers.items():
            flags = [path, "--sysroot", REPO, "--error-format", "json"]
            result = self.run("reject.check", [driver, "check", *flags], status=1)
            diagnostic = json.loads(result.stderr)
            code = seed_code if name == "seed" else native_code
            if diagnostic.get("code") != code or (name == "native" and native_text not in diagnostic["message"]):
                raise RuntimeError(f"unexpected rejection for {path} on {name}: {diagnostic}")
            origin = source_location(path, diagnostic)
            if self.quick:
                continue
            for backend in ("c", "llvm"):
                output = self.work / f"rejected-{name}.{backend}"
                marker = b"previous user artifact\n"
                output.write_bytes(marker)
                result = self.run("reject.emit", [driver, "build", *flags, "--emit-"+backend, "-o", output], status=1)
                emitted = json.loads(result.stderr)
                if (output.read_bytes() != marker or emitted.get("code") != code or
                        origin != source_location(path, emitted)):
                    raise RuntimeError(f"failed emission changed the artifact or diagnostic for {path}")

    def execute(self):
        started = time.time()
        try:
            for driver in self.drivers.values():
                self.run("version", [driver, "--version"])
            self.run("version", [self.cc, "--version"])
            generated = self.work / "combinations.aeth"
            expected = generate(generated)
            (self.work / "expected.txt").write_text(expected)
            self.summary["oracle_rows"] = len(expected.splitlines())
            self.summary["files"][str(ROOT/"allocations.c")] = sha(ROOT/"allocations.c")
            self.summary["files"][str(ROOT/"imports/secondary.aeth")] = sha(ROOT/"imports/secondary.aeth")
            extra = ROOT / "reject/origin/mod.aeth"
            self.summary["files"][str(extra)] = sha(extra)
            negative = sorted((ROOT / "reject").glob("*.aeth")) + list(limits(self.work))
            if {p.stem for p in negative} != set(REJECTIONS):
                raise RuntimeError("the rejection map and fixtures must agree")
            self.summary["negative_sources"] = len(negative)
            for path in negative:
                self.negative(path)
            cases = SMOKE if self.quick else CASES
            self.summary["positive_sources"] = len(cases)+1
            self.positive(generated, expected)
            for case in cases:
                self.positive(ROOT / case)
            self.summary["success"] = True
        finally:
            self.summary["started_unix"] = started
            self.summary["elapsed_seconds"] = round(time.time()-started, 4)
            self.summary["counts"] = {
                stage: sum(x["stage"] == stage for x in self.commands)
                for stage in sorted({x["stage"] for x in self.commands})
            }
            (self.work / "results.json").write_text(json.dumps(self.summary, indent=2)+"\n")
        print(f"{len(self.commands)} commands passed, results at {self.work/'results.json'}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=Path, required=True)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--quick", action="store_true", help="O0 smoke cases and all check diagnostics")
    parser.add_argument("--sanitize", action="store_true", help="also link generated C and IR with Clang ASan and UBSan")
    Matrix(parser.parse_args()).execute()
