"""Matched front-end timings. Optional trace builds use private source copies only.

Regular compilers and traced ones are separate runs. Trace durations are
inclusive and must not be summed. Measure the same input files with each
executable and require identical output bytes for each emission mode.
"""
import argparse
import os
from pathlib import Path
import platform
import random
import re
import shutil
from statistics import median
import tempfile

from cpu import HERE, PROTOCOL, checksum, dump, identity, sample, stats

ROOT=HERE.parents[1]
FUNCTIONS=[
    ("project","boot_project"),("lexer","boot_lex_mode"),("parser","boot_parse"),
    ("semantic","boot_check"),("type_model","boot_normalize"),("specialize","boot_function_instance"),
    ("emitter","boot_emit"),("emitter_llvm","boot_emit_llvm"),("driver","boot_generate"),
    ("native_driver","boot_native_publish"),
]
PROJECTS={"self":"src_aether/core/aethc.aeth","jxz":"jxz/src/main.aeth",
          "small":"examples/error_handling.aeth","math":"tests/consolidation041/kernel.aeth"}
MODES={"check":["check"],"ir":["--emit-llvm","-O0"],"c":["--emit-c"],"llvm":["build","--backend","llvm","-O2"]}


def instrument(d):
    runtime=d/"runtime.aeth"
    with runtime.open("a") as f:
        f.write('\nextern "C" {fn phase_open(n:i32);fn phase_close(n:i32);fn phase_report();}\n'
                'pub fn meter_enter(n:i32){phase_open(n);}\n'
                'pub fn meter_leave(n:i32){phase_close(n);}\n'
                'pub fn meter_exit(){phase_report();}\n')
    for i,(name,fn) in enumerate(FUNCTIONS):
        p=d/(name+".aeth")
        s=p.read_text()
        pat=r"^(?:pub )?fn "+fn+r"\(([^)\n]+)\)->([*a-zA-Z0-9]+)\s*\{"
        match,=re.finditer(pat,s,re.M)
        args=",".join(arg.split(":")[0].strip() for arg in match[1].split(","))
        wrapper=(f"\n meter_enter({i});let measured:{match[2]}=metered_{fn}({args});"
                 f"meter_leave({i});return measured;\n}}\n"
                 f"fn metered_{fn}({match[1]})->{match[2]}{{")
        p.write_text(s[:match.end()]+wrapper+s[match.end():])
    p=d/"driver.aeth"
    s=p.read_text()
    needle="boot_context_free(ctx);\n if ok {return 0;}"
    assert s.count(needle)==1
    p.write_text(s.replace(needle,"meter_exit();"+needle))


def compile_drivers(a,d,env,report):
    extras=[]
    if a.trace:
        for src in ("timer","phases"):
            obj=d/f"{src}.o"
            sample([env.get("CC","clang"),"-O2","-c",HERE/f"{src}.c","-o",obj])
            extras.extend(["--link-object",obj])
    programs={}
    for label,entry in a.core or a.driver:
        if not label.isidentifier() or label in programs:
            raise ValueError("use unique identifiers for compiler labels")
        path=Path(entry).resolve(strict=True)
        if a.core:
            tree=d/label
            dest=tree/"core"
            shutil.copytree(path,dest,ignore=shutil.ignore_patterns(".*","*.o","*.bc"))
            if a.trace:
                instrument(dest)
            path=tree/"aethc-native"
            cmd=[a.seed,"build",dest/"aethc.aeth","--sysroot",a.sysroot,
                 "--backend","llvm","-O2",*extras,"-o",path]
            _,info=sample(cmd,env=env,timeout=300)
            report[label]=dict(build=info,
                               sources={f.name:checksum(f) for f in sorted(dest.glob("*.aeth"))})
        else:
            report[label]={}
        report[label].update(identity(path))
        programs[label]=path
    return programs


def measure(args,d,programs,env,rows):
    rng=random.Random(2579)
    for name in args.project:
        src=ROOT/PROJECTS[name]
        for mode in args.mode:
            if mode=="llvm" and name=="math":
                continue  # restricted to check/text emission, needs external clock to link
            tag=name+"-"+mode
            case=rows[tag]=dict(input=checksum(src),blocks={},summary={})
            artifact=d/f"product-{tag}"
            for k in range(args.pairs+1):
                if k%2:
                    order=list(programs)
                    rng.shuffle(order)
                elif k:
                    order.reverse()
                else:
                    order=list(programs)
                for pos,label in enumerate(order):
                    opts=MODES[mode]
                    cmd=[programs[label],opts[0],src,*opts[1:],"--sysroot",args.sysroot]
                    if mode!="check":
                        if artifact.exists():
                            artifact.unlink()
                        cmd.extend(["-o",artifact])
                    out,meta=sample(cmd,env=env,cwd=d)
                    if mode!="check":
                        digest=checksum(artifact)
                        if case.setdefault("product",digest)!=digest:
                            raise RuntimeError((tag,label,k,"emitted different bytes"))
                    if args.trace:
                        values={}
                        for line in out.splitlines():
                            idx,count,ns=map(int,line.split())
                            values[FUNCTIONS[idx][1]]=[count,ns]
                        assert len(values)==len(FUNCTIONS)
                        meta["phases"]=values
                    elif out:
                        raise ValueError((label,tag,"unexpected compiler stdout",out[:120]))
                    meta.update(order=pos,round=k)
                    case["blocks"].setdefault(label,[]).append(meta)
            ref=None
            for label,all_blocks in case["blocks"].items():
                blocks=all_blocks[1:]
                ms=[b["ms"] for b in blocks]
                if ref is None:
                    ref=ms
                peaks=[b["rss_bytes"] for b in blocks]
                rec=case["summary"][label]=dict(ms=stats(ms),rss=stats(peaks) if all(peaks) else None,
                                    paired=stats([v/r for v,r in zip(ms,ref)]))
                if args.trace:
                    rec["inclusive_ns"]={f:median([b["phases"][f][1] for b in blocks]) for _,f in FUNCTIONS}
            dump(d/"cases.json",rows)
            print(tag,{k:round(s["ms"]["median"],3) for k,s in case["summary"].items()},flush=True)


def main():
    if not __debug__:
        raise SystemExit("run without -O")
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--work-dir",type=Path,required=True)
    ap.add_argument("--sysroot",type=Path,default=ROOT)
    g=ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--core",nargs=2,action="append",metavar=("LABEL","CORE_SOURCE_DIR"))
    g.add_argument("--driver",nargs=2,action="append",metavar=("LABEL","AETHC_NATIVE"))
    ap.add_argument("--seed",type=Path)
    ap.add_argument("--trace",action="store_true")
    ap.add_argument("--project",nargs="+",choices=PROJECTS,default=list(PROJECTS))
    ap.add_argument("--mode",nargs="+",choices=MODES,default=["check","ir"])
    ap.add_argument("--pairs",type=int,default=8)
    args=ap.parse_args()
    if (args.core and not args.seed) or (args.trace and not args.core) or args.pairs<PROTOCOL["min_pairs"]:
        ap.error("--trace requires --core, --core requires --seed, minimum five pairs")
    args.work_dir.mkdir(parents=True,exist_ok=True)
    args.sysroot=args.sysroot.resolve(strict=True)
    d=Path(tempfile.mkdtemp(dir=args.work_dir.resolve(),prefix="frontend-"))
    report=dict(host=platform.platform(),drivers={},trace=args.trace,pairs=args.pairs,
                seed=identity(args.seed) if args.core else None,
                harness={s:checksum(HERE/s) for s in ("frontend.py","phases.c","timer.c")})
    env=dict(os.environ)
    for k in ("AETHC","AETHER_PATH","AETHER_BACKEND","AETHER_SYSROOT"):
        env.pop(k,None)
    print(d,flush=True)
    programs=compile_drivers(args,d,env,report["drivers"])
    dump(d/"build.json",report)
    measure(args,d,programs,env,{})


if __name__=="__main__":
    main()
