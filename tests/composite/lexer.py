#!/usr/bin/env python3
"""Compare two bootstrap lexers with the same core sources and independent seeds."""
import argparse
from collections import Counter
import ctypes as ct
import hashlib
import json
import os
from pathlib import Path
import statistics
import struct
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
ARENA = 805306368
SOURCE = 67108864
P = ct.c_void_p
U = ct.c_uint64
I = ct.c_int32


class Token(ct.Structure):
    _fields_ = [("kind",I),("end",I),("text",P),("length",U),("line",I),
                ("column",I),("path",P),("next",P)]


def summary(samples):
    return dict(median=statistics.median(samples),minimum=min(samples),maximum=max(samples),
                samples=samples)


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Lexer:
    def __init__(self,library):
        lib = self.lib = ct.CDLL(str(library))
        for name, ret, args in [
            ("open",P,[P,U,U,U]),("run",ct.c_bool,[P,ct.c_bool]),
            ("free",None,[P]),("head",P,[P]),("error",P,[P]),
            ("message",ct.c_char_p,[P]),("arena",U,[P])]:
            fn = getattr(lib,"lx_"+name)
            fn.restype,fn.argtypes = ret,args

    def timed(self,source,script=False):
        ctx = self.lib.lx_open(source,len(source),ARENA,SOURCE)
        assert ctx
        try:
            start = time.perf_counter_ns()
            ok = self.lib.lx_run(ctx,script)
            elapsed = time.perf_counter_ns()-start
            assert ok,self.lib.lx_message(ctx)
            return elapsed,self.lib.lx_arena(ctx)
        finally:
            self.lib.lx_free(ctx)

    def trace(self,source,script=False,arena=ARENA,budget=SOURCE,identity=False):
        ctx = self.lib.lx_open(source,len(source),arena,budget)
        assert ctx
        try:
            if not self.lib.lx_run(ctx,script):
                t = self.lib.lx_error(ctx)
                point = Token.from_address(t) if t else None
                message = self.lib.lx_message(ctx).decode()
                return (message,point.line if t else 0,point.column if t else 0)
            current = self.lib.lx_head(ctx)
            counts, names, trace = Counter(),set(),bytearray()
            while current:
                t = Token.from_address(current)
                data = ct.string_at(t.text,t.length+1)
                assert data[-1]==0 and ct.string_at(t.path)==b"probe.aeth"
                if t.kind==1 and identity:
                    assert t.text not in names
                    names.add(t.text)
                if t.kind>4:
                    assert 0<t.length<=3
                    counts["punctuation"]+=1
                    counts["punctuation_bytes"]+=t.length
                    counts["punctuation_text_allocated_before"]+=16
                    counts[f"length_{t.length}"]+=1
                trace.extend(struct.pack("<iiiiQ",t.kind,t.line,t.column,t.end,t.length))
                trace.extend(data)
                counts["tokens"]+=1
                current=t.next
            assert t.kind==0 and t.length==0
            return trace,dict(counts),self.lib.lx_arena(ctx)
        finally:
            self.lib.lx_free(ctx)


def test_tokens(before,after):
    singles = b"@#(){}[],;:.+-*/%=!<?>&|^~"
    spelling = {bytes([c]):c for c in singles}
    spelling.update({v:i+256 for i,v in enumerate(
        b"-> == != <= >= && || << >> ... => ..".split())})
    spelling.update({bytes([c,61]):512+c for c in b"+-*/%&|^"})
    spelling.update({b"<<=":512+263,b">>=":512+264})
    source = b" ".join(spelling)
    data = after.trace(source)[0]
    position,column = 0,1
    for literal,kind in spelling.items():
        record = struct.unpack_from("<iiiiQ",data,position)
        assert record==(kind,1,column,column+len(literal),len(literal)),(literal,record)
        position+=24
        assert data[position:position+len(literal)+1]==literal+b"\0"
        position+=len(literal)+1
        column+=len(literal)+1
    assert struct.unpack_from("<iiiiQ",data,position)==(0,1,column-1,column-1,0)
    assert data==before.trace(source)[0]
    # Cover adjacent punctuation, including the parser's generic-close suffixes.
    pairs = b" ".join(bytes([a,b]) for a in singles for b in singles
                      if a!=47 or b not in (42,47))
    triples = b" ".join(bytes([a,b,c]) for a in b".<>=!&|+-" for b in singles for c in b".<>=")
    cases = [
        (pairs,False),(triples,False),(b"",False),
        (b"fn generic(v:Vec<Vec<i32>>){a>>=1; b<<=2;}",False),
        (b"/* ordered /* nested */ ! */\r\n\tlet a=0x1_a; a+=3.0e-4; // []\n",False),
        (b"let repeated=repeated; repeated + repeated",False),
        ('let 计算=1; 计算+=1; let αβ=计算;'.encode(),False),
        (br'''"nul=\0 quote=\" unicode=\u{1f602}" "end"''',False),
        (b"if True: # ignored!\r\n  value+='single\\tquote'\n",True),
        (b"a//b + c%3 * (d<=e) # skipped\n",True),
    ]
    for data,script in cases:
        a = before.trace(data,script,identity=True)
        b = after.trace(data,script,identity=True)
        assert isinstance(a[0],bytearray) and a[:2]==b[:2],(data[:40],script)
    negative = [
        (b"fn f(){}\n\t@$",False,2,3,"unknown source character"),
        ("let 中文=$;".encode(),False,1,12,"unknown source character"),
        (b"\r\n  \\ ",False,2,3,"unknown source character"),
        (b"/* nested\n /* X */",False,1,1,"unterminated block comment"),
        (b"  12__3",False,1,3,"misplaced number separator"),
        (b"  0x",False,1,3,"expected digits in number"),
        (b"1.2x",False,1,1,"invalid number suffix"),
        (b"// ok\n  \"oops",False,2,3,"unterminated string"),
        (b"  \xff",False,1,3,"invalid Unicode identifier or malformed UTF-8"),
        (b"# script\n  'bad\\q'",True,2,3,"unknown string escape"),
        (b" \x00",False,1,2,"unknown source character"),
    ]
    for text,script,line,col,message in negative:
        assert before.trace(text,script)==after.trace(text,script)==(message,line,col),(
            text,before.trace(text,script),after.trace(text,script))
    for limits,message in [({"arena":1},"compiler arena budget exceeded"),
                           ({"budget":2},"text exceeds source budget")]:
        assert before.trace(b">>=",**limits)==after.trace(b">>=",**limits)==(message,0,0)
    return dict(spellings=len(spelling),groups=len(cases),negative=len(negative),budgets=2)


def paired(rounds,measure,warmups=2):
    samples = [[],[]]
    for iteration in range(rounds+warmups):
        for idx in (iteration%2,1-iteration%2):
            result = measure(idx)
            if iteration>=warmups:
                samples[idx].append(result)
    return {label:summary(values) for label,values in zip(("before","after"),samples)}


def token_comparison(old,new,corpus,rounds):
    lexers = (old,new)
    report = {"correctness":test_tokens(old,new)}
    for name,data in corpus.items():
        a,b = old.trace(data),new.trace(data)
        assert isinstance(a[0],bytearray) and a[:2]==b[:2],name
        times = paired(rounds,lambda i:lexers[i].timed(data)[0],3)
        report[name] = dict(bytes=len(data),source_sha256=digest(data),trace_sha256=digest(a[0]),
                            counts=a[1],before_arena=a[2],after_arena=b[2],wall_ns=times)
        if name=="core":
            assert b[2]<a[2],"expected a smaller arena on the compiler corpus"
    return report


def run(root,command,expect=0):
    """Use each child's own peak RSS, independent of previous compiler calls."""
    argv = list(map(str,command))
    with (root/"command.stdout").open("wb") as stdout, (root/"command.stderr").open("wb") as stderr:
        start = time.perf_counter_ns()
        child = subprocess.Popen(argv,cwd=root,stdout=stdout,stderr=stderr)
        _,status,usage = os.wait4(child.pid,0)
        elapsed = time.perf_counter_ns()-start
        child.returncode = os.waitstatus_to_exitcode(status)
    stats = dict(wall_ns=elapsed,cpu_ns=round((usage.ru_utime+usage.ru_stime)*1e9),
                 peak_rss_bytes=usage.ru_maxrss*(1 if sys.platform=="darwin" else 1024))
    out = (root/"command.stdout").read_bytes()
    err = (root/"command.stderr").read_bytes()
    with (root/"commands.jsonl").open("a") as stream:
        print(json.dumps(dict(command=argv,exit=child.returncode,**stats)),file=stream)
    if child.returncode!=expect:
        raise RuntimeError(f"{argv}: {child.returncode}\n{(out+err).decode(errors='replace')[-1800:]}")
    return stats,out,err


def build(args,core,variant,backend):
    root = args.work_dir
    directory = root/backend/variant
    directory.mkdir(parents=True)
    seed = args.seed_c if backend=="c" else args.seed_llvm
    probe = Path(__file__).with_name("lexer_probe.aeth").resolve()
    flags = ["--sysroot",ROOT,"--backend",backend,"-O2"]
    obj = directory/"probe.o"
    shared = directory/("probe.dylib" if sys.platform=="darwin" else "probe.so")
    run(root,[seed,"build",probe,"-I",core,*flags,"--emit-obj","-o",obj])
    run(root,[args.cc,"-dynamiclib" if sys.platform=="darwin" else "-shared",obj,"-o",shared])
    record = {"probe_object_bytes":obj.stat().st_size}
    if not args.probe_only:
        exe = directory/"aethc-stage1"
        record["bootstrap"] = run(root,[seed,"build",core/"aethc.aeth",*flags,"-o",exe])[0]
        record["compiler_bytes"] = exe.stat().st_size
        record["compiler_sha256"] = digest(exe.read_bytes())
        record["version"] = run(root,[exe,"--version"])[1].decode().strip()
    return Lexer(shared),record


def native_build(args,backend):
    root = args.work_dir
    executables = [root/backend/v/"aethc-stage1" for v in ("before","after")]
    source,program = root/"native.aeth",root/"native"
    body = ["fn mix(x:u32)->u32{let mut n:u32=x;"]
    value = 101
    for i in range(96):
        shift = 1+i%15
        body.append(f"n+={i+3}; n^=n>>{shift}; n*=5; n|=1;")
        value = (value+i+3)&0xffffffff
        value = ((value^(value>>shift))*5|1)&0xffffffff
    body.append(f"return n;}} fn main()->i32{{if mix(101)!={value} {{return 1;}} return 0;}}")
    source.write_text("\n".join(body))
    records = ([],[])
    for i in range(min(3,args.driver_rounds)):
        for side in (i%2,1-i%2):
            stats,_,_ = run(root,[executables[side],"build",source,"--sysroot",ROOT,
                                   "--backend",backend,"-O2","-o",program])
            run(root,[program])
            records[side].append(dict(**stats,bytes=program.stat().st_size,sha256=digest(program.read_bytes())))
    return dict(source_sha256=digest(source.read_bytes()),expected=value,before=records[0],after=records[1])


def selfhost_probe(args,core,backend):
    # Rebuild the small probe through Stage 1 itself. The static spellings
    # contain interior NUL bytes, which must survive both code generators.
    root = args.work_dir
    folder = root/backend/"after"
    source = Path(__file__).with_name("lexer_probe.aeth").resolve()
    obj = folder/"selfhost.o"
    suffix = ".dylib" if sys.platform=="darwin" else ".so"
    shared = folder/("selfhost"+suffix)
    run(root,[folder/"aethc-stage1","build",source,"-I",core,"--sysroot",ROOT,
              "--backend",backend,"-O2","--emit-obj","-o",obj])
    run(root,[args.cc,"-dynamiclib" if sys.platform=="darwin" else "-shared",obj,"-o",shared])
    result = test_tokens(Lexer(root/backend/"before"/("probe"+suffix)),Lexer(shared))
    result["object_bytes"] = obj.stat().st_size
    return result


def drivers(args,core,backend):
    root = args.work_dir
    executables = [root/backend/v/"aethc-stage1" for v in ("before","after")]
    # Both compilers read exactly the same snapshot after they are built.
    options = ["--sysroot",ROOT,"--backend",backend]
    input_path = root/"workload.aeth"
    body = ["fn run(x:u32)->u32 {let mut n:u32=x;"]
    for i in range(3072):
        body.append(f"n=((n+{i+3})^(n>>{1+i%15}))+(n<<{1+i%7});")
    body.append("return n;}\nfn main()->i32 {return 0;}")
    input_path.write_text("\n".join(body))
    report = {"input_sha256":digest(input_path.read_bytes()),"input_bytes":input_path.stat().st_size}
    for name,cmd in [("startup",["--version"]),("check",["check",input_path,*options]),
                     ("check_compiler",["check",core/"aethc.aeth",*options])]:
        records = ([],[])
        rounds = args.driver_rounds if name!="check_compiler" else args.check_rounds
        for i in range(rounds+1):
            for side in (i%2,1-i%2):
                stats,_,_ = run(root,[executables[side],*cmd])
                if i:
                    records[side].append(stats)
        report[name] = {key:{field:summary([row[field] for row in rows]) for field in rows[0]}
                        for key,rows in zip(("before","after"),records)}
    errors = []
    file = root/"invalid.aeth"
    for invalid in [b"fn main(){\n  $;\n}",'fn main(){let 中文=$;}'.encode(),
                    b"fn main(){\n  /* incomplete",b'fn main(){\n  "bad\\q";\n}']:
        file.write_bytes(invalid)
        logs = []
        for exe in executables:
            _,out,err = run(root,[exe,"check",file,*options,"--error-format","json"],1)
            logs.append(json.loads(out+err))
        assert logs[0]==logs[1],logs
        errors.append(logs[0])
    report["diagnostics"] = errors
    # Generate an actual translation unit for both backends from one fixed
    # source. Paths and command options are identical across the pair.
    outputs = []
    dest = root/("workload.ll" if backend=="llvm" else "workload.c")
    for exe in executables:
        stats,_,_ = run(root,[exe,"build",input_path,*options,"--emit-"+backend,"-O0","-o",dest])
        outputs.append(dict(sha256=digest(dest.read_bytes()),bytes=dest.stat().st_size,**stats))
    assert outputs[0]["sha256"]==outputs[1]["sha256"]
    report["emission"] = outputs
    report["native"] = native_build(args,backend)
    report["selfhost_probe"] = selfhost_probe(args,core,backend)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before",type=Path,required=True,help="unmodified lexer.aeth")
    parser.add_argument("--after",type=Path,default=ROOT/"src_aether/core/lexer.aeth")
    parser.add_argument("--core",type=Path,default=ROOT/"src_aether/core")
    parser.add_argument("--seed-llvm",type=Path,required=True)
    parser.add_argument("--seed-c",type=Path,required=True)
    parser.add_argument("--cc",default=os.environ.get("CC","clang"))
    parser.add_argument("--work-dir",type=Path,required=True)
    parser.add_argument("--rounds",type=int,default=31)
    parser.add_argument("--driver-rounds",type=int,default=5)
    parser.add_argument("--check-rounds",type=int,default=3)
    parser.add_argument("--probe-only",action="store_true")
    args = parser.parse_args()
    if not hasattr(os,"wait4") or sys.platform not in ("darwin","linux"):
        parser.error("this measurement uses POSIX wait4 on macOS or Linux")
    if not 1<=args.rounds<=1000 or not 1<=args.driver_rounds<=50 or not 1<=args.check_rounds<=50:
        parser.error("invalid sample count")
    args.seed_llvm,args.seed_c = args.seed_llvm.resolve(strict=True),args.seed_c.resolve(strict=True)
    root = args.work_dir = args.work_dir.resolve()
    root.mkdir(parents=True,exist_ok=False)
    core = root/"core"
    core.mkdir()
    tmp = root/"tmp"
    tmp.mkdir()
    os.environ.update(TMPDIR=str(tmp),CLANG_MODULE_CACHE_PATH=str(tmp/"clang"),CC=str(args.cc))
    for key in ("AETHER_BACKEND","AETHER_PATH"):
        os.environ.pop(key,None)
    snapshot = {p.name:p.read_bytes() for p in sorted(args.core.glob("*.aeth"))}
    snapshot["lexer.aeth"] = args.before.read_bytes()
    original = b"\n".join(snapshot[k] for k in sorted(snapshot))
    candidate = args.after.read_bytes()
    for name,data in snapshot.items():
        (core/name).write_bytes(data)
    corpora = {"core":original,
               "operators":b"fn f(x:u32)->u32 {let mut n:u32=x;n<<=1;n^=n>>1;return n;}\n"*4096,
               "identifiers":b"alpha_99 beta_0 repeat_identification shadow\n"*4096}
    report = {"compiler_source_files":len(snapshot),"source_sha256":digest(original),
              "lexer_before":digest(snapshot["lexer.aeth"]),"lexer_after":digest(candidate),"backends":{}}
    def save():
        (root/"summary.json").write_text(json.dumps(report,indent=2)+"\n")
    for backend,seed in (("llvm",args.seed_llvm),("c",args.seed_c)):
        probes = []
        record = report["backends"][backend] = {"seed":str(seed),"seed_sha256":digest(seed.read_bytes())}
        for variant,source in (("before",snapshot["lexer.aeth"]),("after",candidate)):
            (core/"lexer.aeth").write_bytes(source)
            probe,record[variant] = build(args,core,variant,backend)
            probes.append(probe)
            save()
            print(backend,variant,record[variant],flush=True)
        record["lexer"] = token_comparison(*probes,corpora,args.rounds)
        result = record["lexer"]["core"]
        print(backend,"core ns",result["wall_ns"]["before"]["median"],result["wall_ns"]["after"]["median"],flush=True)
        save()
        if not args.probe_only:
            record["driver"] = drivers(args,core,backend)
            save()
    for workload in corpora:
        assert report["backends"]["llvm"]["lexer"][workload]["trace_sha256"]==report["backends"]["c"]["lexer"][workload]["trace_sha256"]


if __name__=="__main__":
    main()
