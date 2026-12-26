#!/usr/bin/env python3
"""Exercise static interface signatures, object safety and generic type identity."""
from language_matrix import Matrix, REPO, options

ROOT = REPO / "tests/regressions/language04/interfaces"
STATIC = "interface I{fn make(n:i32)->Self;}struct A{x:i32}"
CLONE = "interface I{fn clone(self:&Self)->Self;}struct A{x:i32}"
DYNAMIC = "fn use_dyn(a:&A)->&dyn I{a as &dyn I}"
REJECT = {
    "parameter_twice": ("interface I{fn get(self:&Self,x:i32,x:i32)->i32;}", "E2003"),
    "declaration_twice": ("interface I{fn get(self:&Self);fn get(self:&Self);}", "E2003"),
    "bad_receiver": ("interface I{fn get(self:i32)->i32;}", "E2104"),
    "late_receiver": ("interface I{fn get(n:i32,self:&Self)->i32;}", "E2104"),
    "missing": (STATIC+"impl I for A{}", "E2104"),
    "extra": ("interface I{}struct A{x:i32}impl I for A{fn extra(){}}", "E2104"),
    "duplicate": ("interface I{}struct A{x:i32}impl I for A{}impl I for A{}", "E2003"),
    "wrong_result": (STATIC+"impl I for A{fn make(n:i32)->i32{n}}", "E2100"),
    "wrong_param": (STATIC+"impl I for A{fn make(n:u8)->Self{A{x:n as i32}}}", "E2100"),
    "dynamic_static": (STATIC+"impl I for A{fn make(n:i32)->Self{A{x:n}}}"+DYNAMIC, "E2407"),
    "dynamic_clone": (CLONE+"impl I for A{fn clone(self:&Self)->Self{A{x:self.x}}}"+DYNAMIC, "E2407"),
    "dynamic_tuple": ("interface I{fn values(self:&Self)->(Self,i32);}struct A{x:i32}"
                      "impl I for A{fn values(self:&Self)->(Self,i32){(A{x:self.x},0)}}"+DYNAMIC, "E2407"),
}


def main():
    suite = Matrix(options(__doc__))
    positives = [(REPO / "tests/regressions/interfaces/positive.aeth", ""),
                 (REPO / "tests/regressions/dynamic/borrowed.aeth", ""),
                 (ROOT / "static.aeth", "static-interfaces=ok\n")]
    negatives = []
    for name, (source, code) in REJECT.items():
        path = suite.work / f"{name}.aeth"
        path.write_text(source + "fn main(){}\n")
        negatives.append((path, code, code, ""))
    suite.execute(positives, negatives)


if __name__ == "__main__":
    main()
