"""Check MMIO widths, wire orders, ABI fallback, edge addresses and snapshots."""
import json
import sys
from pathlib import Path
from support import Check, EXAMPLES, ROOT, TESTS, options


def cases(model):
    for endian in ("le","be"):
        for width,count in ((1,1),(2,3),(4,64),(8,7)):
            regs=[dict(name=f"r{i}",offset=i*width,width=width,role="storage",
                       access="rw",reset=(i+1)*3) for i in range(count)]
            yield endian+str(width), dict(model,endian=endian,registers=regs,
                  base=(1<<64)-4096 if endian=="be" else 1<<32), True
    policies=("rw","ro","rc","wo","w1c")
    for stride in (4,8):
        regs=[dict(name=f"r{i}",offset=i*stride,width=4,role="storage",
                   access=access,mask=255,reset=0xaf33) for i,access in enumerate(policies)]
        yield "policy"+str(stride),dict(model,registers=regs),False
    # One partial mask in an otherwise eligible bank must disqualify it.
    regs=[dict(name=f"r{i}",offset=i*4,width=4,role="storage",access="rw",reset=0x5af3)
          for i in range(8)]
    regs[-1]["mask"]=15
    yield "mask",dict(model,registers=regs),False


def main():
    p=options(__doc__)
    p.add_argument("--llvm-bin",type=Path,help="also verify Direct IR and test at -O0 and -O3")
    a=p.parse_args()
    llvm=a.llvm_bin.resolve(strict=True) if a.llvm_bin else None
    if a.sdk:
        p.error("these tests compile newly generated devices from source, use --compiler")
    t=Check(a)
    cc=[llvm/"clang","--no-default-config"] if llvm else []
    if llvm and sys.platform=="darwin":
        cc+=["-isysroot",t.run("xcrun","--sdk","macosx","--show-sdk-path").strip()]
    model=json.loads((EXAMPLES/"devices/console.json").read_bytes())
    model.update(name="bank",features=0,required=0)
    report={}
    irs={}
    for b in t.backends:
        tool=t.build(ROOT/"tools/systems/main.aeth",b,"aether-vdevice",False)
        lib=t.library("device","sys_device",b)
        report[b]=[]
        for name,schema,dense in cases(model):
            out=t.out/(name+"-"+b+"-src")
            path=out.with_suffix(".json")
            path.write_text(json.dumps(schema))
            if llvm and not dense:
                rejected=t.run(tool,"generate",path,"--out",out,"--direct-ir",expect=1)
                assert not out.exists() and "full-mask" in rejected
            direct=bool(llvm and dense)
            t.run(tool,"generate",path,"--out",out,*(["--direct-ir"] if direct else []))
            src=out/"device.aeth"
            assert ("av_bank_try(" in src.read_text())==dense
            obj=t.build(src,b,name)
            if direct:
                ir=out/"device.ll"
                assert irs.setdefault(name,ir.read_bytes())==ir.read_bytes()
                t.run(llvm/"opt","-passes=default<O3>","-verify-each",ir,"-o",out/"optimized.bc")
            for level in (("O0","O3") if direct else ("",)):
                extra=[]
                if direct:
                    ir_obj=out/(level+".o")
                    t.run(*cc,"-"+level,"-c",
                          ir if level=="O0" else out/"optimized.bc","-o",ir_obj)
                    extra=["-DAETHER_DIRECT_IR",ir_obj]
                binary=out/("test"+level)
                t.run(*t.cc,"-I",out,TESTS/"mmio_cases.c",obj,*extra,lib,"-o",binary)
                t.run(binary)
                report[b].append(name+("-ir-"+level if direct else ""))
    t.save("mmio_cases",report)


if __name__=="__main__":
    main()
