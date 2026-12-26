#!/usr/bin/env python3
"""Check checked-reference, ownership and memory-model examples with both drivers."""
from language_matrix import Matrix, REPO, options

ROOT = REPO / "tests/regressions/language04/memory"
OWNED = REPO / "tests/regressions/bootstrap/owned"
TICKET = """struct Ticket{id:i32}
fn make(n:i32)->own Ticket{unsafe{return Ticket{id:n} as own Ticket;}}
fn take(x:own Ticket){}
"""
MUTABLE = "let mut x:own Ticket=make(1);"
REPLACE = "x=make(2);"
REJECT = {
    "partial_if": MUTABLE + "if b{take(x);}" + REPLACE,
    "partial_else": MUTABLE + "if b{}else{take(x);}" + REPLACE,
    "partial_match": MUTABLE + "match b{true=>{take(x);},false=>{}}" + REPLACE,
    "partial_and": MUTABLE + "let v:bool=b&&{take(x);true};" + REPLACE,
    "partial_or": MUTABLE + "let v:bool=b||{take(x);true};" + REPLACE,
}
MOVED = {
    "nested_break": MUTABLE + "let mut n:i32=2;while n>0{n-=1;loop{break;}if b{take(x);break;}}take(x);",
    "nested_continue": MUTABLE + "let mut n:i32=2;while n>0{n-=1;loop{break;}if b{take(x);continue;}}",
    "read_after_and": MUTABLE + "let v:bool=b&&{take(x);true};take(x);",
}


def main():
    suite = Matrix(options(__doc__))
    positives = [(ROOT / "control.aeth", "cleanup=ok\n"),
                 (OWNED / "temporary_arguments.aeth", ""),
                 (OWNED / "optional.aeth", ""),
                 (OWNED / "result.aeth", "")]
    negatives = [(path, "E2301", "CORE", "moved")
                 for path in (ROOT / "reject/bad_break.aeth", ROOT / "reject/bad_continue.aeth")]
    for cases, seed, native in ((REJECT, "E2405", "E2405"), (MOVED, "E2301", "CORE")):
        for name, body in cases.items():
            path = suite.work / f"{name}.aeth"
            path.write_text(TICKET+"fn test(b:bool){"+body+"}fn main(){}\n")
            negatives.append((path, seed, native, ""))
    suite.execute(positives, negatives)


if __name__ == "__main__":
    main()
