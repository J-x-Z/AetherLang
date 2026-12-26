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

# These negatives use no C provider. They must fail during checking, before
# any lowering, regardless of the selected native backend.
BOUNDARIES = {
    "E2302": {
        "pointer_ref":"fn f(p:*i32)->&i32{&*p}",
        "pointer_mut":"fn f(p:*i32)->&mut i32{&mut *p}",
        "pointer_index":"fn f(p:*i32)->&i32{&p[0]}",
        "indirect_child":("struct Buffer<T>{data:*T}struct Node{n:i32,children:Buffer<Node>}"
                          "fn f(root:Node)->i32{let borrowed:&Node=&root.children.data[0];borrowed.n}"),
        "pointer_field":"struct P{n:i32}fn f(p:*P)->&i32{&p.n}",
        "pointer_holder":"struct H{x:&i32}fn f(p:*i32)->H{H{x:&*p}}",
        "pointer_pair":"struct H{x:&i32,y:&i32}fn f(p:*i32,x:&i32)->H{H{x:x,y:&*p}}",
        "pointer_option":"enum M{Some(&i32),None}fn f(p:*i32)->M{M::Some(&*p)}",
        "pointer_if":"fn f(p:*i32,x:&i32,b:bool)->&i32{if b{x}else{&*p}}",
        "pointer_load":"struct H{x:&i32}fn f(p:*H)->&i32{p.x}",
        "pointer_store":"fn f(p:*&i32){let x:i32=1;*p=&x;}",
        "pointer_read":"fn f(p:*&i32)->&i32{*p}",
        "packed_shared":"@repr(packed) struct H{tag:u8,n:i64}fn f(h:&H)->&i64{&h.n}",
        "packed_write":"@repr(packed) struct H{tag:u8,n:i64}fn f(h:&mut H)->&mut i64{&mut h.n}",
        "packed_index":"@repr(packed) struct H{tag:u8,n:[i64;2]}fn f(h:&H)->&i64{&h.n[0]}",
        "packed_inner":"struct D{n:i64}@repr(packed) struct H{tag:u8,d:D}fn f(h:&H)->&i64{&h.d.n}",
    },
    "E2405": {
        "discard_array":TICKET+'fn f(){[make(1),make(2)];}',
        "discard_repeat":TICKET+'fn f(){[make(1);2];}',
        "discard_tuple":TICKET+'fn f(){let a:own Ticket=make(1);(a,);}',
        "discard_record":TICKET+'struct Box{x:own Ticket}fn f(){Box{x:make(2)};}',
        "discard_enum":TICKET+'enum Box{Get(own Ticket),Empty}fn f(){Box::Get(make(1));}',
        "discard_err":TICKET+'enum Both{Ok(own Ticket),Err(own Ticket)}fn f(){Both::Err(make(1));}',
        "pointer_group":TICKET+'struct Pair{x:own Ticket}fn f(){let p:*Pair=0 as *Pair;}',
        "pointer_owner":TICKET+'extern "C"{fn c(p:*own Ticket);}',
        "foreign_owner":TICKET+'extern "C"{fn c(p:&own Ticket);}',
        "variadic_owner":TICKET+'extern "C"{fn c(a:i32,...);}fn f(p:own Ticket){c(1,p);}',
    },
    "E2407": {
        "foreign_ref":'extern "C"{fn c(p:&i32);}',
        "foreign_array":'extern "C"{fn c(p:[&i32;2]);}',
        "foreign_return":'extern "C"{fn c()->&i32;}',
        "foreign_static":'extern "C"{static PTR:&i32;}',
        "foreign_holder":'@repr(C) struct H{x:&i32}extern "C"{fn c(h:H);}',
        "foreign_result":'@repr(C) struct H{x:&i32}extern "C"{fn c()->H;}',
        "foreign_export":"@repr(C) struct H{x:&i32}#[no_mangle]pub fn f(h:H)->i32{*h.x}",
        "variadic_binding":'extern "C"{fn c(a:i32,...);}fn f(p:&i32){c(1,p);}',
        "variadic_payload":'struct H{x:&i32}extern "C"{fn c(a:i32,...);}fn f(h:H){c(1,&h);}',
    }
}


def main():
    suite = Matrix(options(__doc__))
    positives = [(ROOT / "boundaries.aeth", ""),
                 (ROOT / "control.aeth", "cleanup=ok\n"),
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
    for code,cases in BOUNDARIES.items():
        for name,source in cases.items():
            path=suite.work / f"{name}.aeth"
            path.write_text(source+"fn main(){}\n")
            negatives.append((path,code,code,""))
    suite.execute(positives, negatives)


if __name__ == "__main__":
    main()
