#!/usr/bin/env python3
"""Exercise static interface signatures, object safety and generic type identity."""
from language_matrix import Matrix, REPO, options

ROOT = REPO / "tests/regressions/language04/interfaces"
STATIC = "interface I{fn make(n:i32)->Self;}struct A{x:i32}"
CLONE = "interface I{fn clone(self:&Self)->Self;}struct A{x:i32}"
DYNAMIC = "fn use_dyn(a:&A)->&dyn I{a as &dyn I}"
REJECT = {
    "default_override": ("interface I{fn get(self:&Self)->i32{1}}struct S{x:i32}"
                         "impl I for S{fn get(self:&Self)->u8{2}}", "E2100"),
    "default_conflict": ("interface I{fn get(self:&Self)->i32{1}}trait J{fn get(self:&Self)->i32{2}}"
                         "struct S{x:i32}impl I for S{}impl J for S{}", "E2003"),
    "default_required": ("interface I{fn get(self:&Self)->i32;fn double(self:&Self)->i32{2*self.get()}}"
                         "struct S{x:i32}impl I for S{}", "E2104"),
    "missing_bound": ("fn f<T:Missing>(x:T){}", "E2104"),
    "unused_bound": ("async fn f<T:Missing>(x:T)->i32{return 1;}", "E2104"),
    "record_bound": ("struct S{x:i32}fn f<T:S>(x:T){}", "E2104"),
    "twice_bound": ("interface I{}fn f<T:I+I>(x:T){}", "E2003"),
    "struct_bound": ("interface I{}struct S<T:I>{x:T}", "E2104"),
    "marker_bound": ("interface I{}struct S{x:i32}fn test<T:I>(x:T){}fn f(x:S){test(x);}", "E2104"),
    "partial_bound": ("interface I{}interface J{}struct S{x:i32}impl I for S{}"
                      "fn test<T:I+J>(x:T){}fn f(x:S){test(x);}", "E2104"),
    "structural_bound": ("interface I{fn get(self:&Self)->i32;}struct S{x:i32}"
                         "impl S{fn get(self:&Self)->i32{self.x}}"
                         "fn test<T:I>(x:T){}fn f(x:S){test(x);}", "E2104"),
    "async_bound": ("interface I{}struct S{x:i32}async fn test<T:I>(x:T)->i32{return 1;}"
                    "fn f(x:S){let t:_=test(x);}", "E2104"),
    "shape_bound": ("interface I{}struct S{x:i32}impl I for S{}"
                    "fn test<T:I,const R:usize,const C:usize>(x:T,z:[u8;R*C],a:[u8;R],b:[u8;C]){}"
                    "fn f(x:S){test(x,[0;7],[0;2],[0;3]);}", "E2100"),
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
                 (ROOT / "modules/main.aeth", ""),
                 (ROOT / "defaults.aeth", "defaults=ok\n"),
                 (ROOT / "bounds.aeth", "bounds=ok\n"),
                 (ROOT / "static.aeth", "static-interfaces=ok\n")]
    negatives = []
    for name, (source, code) in REJECT.items():
        path = suite.work / f"{name}.aeth"
        path.write_text(source + "fn main(){}\n")
        negatives.append((path, code, code, ""))
    # Existing body errors carry specific seed codes and bootstrap CORE.
    for name, body, code in (
        ("default_effect", "fn get(self:&Self)->i32 pure{self.x}", "E2200"),
        ("default_return", "fn get(self:&Self)->i32{true}", "E2100"),
        ("default_mutation", "fn bump(self:&Self){self.x+=1;}", "E1000"),
    ):
        path = suite.work / f"{name}.aeth"
        path.write_text("interface I{"+body+"}struct S{x:i32}impl I for S{}fn main(){}\n")
        negatives.append((path, code, "CORE", ""))
    suite.execute(positives, negatives)


if __name__ == "__main__":
    main()
