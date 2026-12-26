"""Independent semantics of the AC1 leaf kernel subset, never a native loader.

Inputs are the fixed ACProgram binary table and llvm-objdump's AArch64
instruction words. Only x0..x3, w9, sp and caller-saved vector operands are
admissible. Unsupported encodings, branch targets and ABI variants fail closed.
"""
from collections import Counter
from dataclasses import dataclass
import operator
import re
import struct
import subprocess

MASK = 0xffffffff
U32, F32 = 7, 10
LAYOUTS = {"separate": (0, 1, 2), "out=x": (0, 1, 0), "out=y": (0, 1, 1),
           "x=y": (0, 0, 2), "same": (0, 0, 0)}


class Unsupported(Exception):
    pass


class Unverified(Unsupported):
    """Budget exhaustion, unknown result, or inconclusive replay."""


class Mismatch(Exception):
    pass


@dataclass(frozen=True)
class Program:
    dtype: int
    root: int
    nodes: tuple


def jobs(path):
    if not 4 <= path.stat().st_size <= 4 + 128 * 2060:
        raise Unsupported("job table size")
    raw = path.read_bytes()
    count, = struct.unpack_from("<I", raw)
    if len(raw) != 4 + count * 2060 or not 1 <= count <= 128:
        raise Unsupported("ACProgram count")
    programs = []
    for index in range(count):
        base = 4 + 2060 * index
        n, root, dtype = struct.unpack_from("<3I", raw, base + 2048)
        if not 0 <= root < n <= 128 or dtype not in (U32, F32):
            raise Unsupported(f"job {index}: header")
        nodes = tuple(struct.iter_unpack("<4I", raw[base:base + 16 * n]))
        for i, (op, a, b, _) in enumerate(nodes):
            if not 1 <= op <= (6 if dtype == F32 else 11) or (op > 3 and max(a, b) >= i):
                raise Unsupported(f"job {index}: opcode or reference {i}")
            if op >= 10 and (nodes[b][0] != 3 or nodes[b][3] >= 32):
                raise Unsupported(f"job {index}: shift {i}")
        programs.append(Program(dtype, root, nodes))
    return programs


def words(path, objdump, count):
    """Use the symbol table, not pretty-printed aliases (e.g. Darwin ltmp0)."""
    if not 0 < path.stat().st_size <= 4 << 20:
        raise Unsupported("object size")
    dump = subprocess.check_output([objdump, "-t", "-r", "-d", path], text=True, timeout=20)
    parts = dump.split("Disassembly of section ")
    if len(parts) != 2 or not re.search(r"file format (?:elf64-littleaarch64|mach-o arm64)\n", parts[0]):
        raise Unsupported("expected one arm64 ELF or Mach-O text section")
    starts = {}
    pattern = r"^([0-9a-f]+)\s+g\s+F\s+(?:\.text|__TEXT,__text)\s+(?:[0-9a-f]+\s+)?_?ac_test_(\d+)_([48])$"
    for address, i, lanes in re.findall(pattern, parts[0], re.M):
        addr = int(address, 16)
        if addr in starts or addr % 4:
            raise Unsupported("ambiguous function boundary")
        starts[addr] = (int(i), int(lanes))
    if len(starts) != 2 * count or set(starts.values()) != {(i, k) for i in range(count) for k in (4, 8)}:
        raise Unsupported("AC1 symbols do not match job table")
    data = []
    for line in parts[1].splitlines()[1:]:
        if not line.strip() or re.fullmatch(r"[0-9a-f]+ <[^>]+>:", line):
            continue
        m = re.match(r"\s*([0-9a-f]+):\s+([0-9a-f]{8})\s+", line)
        if not m or int(m[1], 16) != len(data) * 4:
            raise Unsupported("text gap, relocation or non-instruction row: " + line[:100])
        data.append(int(m[2], 16))
    boundaries = sorted(starts) + [4 * len(data)]
    if boundaries[0] != 0 or boundaries[-2] >= boundaries[-1]:
        raise Unsupported("inconsistent text size")
    return {starts[a]: tuple(data[a // 4:b // 4]) for a, b in zip(boundaries, boundaries[1:])}


# Masks only clear encoded fields that are decoded below. Keeping x0..x3,
# sp and w9 in these patterns excludes arbitrary writes to ABI registers.
BRANCH = {0xb4000003: "cbz", 0x54000003: "lo", 0x54000002: "hs", 0x54000001: "ne"}
IMM = {0x91000000: "inc.x", 0x91000021: "inc.y", 0xd1000063: "sub.n",
       0xf1000063: "subs.n", 0xf100007f: "cmp.n", 0x910003ff: "pop", 0xd10003ff: "push"}
MEM = {0x3dc00000: ("load", 0, 4), 0x3dc00020: ("load", 1, 4),
       0xbd400000: ("load", 0, 1), 0xbd400020: ("load", 1, 1),
       0x3c810440: ("store", 2, 4), 0xbc004440: ("store", 2, 1)}
VEC = {0x4ea08400: "add", 0x6ea08400: "sub", 0x4ea09c00: "mul", 0x4ea09400: "mla",
       0x4e201c00: "and", 0x4ea01c00: "orr", 0x6e201c00: "eor", 0x4f205400: "shl",
       0x6f200400: "ushr", 0x4e20d400: "fadd", 0x4ea0d400: "fsub", 0x6e20dc00: "fmul",
       0x1e202800: "fadd.s", 0x1e203800: "fsub.s", 0x1e200800: "fmul.s"}


def vec(i):
    if 8 <= i <= 15:
        raise Unsupported(f"callee-saved SIMD v{i}")
    return i


def decode(word, pc):
    if word == 0xd65f03c0:
        return ("ret",)
    if word == 0xd503201f:
        return ("nop",)
    if (key := word & 0xff00001f) in BRANCH:
        offset = (word >> 5) & 0x7ffff
        return BRANCH[key], pc + ((offset ^ 0x40000) - 0x40000)
    if (key := word & 0xffc003ff) in IMM:
        return IMM[key], (word >> 10) & 4095
    if (key := word & 0xffe0001f) in (0x52800009, 0x72a00009):
        return ("movz" if key == 0x52800009 else "movk"), (word >> 5) & 65535
    d = vec(word & 31)
    if (key := word & 0xffffffe0) in MEM:
        op, base, width = MEM[key]
        return op, d, base, width
    if key in (0x4e040d20, 0x4f000400):
        return ("dup" if key == 0x4e040d20 else "zero"), d
    if (key := word & 0xffc003e0) in (0x3dc003e0, 0x3d8003e0):
        return ("reload" if key == 0x3dc003e0 else "spill"), d, ((word >> 10) & 4095) * 16
    if (key := word & 0xffe0fc00) in VEC:
        op, a, b = VEC[key], vec((word >> 5) & 31), (word >> 16) & 31
        if op == "ushr":
            b = 32 - b
        elif op != "shl":
            b = vec(b)
        return op, d, a, b
    raise Unsupported(f"instruction 0x{word:08x} at +0x{pc * 4:x}")


def function(raw):
    if not 1 <= len(raw) <= 8192:
        raise Unsupported("function size")
    code = [decode(w, i) for i, w in enumerate(raw)]
    exits = [i for i, insn in enumerate(code) if insn[0] == "ret"]
    if len(exits) != 1 or any(op != ("nop",) for op in code[exits[0]+1:]):
        raise Unsupported("expected one final return and optional alignment nops")
    code = code[:exits[0] + 1]
    for insn in code:
        if insn[0] in BRANCH.values() and not 0 <= insn[1] < len(code):
            raise Unsupported("branch outside function")
    return code


def as_float(bits):
    return struct.unpack("<f", struct.pack("<I", bits))[0]


def bits32(f):
    try:
        return struct.unpack("<I", struct.pack("<f", f))[0]
    except OverflowError:
        return 0xff800000 if f < 0 else 0x7f800000


def lane(op, a, b, acc, z3):
    if op == "add":
        v = a + b
    elif op == "sub":
        v = a - b
    elif op == "mul":
        v = a * b
    elif op == "mla":
        v = acc + a * b
    elif op == "and":
        v = a & b
    elif op == "orr":
        v = a | b
    elif op == "eor":
        v = a ^ b
    elif op == "shl":
        v = a << b
    elif op == "ushr":
        v = a >> b if isinstance(a, int) else z3.LShR(a, b)
    elif op.startswith("f") and not z3:
        x, y = as_float(a), as_float(b)
        return bits32(x + y if op.startswith("fadd") else x - y if op.startswith("fsub") else x * y)
    else:
        raise Unsupported("floating-point symbolic execution")
    return v & MASK if isinstance(v, int) else v


def execute(code, x, y, layout, z3=None):
    """Lengths and branch conditions stay concrete, even for SMT inputs.

    The three base pointers may name equal objects. Cursors are byte offsets
    into these objects. The only permitted stores advance x2 by their width.
    """
    n = len(x)
    if n != len(y) or n > 512 or layout not in LAYOUTS:
        raise Unsupported("array extent or partial alias")
    buffers = [list(x), list(y), [None] * n]
    refs = [buffers[i] for i in LAYOUTS[layout]]
    cursor = [0, 0, 0]
    pc = frame = peak = stores = 0
    remaining = n
    flags = w9 = None
    stack, regs = {}, {}
    for step in range(1, 1 + min(500000, (n + 2) * len(code))):
        op, *args = code[pc]
        pc += 1
        if op == "nop":
            continue
        if op == "ret":
            if frame:
                raise Mismatch(f"unrestored stack frame {frame}")
            if stores != n or remaining:
                raise Mismatch(f"return after {stores}/{n} elements, x3={remaining}")
            return refs[2], step, peak
        if op in ("push", "pop"):
            amount = args[0]
            if not 0 < amount <= 2048 or amount % 16:
                raise Mismatch("misaligned or oversized stack frame")
            if op == "push":
                if frame:
                    raise Unsupported("nested frames")
                frame = amount
                peak = max(peak, frame)
                stack.clear()
            elif amount != frame:
                raise Mismatch("unbalanced stack frame")
            else:
                frame = 0
        elif op == "cbz":
            if not remaining:
                pc = args[0]
        elif op in ("cmp.n", "sub.n", "subs.n"):
            amount = args[0]
            if op != "sub.n":
                flags = (remaining == amount, remaining >= amount)  # NZCV: Z, C
            if op != "cmp.n":
                if amount > remaining:
                    raise Mismatch("length underflow")
                remaining -= amount
        elif op in ("lo", "hs", "ne"):
            if flags is None:
                raise Mismatch("branch without a flag producer")
            z, carry = flags
            if {"lo": not carry, "hs": carry, "ne": not z}[op]:
                pc = args[0]
        elif op in ("inc.x", "inc.y"):
            index = 0 if op == "inc.x" else 1
            cursor[index] += args[0]
            if cursor[index] > n * 4 or cursor[index] % 4:
                raise Mismatch("input cursor escaped array")
        elif op == "movz":
            w9 = args[0]
        elif op == "movk":
            if w9 is None:
                raise Mismatch("uninitialized w9")
            w9 = (args[0] << 16) | (w9 & 65535)
        elif op in ("dup", "zero"):
            if op == "dup" and w9 is None:
                raise Mismatch("uninitialized w9")
            regs[args[0]] = (w9 if op == "dup" else 0,) * 4
        elif op in ("load", "store"):
            d, base, width = args
            i = cursor[base] // 4
            if i + width > n:
                raise Mismatch(f"{op} outside x{base} at element {i} width {width} n={n}")
            if op == "load":
                regs[d] = tuple(refs[base][i:i+width]) + (0,) * (4 - width)
            else:
                if d not in regs:
                    raise Mismatch(f"store from uninitialized v{d}")
                refs[base][i:i+width] = regs[d][:width]
                cursor[base] += width * 4
                stores += width
        elif op in ("spill", "reload"):
            d, offset = args
            if offset + 16 > frame:
                raise Mismatch("stack access outside frame")
            if op == "reload":
                if offset not in stack:
                    raise Mismatch("uninitialized spill slot")
                regs[d] = stack[offset]
            else:
                if d not in regs:
                    raise Mismatch("spill of uninitialized register")
                stack[offset] = regs[d]
        else:
            d, a, b = args
            width = 1 if op.endswith(".s") else 4
            try:
                lhs = regs[a]
                rhs = (b,) * 4 if op in ("shl", "ushr") else regs[b]
                acc = regs[d] if op == "mla" else (0,) * 4
            except KeyError as e:
                raise Mismatch(f"{op} reads uninitialized v{e.args[0]}") from e
            # All sources (including the old accumulator) precede writeback.
            regs[d] = tuple(lane(op, lhs[i], rhs[i], acc[i], z3)
                            for i in range(width)) + (0,) * (4 - width)
    raise Unverified("control flow exceeded bounded execution budget")


# Separate ACProgram evaluator. ISA opcodes, register allocation and the
# selector's fusion decisions are absent from this scalar specification.
SCALAR = {4: operator.add, 5: operator.sub, 6: operator.mul, 7: operator.and_,
          8: operator.or_, 9: operator.xor, 10: operator.lshift, 11: operator.rshift}


def scalar(job, x, y, z3=None):
    values = []
    for op, a, b, imm in job.nodes:
        if op <= 3:
            result = (x, y, imm)[op - 1]
        elif job.dtype == U32:
            left, right = values[a], values[b]
            if op == 11 and not isinstance(left, int):
                result = z3.ZeroExt(right, z3.Extract(31, right, left)) if right else left
            else:
                result = SCALAR[op](left, right)
            if isinstance(result, int):
                result %= 2 ** 32
        else:
            # Match unfused binary32 operations, rounding after each DAG node.
            result = bits32(SCALAR[op](as_float(values[a]), as_float(values[b])))
        values.append(result)
    return values[job.root]


def compare(job, code, x, y, layout):
    if LAYOUTS[layout][1] == 0:
        y = x
    expected = [scalar(job, u, v) for u, v in zip(x, y)]
    actual, steps, peak = execute(code, x, y, layout)
    nan_pairs = 0
    for i, (have, want) in enumerate(zip(actual, expected)):
        if job.dtype == F32 and min(have & 0x7fffffff, want & 0x7fffffff) > 0x7f800000:
            nan_pairs += 1
        elif have != want:
            raise Mismatch(f"{layout} n={len(x)} element {i}: x={x[i]:08x}, y={y[i]:08x}, "
                           f"got {have:08x}, expected {want:08x}")
    return steps, peak, nan_pairs


def symbolic(job, code, n, z3, layout="separate", timeout_ms=1000):
    """Quantify all U32 values for one fixed pointer layout and n."""
    if job.dtype != U32:
        raise Unsupported("SMT: only U32")
    if not 1 <= n <= 32 or layout not in LAYOUTS:
        raise Unsupported("SMT: fixed length 1..32 and a known alias layout required")
    x, y = [[z3.BitVec(f"{name}{i}", 32) for i in range(n)] for name in ("x", "y")]
    if LAYOUTS[layout][1] == 0:
        y = x
    actual, _, _ = execute(code, x, y, layout, z3)
    solver = z3.SolverFor("QF_BV")
    solver.set(timeout=timeout_ms)
    solver.add(z3.Or([have != scalar(job, a, b, z3) for have, a, b in zip(actual, x, y)]))
    answer = solver.check()
    if answer == z3.sat:
        model = solver.model()
        values = [[model.eval(v, model_completion=True).as_long() for v in arr] for arr in (x, y)]
        compare(job, code, *values, layout)
        raise Unverified("SMT counterexample did not replay")
    if answer != z3.unsat:
        raise Unverified("SMT unknown: " + solver.reason_unknown())


def differential(programs, functions, lengths, x, y):
    stats = Counter()
    opcodes = Counter()
    for (job, width), code in functions.items():
        opcodes.update(i[0] for i in code)
        for n in lengths:
            for layout in LAYOUTS:
                try:
                    steps, peak, nan_pairs = compare(programs[job], code, x[:n], y[:n], layout)
                except (Mismatch, Unsupported) as e:
                    raise type(e)(f"ac_test_{job}_{width} n={n} {layout}: {e}") from e
                stats["calls"] += 1
                stats["steps"] += steps
                stats["elements"] += n
                stats["nan_pairs"] += nan_pairs
                stats["max_frame_bytes"] = max(peak, stats["max_frame_bytes"])
    return {"measurements": dict(stats), "static_opcodes": dict(opcodes)}
