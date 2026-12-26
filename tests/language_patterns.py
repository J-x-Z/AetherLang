#!/usr/bin/env python3
"""Check pattern coverage, guards and ownership using both frontends and emitters."""
import random
from language_matrix import Matrix, REPO, options

ROOT = REPO / "tests/regressions/language04"
COVERAGE = "E2104"
UNREACHABLE = "unreachable match arm"
HOLE = "non-exhaustive match"
LIMIT = "pattern coverage complexity exceeds limit"
FLOAT = "floating-point patterns require an explicit guard"
CELL = "enum Cell{Pair((u8,bool)),Empty}\n"
DOMAIN = [None] + [(i, flag) for i in range(256) for flag in (False, True)]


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
        codes[name] = ("E2302", "E2302", "")
    for name in ("owner_guard", "owner_whole", "tuple_owner"):
        codes[name] = ("E2405", "E2405", "")
    for name in ("duplicate_literal", "wildcard_guard", "union_bool", "union_correlated"):
        codes[name] = (COVERAGE, COVERAGE, UNREACHABLE)
    codes.update(correlated_hole=(COVERAGE, COVERAGE, HOLE),
                 float_nested=(COVERAGE, COVERAGE, FLOAT),
                 string_nested=(COVERAGE, "CORE", "pattern"),
                 int_overflow=("E1000", "CORE", "integer literal"),
                 uint_negative=("E1000", "CORE", "integer"),
                 guard_owner=("E2301", "E2301", "moved"))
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


def main():
    suite = Matrix(options(__doc__))
    path, expected, invalid = matrices(suite.work)
    literals = suite.work / "all_literals.aeth"
    arms = "".join(f"{i}=>{i}," for i in range(256))
    literals.write_text("fn f(x:u8)->i32{match x{" + arms + "}}\n" +
                        "fn main()->i32{let mut i:i32=0;while i<256{" +
                        "if f(i as u8)!=i{return 1;}i+=1;}return 0;}\n")
    positives = [(p, p.stem.replace("_", "-")+"=ok\n") for p in sorted(ROOT.glob("pattern_*.aeth"))]
    positives.extend([(literals, ""), (path, expected)])
    negatives = list(checked_rejections(suite.work)) + invalid
    suite.execute(positives, negatives, oracle_cases=len(expected.replace("\n", "")))


if __name__ == "__main__":
    main()
