"""Exercise ordinary register arithmetic natively. Never execute privileged I/O."""
import argparse
import json
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path
from measure import ROOT,checksum


def test(args):
    work=args.work_dir.resolve()
    work.mkdir(parents=True,exist_ok=True)
    env={k:v for k,v in os.environ.items() if k!="AETHER_PATH"}
    cc=args.compiler.resolve()
    records=[]
    def run(name,cmd,reject=False):
        r=subprocess.run(cmd,cwd=work,env=env,capture_output=True,text=True,timeout=45)
        records.append(dict(name=name,command=list(map(str,cmd)),code=r.returncode,
                            stdout=r.stdout,stderr=r.stderr))
        (work/"assembly.json").write_text(json.dumps(records,indent=2))
        assert (r.returncode>0 if reject else r.returncode==0), (name,r.returncode,r.stderr[:700])
        if reject:assert "panic" not in r.stderr.lower() and "panicked" not in r.stderr.lower()
        return r

    host=platform.machine().lower()
    assert host in ("aarch64","arm64","x86_64","amd64"),host
    arm=host in ("aarch64","arm64")
    tied='add $0, $0, $1' if arm else 'addq $1, $0'
    separate='add $1, $0, #3' if arm else r'movq $0, $1\naddq $$3, $1'
    # The first write precedes the last input read. The two tied inputs
    # appear at different LLVM indices, with a clobber between operands.
    triple=(r'mov $1, $0\nadd $2, $2, $4\nsub $3, $3, $1' if arm else
            r'movq $0, $1\naddq $4, $2\nsubq $1, $3')
    copy_pair=r'mov $2, $0\nmov $3, $1' if arm else r'movq $0, $2\nmovq $1, $3'
    source=work/"mixed.aeth"
    source.write_text(f'''fn check(a:i64,b:i64)->i32{{
 let mut value:i64=a;
 let mut dest:i64=0;
 unsafe {{
  asm!("{tied}",inout("r") value,in("r") b,clobber("cc"));
  asm!("{separate}",in("r") value,clobber("memory"),out("r") dest);
  asm!("nop");
 }}
 if value!=42 || dest!=45{{return 1;}}
 let mut saved:i64=0;
 let pointer:*i64=&mut saved as *i64;
 let mut mirror:*i64=0 as *i64;
 unsafe {{
  asm!("{triple}",in("r") b,out("&r") saved,inout("&r") value,
       clobber("cc"),inout("r") dest,in("r") a);
  if dest!=16{{return 3;}}
  asm!("{copy_pair}",in("r") pointer,in("r") value,out("&r") mirror,out("r") dest);
 }}
 if value!=55 || saved!=29 || mirror!=pointer || dest!=55{{return 2;}}
 return 0;
}}
fn main()->i32{{return check(13,29);}}
''')
    smoke=work/"smoke.aeth"
    smoke.write_text('use smoke_test;\nfn main()->i32{smoke_test::my_println("100% ready %s");smoke_test::my_assert(true);0}\n')
    io=work/"io.aeth"
    io.write_text('#![no_std]\n#![no_main]\nuse x86io::*;\n#[no_mangle] fn exercise(p:u16){'
                  +''.join(f'port_out_u{n}(p,port_in_u{n}(p));' for n in (8,16,32))+'}\n')
    wide=work/"wide.aeth"
    wide.write_text('#![no_std]\n#![no_main]\n'+(ROOT/"examples/asm_test.aeth").read_text().replace(
        "fn main()", "#[no_mangle] fn wide()"))
    for backend in args.backends:
        flags=["--sysroot",args.sysroot.resolve(),"--backend",backend]
        for opt in [0,2]:
            label=f"{backend}-O{opt}"
            binary=work/(label+(".exe" if os.name=="nt" else ""))
            run(label,[cc,"build",source,*flags,f"-O{opt}","-o",binary])
            run(label+"/execute",[binary])
        run("reexports",[cc,"build",smoke,*flags,"-O2","-o",binary])
        assert run("smoke literal",[binary]).stdout=="100% ready %s\n"
        if args.cross:
            targets=["native","x86_64-unknown-none","aarch64-unknown-none"]
            for target in targets:
                for level in [0,2]:
                    label=f"naked-{backend}-{target}-O{level}"
                    obj=work/(label+".o")
                    run(label,[cc,"build",ROOT/"tests/regressions/freestanding/naked.aeth",*flags,
                                "--target",target,f"-O{level}","--emit-obj","-o",obj])
                    body=run("no frame or compiler return",[args.objdump,"-d",obj]).stdout
                    ops=[line for line in body.splitlines() if re.match(r"^\s*[0-9a-f]+:",line)]
                    assert len(ops)==1 and re.search(r"\bretq?\b",ops[0]),body
        if args.cross:
            literal=work/"literal.aeth"
            literal.write_text(r'#![no_std]#![no_main]@naked pub fn leaf(){unsafe{asm!("movq $$9, %rax\nret");}}')
            obj=work/f"immediate-{backend}.o"
            run("naked literal",[cc,"build",literal,*flags,"--target","x86_64-unknown-none","--emit-obj","-O2","-o",obj])
            asm=run("no spurious $9 relocation",[args.objdump,"-dr",obj]).stdout
            assert "R_X86_64" not in asm and re.search(r"movq\s+\$(0x)?9,\s*%rax",asm),asm
            product=work/f"product-{backend}.o"
            run("fixed register pair",[cc,"build",wide,*flags,
                                        "--target","x86_64-unknown-none","--emit-obj","-O2","-o",product])
            assert "mulq" in run("wide multiply",[args.objdump,"-d",product]).stdout
            # An independent disassembler checks each width and both directions.
            obj=work/f"ports-{backend}.o"
            run("x86 ports",[cc,"build",io,*flags,"--target","x86_64-unknown-none","--emit-obj","-O2","-o",obj])
            assert obj.read_bytes()[:6]==b"\x7fELF\x02\x01"
            asm=run("port opcodes",[args.objdump,"-d",obj]).stdout
            for width in "bwl":
                for direction in ("in","out"):
                    assert re.search(r"\b"+direction+width+r"\b",asm),asm
            records[-1]["sha256"]=checksum(obj)
    if args.cross and not args.seed:
        r=run("x86 register on ARM",[cc,"check",io,"--sysroot",args.sysroot.resolve(),"--backend","llvm",
                                       "--target","aarch64-unknown-none"],True)
        assert "fixed register constraint requires x86-64" in r.stderr
    if not args.seed:
        # Exercise the shared frontend even on CI without a WASM toolchain.
        # A semantic check must not pull uname or host stdio into the editor.
        out=work/"editor.c"
        flags=["--sysroot",args.sysroot.resolve(),"--target","web","--backend","c","--emit-c","-o",out]
        run("Web compiler stays portable",[cc,"build",ROOT/"src_aether/core/web_playground.aeth",*flags])
        text=out.read_text()
        assert "aether_run(" in text and "uname(" not in text
        previous=checksum(out)
        source=work/"web-assembly.aeth"
        source.write_text('#![no_main]\n#[no_mangle] fn aether_run(x:*u8)->i32{unsafe{asm!("nop");}return 0;}\n')
        result=run("Web user assembly remains forbidden",[cc,"build",source,*flags],True)
        assert "Web assembly is not supported" in result.stderr and checksum(out)==previous
    invalid={
        "unsafe":'fn bad(){asm!("nop");}',
        "empty":'@naked fn bad(){}',
        "blank":'@naked fn bad(){unsafe{asm!("  ");}}',
        "prologue":'@naked fn bad(){let n:i64=7;unsafe{asm!("ret");}}',
        "epilogue":'@naked fn bad(){unsafe{asm!("ret");}return;}',
        "naked_argument":'@naked fn bad(n:i64){unsafe{asm!("ret");}}',
        "naked_contract":'@naked fn bad() [requires true] {unsafe{asm!("ret");}}',
        "naked_operands":'@naked fn bad(){unsafe{asm!("ret",in("r") 1);}}',
        "immutable":'fn bad(){let x:i64=1;unsafe{asm!("nop",out("r") x);}}',
        "effect":'fn bad() pure {unsafe{asm!("nop");}}',
        "nul":r'fn bad(){unsafe{asm!("nop\0");}}',
        "nul_constraint":r'fn bad(a:i64){unsafe{asm!("nop",in("r\0") a);}}',
        "constraint_count":'fn bad(a:i64){unsafe{asm!("nop",in("r,r") a);}}',
    }
    invalid.update({
        "missing":'fn bad(){unsafe{asm!("$0");}}',
        "too_big":'fn bad(){unsafe{asm!("$99999999999999999999999999999999");}}',
        "dollar":'fn bad(){unsafe{asm!("$");}}',
        "borrowed":'fn bad(){let mut n:i64=1;let r:&i64=&n;unsafe{asm!("nop",out("r") n);}let m:i64=*r;}',
        "second_borrowed":'fn bad(){let mut a:i64=0;let mut b:i64=0;let r:&i64=&b;unsafe{asm!("nop",out("r") a,inout("r") b);}let m:i64=*r;}',
        "multiple_alias":'fn bad(){let mut a:i64=0;unsafe{asm!("nop",out("r") a,inout("r") a);}}',
        "second_immutable":'fn bad(){let mut a:i64=1;let b:i64=2;unsafe{asm!("nop",out("r") a,out("r") b);}}',
        "early_input":'fn bad(a:i64){unsafe{asm!("nop",in("&r") a);}}',
        "duplicate_fixed":'fn bad(){let mut a:i64=1;let mut b:i64=2;unsafe{asm!("nop",out("a") a,out("a") b);}}',
        "duplicate_clobber":'fn bad(){unsafe{asm!("nop",clobber("cc"),clobber("cc"));}}',
    })
    # Former one-output parser limit. Check only, since nop does not
    # actually define register contents. The executable case above does.
    old=work/"multiple.aeth"
    old.write_text('fn bad(){let mut a:i64=0;let mut b:i64=0;unsafe{asm!("nop",out("r") a,out("r") b);}}\nfn main()->i32{0}\n')
    run("multiple",[cc,"check",old,"--backend",args.backends[0]])
    for name,text in invalid.items():
        f=work/f"{name}.aeth"
        f.write_text(text+'\nfn main()->i32{0}\n')
        report=run(name,[cc,"check",f,"--backend",args.backends[0]],True)
        if not args.seed and name in ("borrowed","second_borrowed"):assert "access conflicts with a live reference loan" in report.stderr,report.stderr
        if name in ("missing","too_big","dollar","nul"):
            diagnostic=run(name+"/diagnostic",[cc,"check",f,"--backend",args.backends[0],
                                               "--error-format","json"],True)
            assert json.loads(diagnostic.stderr)["code"]=="E2402", diagnostic.stderr
    print(f"{len(records)} assembly and literal checks, cross={args.cross}, no privileged execution")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler",required=True,type=Path)
    p.add_argument("--work-dir",required=True,type=Path)
    p.add_argument("--sysroot",default=ROOT,type=Path)
    p.add_argument("--seed",action="store_true")
    p.add_argument("--cross",action="store_true")
    p.add_argument("--objdump",default=shutil.which("llvm-objdump") or "llvm-objdump")
    p.add_argument("--backends",nargs="+",default=["c","llvm"])
    test(p.parse_args())
