#!/usr/bin/env python3
"""Validate refinement of one LLVM function. Never execute input modules."""
import argparse
from dataclasses import dataclass
import hashlib
import itertools
import json
import math
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time

from machine import binary, wrap

SCHEMA = "aether.llvm.translation.1"
NAME = r"[-A-Za-z$._0-9]+"
TY = r"(?:i[1-9][0-9]*|<\d+ x i[1-9][0-9]*>)"
TYPE_CODE = {8: 3, 16: 5, 32: 7, 64: 9}
BINARY = {"add": 43, "sub": 45, "mul": 42, "and": 38, "or": 124, "xor": 94,
          "shl": 263, "lshr": 264, "ashr": 264}
FLAGS = {"add": {"nsw","nuw"}, "sub": {"nsw","nuw"}, "mul": {"nsw","nuw"},
         "shl": {"nsw","nuw"}, "ashr": {"exact"}, "lshr": {"exact"}, "or": {"disjoint"}}
PREDICATES = {"eq","ne","ult","ule","ugt","uge","slt","sle","sgt","sge"}
# Report semantic assumptions even if the local checker cannot model the body.
RISKS = re.compile(
    r"(?<![%@!.\w])(?:nsw|nuw|exact|disjoint|nneg|samesign|inbounds|noalias|nonnull|noundef|"
    r"dereferenceable(?:_or_null)?\(\d+\)|align\s+\d+|nocapture|captures\([^)]*\)|"
    r"memory\([^)]*\)|range\([^)]*\)|readonly|readnone|writeonly|nofpclass\([^)]*\)|"
    r"fast|nnan|ninf|nsz|arcp|contract|afn|reassoc|atomic|volatile|unordered|monotonic|"
    r"acquire|release|acq_rel|seq_cst|poison|undef|freeze)(?![\w.])|"
    r"!(?:range|invariant\.(?:load|group)|alias\.scope|noalias|noundef|align|nonnull|dereferenceable)\b|"
    r"@llvm\.(?:lifetime|invariant)\.(?:start|end)")


class Unsupported(Exception):
    pass


class Invalid(Exception):
    pass


class Unverified(Exception):
    pass


def require(ok, message):
    if not ok:
        raise Unsupported(message)


def budget(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("validation budget exhausted")
    return seconds


def invoke(command, deadline):
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=budget(deadline), stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as error:
        raise TimeoutError(f"{Path(command[0]).name} timed out") from error
    return (result.returncode, result.stdout.decode("utf-8","replace"),
            result.stderr.decode("utf-8","replace"))


def llvm_binary(directory, name):
    path = directory / (name + (".exe" if os.name == "nt" else ""))
    require(path.is_file() and os.access(path, os.X_OK), f"missing LLVM tool: {path}")
    return path


def verify_module(path, label, tools, tmp, deadline, record):
    require(path.is_file(), f"missing {label} input {path}")
    require(path.stat().st_size <= 16 * 1024**2, "module exceeds 16 MiB")
    source = path.read_bytes()
    record.update(path=str(path), sha256=hashlib.sha256(source).hexdigest())
    ll, bc = tmp / (label + ".ll"), tmp / (label + ".bc")
    ll.write_bytes(source)
    # Assembler verification is separate from the new pass manager check. No
    # cleanup pass may erase poison, assumptions or dead code before analysis.
    text = ""
    for name, args in [("llvm-as", [ll, "-o", bc]),
                       ("opt", ["-verify-each", "-passes=verify", "-S", bc, "-o", "-"])]:
        program = llvm_binary(tools, name)
        code, text, errors = invoke([program, *args], deadline)
        stage = {"tool": str(program), "arguments": list(map(str, args)), "exit_code": code}
        if errors:
            stage["diagnostic"] = errors[:4096]
        record.setdefault("checks", []).append(stage)
        if code < 0:
            raise Unverified(f"{name} terminated by signal {-code}")
        if code:
            raise Invalid(f"{label} rejected by {name}: {errors[:2048]}")
    record["status"] = "valid"
    return text, bc


def selected(text, name):
    # Only LLVM's canonical printer output reaches the grammar below.
    pattern = rf"^define [^\n]*?@{re.escape(name)}\(.*?\n\}}$"
    match = re.search(pattern, text, re.M | re.S)
    require(match is not None, f"missing definition @{name} or unsupported quoted name")
    body = match.group(0)
    lines = body.splitlines()
    groups = dict(re.findall(r"^attributes #(\d+) = \{ (.*) \}$", text, re.M))
    lines[0] = re.sub(r"#(\d+)", lambda m: groups.get(m[1], m[0]), lines[0])
    signature = tuple(re.findall(r'^target (?:triple|datalayout) = "[^"]*"$', text, re.M))
    return lines, signature


@dataclass(frozen=True)
class Ty:
    bits: int
    lanes: int = 1
    vector: bool = False

    def __str__(self):
        return f"<{self.lanes} x i{self.bits}>" if self.vector else f"i{self.bits}"


def parse_type(text):
    match = re.fullmatch(r"<(\d+) x i(\d+)>", text)
    ty = Ty(int(match[2]), int(match[1]), True) if match else Ty(int(text[1:]))
    require(1 <= ty.bits <= 128 and 1 <= ty.lanes <= 16, f"unsupported type {text}")
    return ty


def split_args(text):
    # The accepted subset only nests fixed vectors, including constant splats.
    depth, pos = 0, 0
    result = []
    for i, c in enumerate(text):
        depth += int(c in "(<") - int(c in ")>")
        if c == "," and depth == 0:
            result.append(text[pos:i].strip())
            pos = i + 1
    if text:
        result.append(text[pos:].strip())
    return result


def typed(text):
    m = re.fullmatch(rf"({TY}) (.*)", text)
    require(m, f"expected a fixed integer or vector operand, got {text[:120]}")
    return parse_type(m[1]), m[2]


@dataclass
class Function:
    params: list
    result: Ty
    result_defined: bool
    abi: tuple
    instructions: list
    returned: str


def parse_function(lines, name):
    header = lines[0]
    # Explicit whitelist. Pointer contracts, flags on floating point values,
    # metadata and nontrivial calling conventions need a different model.
    match = re.fullmatch(rf"define (?:(?:dso_local|internal|private) )?"
                         rf"((?:(?:noundef|zeroext|signext) )*)({TY}) @{re.escape(name)}"
                         r"\((.*?)\) (.*?)\{", header)
    require(match, f"unsupported signature or attribute: {header[:180]}")
    attrs, result, args, func_attrs = match.groups()
    ret_attrs = attrs.split()
    abi = [tuple(t for t in ret_attrs if t != "noundef")]
    plain = {"local_unnamed_addr", "unnamed_addr", "mustprogress", "nofree", "norecurse",
             "nosync", "nounwind", "willreturn", "memory(none)", "readnone", "readonly",
             "memory(read)", "alwaysinline", "noinline", "optnone", "optsize", "minsize"}
    for attr in func_attrs.split():
        if re.fullmatch(r'"target-(?:cpu|features)"="[^"]*"', attr):
            abi.append(attr)
        elif attr not in plain:
            raise Unsupported(f"unsupported function attribute {attr}")
    params = []
    for arg in split_args(args):
        ty, desc = typed(arg)
        tokens = desc.split()
        require(tokens and re.fullmatch(rf"%{NAME}",tokens[-1]), f"unsupported parameter {arg}")
        attributes = tokens[:-1]
        require(set(attributes) <= {"noundef", "signext", "zeroext"}, f"unsupported parameter {arg}")
        params.append((tokens[-1], ty, "noundef" in attributes))
        abi.append(tuple(t for t in attributes if t != "noundef"))
    require(sum(t.lanes for _,t,_ in params) <= 64, "too many input lanes")
    result = parse_type(result)
    instructions, returned = [], None
    seen_label = False
    for raw in lines[1:-1]:
        line = raw.strip()
        if not line:
            continue
        if re.fullmatch(rf"{NAME}:", line) and not instructions and not seen_label and returned is None:
            seen_label = True
            continue
        require(returned is None, "multiple blocks or exits")
        if line.startswith("ret "):
            ty, returned = typed(line[4:])
            require(ty == result, "return type mismatch")
            continue
        assignment = re.fullmatch(rf"(%{NAME}) = (.*)", line)
        require(assignment, f"unsupported control flow or side effect: {line[:140]}")
        dest, expression = assignment.groups()
        instructions.append((dest, parse_op(expression)))
    require(returned is not None, "missing return")
    require(len(instructions) <= 256, "function exceeds 256 instructions")
    return Function(params, result, "noundef" in ret_attrs, tuple(abi), instructions, returned)


def parse_op(expression):
    op, _, rest = expression.partition(" ")
    if op in BINARY or op == "icmp":
        flags = set()
        pred = None
        if op == "icmp":
            pred, _, rest = rest.partition(" ")
            require(pred in PREDICATES, f"unsupported predicate {pred}")
        else:
            while rest.split(" ", 1)[0] in FLAGS.get(op, set()):
                flag, rest = rest.split(" ", 1)
                flags.add(flag)
        ty, values = typed(rest)
        pair = split_args(values)
        require(len(pair) == 2, f"unsupported flags or metadata on {op}")
        out = Ty(1, ty.lanes, ty.vector) if pred else ty
        return op, out, [(ty, p) for p in pair], flags, pred
    if op in ("trunc", "sext", "zext"):
        before, sep, after = rest.rpartition(" to ")
        require(sep and re.fullmatch(TY, after), f"unsupported cast {expression[:120]}")
        return op, parse_type(after), [typed(before)], set(), None
    if op == "freeze":
        ty, operand = typed(rest)
        return op, ty, [(ty, operand)], set(), None
    if op == "select":
        parts = [typed(v) for v in split_args(rest)]
        require(len(parts)==3 and parts[1][0] == parts[2][0], "unsupported select flags or metadata")
        return op, parts[1][0], parts, set(), None
    raise Unsupported(f"unsupported operation: {expression[:140]}")


@dataclass
class Lane:
    value: object
    poison: object = False
    undef: bool = False


def signed(value, bits):
    sign = 1 << (bits - 1)
    return (value ^ sign) - sign


def integer(value, bits):
    code = TYPE_CODE.get(bits)
    return wrap(code, value) if code else value % (1 << bits)


def concrete_op(op, width, a, b):
    # Reuse the Core machine only for the bits. LLVM overshifts poison
    # instead of masking the shift count, and flags are checked separately.
    code = TYPE_CODE.get(width)
    if code:
        if op == "ashr":
            code -= 1
            a = signed(a, width)
        return integer(binary({"op": BINARY[op], "t": code}, a, b), width)
    if op == "ashr":
        a = signed(a, width)
    return integer({"add": lambda: a+b, "sub": lambda: a-b, "mul": lambda: a*b,
                    "and": lambda: a&b, "or": lambda: a|b, "xor": lambda: a^b,
                    "shl": lambda: a<<b, "lshr": lambda: a>>b, "ashr": lambda: a>>b}[op](), width)


class Execution:
    """One straight-line execution with independent poison bits per lane."""
    def __init__(self, z, side, deadline):
        self.z, self.side, self.deadline = z, side, deadline
        self.values = {}
        self.choices = []
        self.ub = False

    def const(self, value, width):
        return self.z.BitVecVal(value, width) if self.z else integer(value, width)

    def any(self, *values):
        return self.z.Or(*values) if self.z else any(values)

    def choose(self, test, yes, no):
        return self.z.If(test, yes, no) if self.z else (yes if test else no)

    def fresh(self, bits):
        require(self.z, "nondeterministic freeze/undef requires SMT")
        name = f"{self.side}_choice_{len(self.choices)}"
        self.choices.append(self.z.BitVec(name, bits))
        return self.choices[-1]

    def read(self, ty, text):
        if text in self.values:
            kind, value = self.values[text]
            require(kind == ty, f"wrong operand type for {text}")
            return value
        if text in ("poison", "undef", "zeroinitializer"):
            return [Lane(self.const(0,ty.bits), text=="poison", text=="undef")
                    for _ in range(ty.lanes)]
        if ty.vector:
            if text.startswith("splat (") and text.endswith(")"):
                values = [text[7:-1]] * ty.lanes
            elif text.startswith("<") and text.endswith(">"):
                values = split_args(text[1:-1])
            else:
                raise Unsupported(f"unsupported vector constant: {text[:120]}")
            require(len(values)==ty.lanes, "wrong vector length")
            lanes = []
            for item in values:
                scalar, token = typed(item)
                require(scalar == Ty(ty.bits), "unsupported vector element")
                lanes.append(self.read(scalar, token)[0])
            return lanes
        if text in ("true","false"):
            return [Lane(self.const(int(text=="true"), 1))]
        require(re.fullmatch(r"-?[0-9]+", text), f"unsupported operand or metadata: {text[:140]}")
        return [Lane(self.const(int(text), ty.bits))]

    def op(self, code, a, b, bits):
        if not self.z:
            return concrete_op(code,bits,a,b)
        return {"add": lambda: a+b, "sub": lambda: a-b, "mul": lambda: a*b,
                "and": lambda: a&b, "or": lambda: a|b, "xor": lambda: a^b,
                "shl": lambda: a<<b, "lshr": lambda: self.z.LShR(a,b), "ashr": lambda: a>>b}[code]()

    def binary(self, op, flags, x, y, bits):
        z, a, b = self.z, x.value, y.value
        bad = [x.poison, y.poison]
        if op in ("shl", "ashr", "lshr"):
            bad.append(z.UGE(b, bits) if z else b >= bits)
            if not z and b >= bits:
                return Lane(0, True)
        result = self.op(op,a,b,bits)
        if "exact" in flags:
            bad.append((result << b if z else integer(result << b, bits)) != a)
        if "disjoint" in flags:
            bad.append((a & b) != 0)
        for flag in ("nsw", "nuw"):
            if flag not in flags:
                continue
            if z:
                extend = z.SignExt if flag=="nsw" else z.ZeroExt
                wide_b = z.ZeroExt(bits,b) if op=="shl" else extend(bits,b)
                wide = self.op(op,extend(bits,a),wide_b,2*bits)
                bad.append(wide != extend(bits,result))
            else:
                u = signed(a,bits) if flag=="nsw" else a
                v = signed(b,bits) if flag=="nsw" and op!="shl" else b
                wide = {"add": lambda: u+v, "sub": lambda: u-v, "mul": lambda: u*v,
                        "shl": lambda: u<<v}[op]()
                bad.append(wide != (signed(result,bits) if flag=="nsw" else result))
        return Lane(result,self.any(*bad))

    def operate(self, op, ty, args, flags, pred, bits):
        x, *rest = args
        z = self.z
        if op == "freeze":
            if x.undef or x.poison is True:
                return Lane(self.fresh(bits))
            if x.poison is False or (z and z.is_false(z.simplify(x.poison))):
                return x
            return Lane(self.choose(x.poison, self.fresh(bits), x.value))
        require(not any(a.undef for a in args), "unfrozen undef inside an operation")
        if op in BINARY:
            return self.binary(op, flags, x, rest[0], bits)
        if op in {"trunc", "sext", "zext"}:
            if z:
                val = (z.Extract(ty.bits-1,0,x.value) if op=="trunc" else
                       (z.SignExt if op=="sext" else z.ZeroExt)(ty.bits-bits, x.value))
            else:
                val = integer(signed(x.value,bits) if op=="sext" else x.value, ty.bits)
            return Lane(val,x.poison)
        if op == "select":
            yes, no = rest
            take = x.value != 0
            return Lane(self.choose(take,yes.value,no.value),
                        self.any(x.poison, self.choose(take,yes.poison,no.poison)))
        if op == "icmp":
            a, b = x.value, rest[0].value
            if pred.startswith("u") and z:
                test = {"ult":z.ULT,"ule":z.ULE,"ugt":z.UGT,"uge":z.UGE}[pred](a,b)
            else:
                if pred.startswith("s") and not z:
                    a, b = signed(a,bits), signed(b,bits)
                test = {"eq":a==b, "ne":a!=b, "gt":a>b, "ge":a>=b, "lt":a<b, "le":a<=b}[pred[-2:]]
            return Lane(self.choose(test,self.const(1,1),self.const(0,1)),
                        self.any(x.poison,rest[0].poison))
        raise Unsupported(f"operation {op} is not modeled")

    def execute(self, function, params):
        for (name, ty, defined), values in zip(function.params,params):
            self.values[name] = ty, values
            if defined:
                self.ub = self.any(self.ub, *(a.poison for a in values))
        for dest, (op, ty, ops, flags, pred) in function.instructions:
            budget(self.deadline)
            argv = [self.read(t, token) for t,token in ops]
            lanes = []
            for i in range(ty.lanes):
                args = [v[0] if len(v)==1 else v[i] for v in argv]
                lanes.append(self.operate(op, ty, args, flags, pred, ops[0][0].bits))
            self.values[dest] = ty, lanes
        returned = []
        for lane in self.read(function.result, function.returned):
            if function.result_defined:
                self.ub = self.any(self.ub,lane.poison,lane.undef)
            if lane.undef:
                lane = Lane(self.fresh(function.result.bits))
            returned.append(lane)
        self.result = returned
        return self


def render(lanes, ty, resolve):
    def item(lane):
        if resolve(lane.poison):
            return "poison"
        return f"0x{resolve(lane.value):0{(ty.bits+3)//4}x}"
    return [item(a) for a in lanes] if ty.vector else item(lanes[0])


def witness(before, params, left, right, resolve):
    args = {name:render(p,t,resolve) for (name,t,_),p in zip(before.params,params)}
    def output(run):
        if run is left and run.choices:
            return {"all_source_choices_excluded":len(run.choices)}
        if resolve(run.ub):
            return "undefined_behavior"
        return render(run.result,before.result,resolve)
    return {"arguments":args, "source":output(left), "target":output(right),
            "target_choices":[resolve(x) for x in right.choices]}


def smt_check(before, after, deadline):
    try:
        import z3 as z
    except (ImportError, OSError) as exc:
        raise Unsupported(f"Z3 Python bindings unavailable: {exc}") from exc
    require(hasattr(z,"BitVec"), "missing Z3 bit-vector API")
    params = []
    for i, (_,ty,defined) in enumerate(before.params):
        params.append([Lane(z.BitVec(f"arg_{i}_{j}", ty.bits),
                            False if defined else z.Bool(f"poison_{i}_{j}"))
                       for j in range(ty.lanes)])
    left = Execution(z,"source",deadline).execute(before,params)
    right = Execution(z,"target",deadline).execute(after,params)
    # Find any input and target behavior that *no* choice of source values
    # can explain. A poison result is weaker than every defined result.
    mismatch = z.And(z.Not(left.ub), z.Or(right.ub, *(
        z.And(z.Not(a.poison), z.Or(b.poison, a.value != b.value))
        for a,b in zip(left.result,right.result))))
    if left.choices:
        mismatch = z.ForAll(left.choices, mismatch)
    solver = z.Solver()
    # Empty contracts can make every transformation appear correct. Refuse
    # to publish such an answer as a verification of observable behavior.
    if left.ub is not False:
        solver.set(timeout=max(1,int(budget(deadline)*1000)))
        domain = solver.check(z.Not(left.ub))
        if domain == z.unsat:
            return {"status":"unverified","reason":"no defined source call"}
        if domain == z.unknown:
            reason = solver.reason_unknown()
            return {"status":"timeout" if "timeout" in reason else "unverified","reason":reason}
    solver.set(timeout=max(1,int(budget(deadline)*1000)))
    solver.add(mismatch)
    answer = solver.check()
    budget(deadline)
    info = {"solver":"Z3", "version":z.get_version_string(), "query":str(answer),
            "source_choices":len(left.choices), "target_choices":len(right.choices)}
    if answer == z.unsat:
        return dict(info,status="formally_verified")
    if answer == z.unknown:
        reason = solver.reason_unknown()
        return dict(info,status="timeout" if "timeout" in reason else "unverified",reason=reason)
    model = solver.model()
    def resolve(term):
        if isinstance(term,(int,bool)):
            return term
        v = model.eval(term,model_completion=True)
        return z.is_true(v) if z.is_bool(v) else v.as_long()
    example = witness(before,params,left,right,resolve)
    if not left.choices and not right.choices:
        # Check concrete witnesses through the Core machine's independent
        # fixed-width arithmetic instead of trusting model serialization.
        values = [[Lane(resolve(x.value),resolve(x.poison)) for x in lanes] for lanes in params]
        a = Execution(None,"source",deadline).execute(before,values)
        b = Execution(None,"target",deadline).execute(after,values)
        replay = witness(before,values,a,b,lambda v:v)
        if replay != example or a.ub:
            return dict(info,status="unverified",reason="counterexample replay disagreement",
                        counterexample=example,reference=replay)
        info["replay"] = "aether-core-machine"
    return dict(info,status="failed",counterexample=example)


def concrete_check(before, after, deadline, mode, samples, seed):
    specs = [(ty.bits, defined) for _, ty, defined in before.params for _ in range(ty.lanes)]
    size = math.prod((1 << width) + int(not defined) for width, defined in specs)
    if mode == "auto":
        mode = "bounded" if size <= 65536 else "differential"
    if mode == "bounded":
        require(size <= 65536, "full domain exceeds 65536 lane assignments")
        rows = itertools.product(*(range((1 << width) + int(not defined)) for width,defined in specs))
        info = {"status":"bounded_verification", "domain_size":size}
    else:
        rng = random.Random(seed)
        def candidates():
            for n in range(samples):
                row = []
                for width, defined in specs:
                    stop = 1 << width
                    edges = [0, 1, stop-1, stop//2-1, stop//2, width-1, width] + ([] if defined else [stop])
                    row.append(edges[n] if n < len(edges) else
                               rng.choice(edges) if rng.randrange(4)==0 else rng.randrange(stop))
                yield row
        rows = candidates()
        info = {"status":"differentially_tested", "seed":seed}
    info.update(engine="aether-core-machine",tested=0, source_defined=0)
    for row in rows:
        budget(deadline)
        values, params = iter(row), []
        for _,ty,_ in before.params:
            lanes = []
            for _ in range(ty.lanes):
                number = next(values)
                lanes.append(Lane(number % (1<<ty.bits), number == (1<<ty.bits)))
            params.append(lanes)
        left = Execution(None,"source",deadline).execute(before,params)
        right = Execution(None,"target",deadline).execute(after,params)
        info["tested"] += 1
        if left.ub:
            continue
        info["source_defined"] += 1
        if right.ub or any(not a.poison and (b.poison or a.value!=b.value)
                           for a,b in zip(left.result,right.result)):
            return dict(info,status="failed",counterexample=witness(before,params,left,right,lambda v:v))
    if not info["source_defined"]:
        return dict(info,status="unverified",reason="no defined source call exercised")
    return info


def alive_check(executable, version, tools, modules, name, tmp, deadline):
    if not executable:
        return {"status":"unsupported","reason":"alive-tv not found"}
    code, out, err = invoke([executable,"--version"],deadline)
    match = re.search(r"LLVM version\s+(\d+\.\d+)\b", out+err, re.I)
    if code or not match or match[1] != version.rsplit(".",1)[0]:
        return {"status":"unsupported", "reason":"cannot establish matching Alive2 LLVM major.minor",
                "version_output":(out+err)[:1024]}
    extract = llvm_binary(tools,"llvm-extract")
    inputs = []
    for bc in modules:
        path = tmp / (bc.stem+".selected.ll")
        code,_,errors = invoke([extract, "--func="+name, "-S", bc, "-o",path],deadline)
        if code:
            return {"status":"unsupported","reason":"llvm-extract: "+errors[:1024]}
        inputs.append(path)
    code, out, err = invoke([executable,*inputs],deadline)
    raw = out+"\n"+err
    report = {"tool":str(executable),"version_output":match[0],"exit_code":code,"output":raw[:16384]}
    if re.search(r"\b[1-9]\d* incorrect transformations?\b",raw):
        return dict(report,status="failed",counterexample={"alive2":raw[:16384]})
    if "timeout" in raw.lower() or "timed out" in raw.lower():
        return dict(report,status="timeout")
    # Alive2 generally bounds loops. Never elevate a standalone Alive2 result
    # to an unbounded proof, nor count zero matched functions as a pass.
    counts = (r"1 correct transformations?",r"0 incorrect transformations?",
              r"0 failed-to-prove transformations?",r"0 Alive2 errors?")
    if code==0 and all(re.search(r"(?m)^\s*"+c+r"\s*$",raw) for c in counts):
        return dict(report,status="bounded_verification")
    return dict(report,status="unsupported" if "unsupported" in raw.lower() else "unverified",
                reason="no conclusive single-function Alive2 result")


def validate(args, report, deadline, tmp):
    tools = args.llvm_bin
    if tools is None:
        prefix = os.environ.get("AETHER_LLVM_PREFIX")
        opt = shutil.which("opt")
        require(prefix or opt,"use --llvm-bin to select LLVM")
        tools = Path(prefix)/"bin" if prefix else Path(opt).parent
    tools = tools.resolve()
    opt = llvm_binary(tools,"opt")
    code,out,err = invoke([opt,"--version"],deadline)
    version = re.search(r"LLVM version (\d+\.\d+\.\d+)",out+err)
    require(code==0 and version,"unsupported LLVM version output")
    report["llvm"] = {"bin":str(tools),"version":version[1]}
    require(re.fullmatch(NAME,args.function), "only unquoted LLVM function names are supported")
    functions, modules, signatures = [], [], []
    for which in ("before","after"):
        record = report["inputs"][which] = {}
        text, bc = verify_module(getattr(args,which).resolve(),which,tools,tmp,deadline,record)
        lines, signature = selected(text,args.function)
        record["target"] = signature
        record["assumptions"] = sorted(set(RISKS.findall("\n".join(lines))))
        functions.append(lines)
        signatures.append(signature)
        modules.append(bc)
    require(signatures[0]==signatures[1],"target triple or layout mismatch")
    changes = report["inputs"]
    report["added_assumptions"] = sorted(set(changes["after"]["assumptions"]) -
                                          set(changes["before"]["assumptions"]))
    stages = report["stages"]
    alive = args.alive_tv or shutil.which("alive-tv")
    try:
        stages["alive2"] = alive_check(alive,version[1],tools,modules,args.function,tmp,deadline)
    except (Unsupported,OSError) as exc:
        stages["alive2"] = {"status":"unsupported","reason":str(exc)}
    if stages["alive2"]["status"]=="failed":
        return stages["alive2"]
    try:
        before, after = (parse_function(lines,args.function) for lines in functions)
        require([t for _,t,_ in before.params] == [t for _,t,_ in after.params] and
                before.result==after.result and before.abi==after.abi, "signature or target attributes changed")
        report["domain"] = {"parameters":[str(t) for _,t,_ in before.params],
                            "result":str(before.result),"poison_inputs":"per lane unless source noundef",
                            "undef_inputs":False, "source_undefined_behavior":"excluded"}
        if args.mode in ("auto","smt"):
            try:
                stages["smt"] = smt_check(before,after,deadline)
                return stages["smt"]
            except Unsupported as exc:
                stages["smt"] = {"status":"unsupported","reason":str(exc)}
                if args.mode=="smt":
                    return stages["smt"]
        stages["reference"] = concrete_check(before,after,deadline,args.mode,args.samples,args.seed)
        return stages["reference"]
    except Unsupported as exc:
        stages["local"] = {"status":"unsupported", "reason":str(exc)}
        if args.mode=="auto" and stages["alive2"]["status"] in ("bounded_verification","timeout"):
            return stages["alive2"]
        return stages["local"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before",type=Path)
    parser.add_argument("after",type=Path)
    parser.add_argument("--function",required=True)
    parser.add_argument("--llvm-bin",type=Path)
    parser.add_argument("--alive-tv",type=Path)
    parser.add_argument("--mode",choices=("auto","smt","bounded","differential"),default="auto")
    parser.add_argument("--samples",type=int,default=1024)
    parser.add_argument("--seed",type=int,default=1)
    parser.add_argument("--timeout",type=float,default=30)
    parser.add_argument("--json",action="store_true")
    args = parser.parse_args()
    start = time.monotonic()
    report = {"schema":SCHEMA, "function":args.function, "mode":args.mode,
              "relation":"target refines source","inputs":{}, "stages":{}}
    try:
        require(0 < args.samples <= 1000000,"samples must be in 1..1000000")
        require(math.isfinite(args.timeout) and 0 <= args.timeout <= 86400,"invalid timeout")
        with tempfile.TemporaryDirectory(prefix="aether-llvm-validation-") as temp:
            verdict = validate(args,report,start+args.timeout,Path(temp))
    except Invalid as exc:
        verdict = {"status":"failed","reason":str(exc),"kind":"llvm_verifier"}
    except Unsupported as exc:
        verdict = {"status":"unsupported","reason":str(exc)}
    except TimeoutError as exc:
        verdict = {"status":"timeout","reason":str(exc)}
    except Exception as exc:
        # Neither an internal error nor an unavailable executable is evidence
        # about the transformation. Keep machine-readable diagnostics intact.
        verdict = {"status":"unverified","reason":f"{type(exc).__name__}: {exc}"}
    report.update({k:verdict[k] for k in ("status","reason","kind","counterexample") if k in verdict})
    report.update(verified=report["status"]=="formally_verified",
                  elapsed_ms=(time.monotonic()-start)*1000)
    if args.json:
        print(json.dumps(report,sort_keys=True,allow_nan=False))
    else:
        print(f"@{args.function}: {report['status']} {report.get('reason','')}".rstrip())
        if report.get("counterexample"):
            print(json.dumps(report["counterexample"],sort_keys=True))
    if report["status"] in ("formally_verified","bounded_verification","differentially_tested"):
        return 0
    return {"failed":1,"timeout":3}.get(report["status"],2)


if __name__ == "__main__":
    raise SystemExit(main())
