#!/usr/bin/env python3
"""Compare real Aether saturation against a separate uint32 evaluator."""
import argparse
from collections import Counter
import ctypes as ct
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from sdk_build import tool_argv

U = ct.c_uint32
MASK = (1 << 32) - 1
X, Y, K, ADD, SUB, MUL, AND, OR, XOR, SHL, SHR = range(1, 12)
EDGES = [0, 1, 2, 3, 7, 8, 15, 16, 31, 32, 255, 65535, 0x7fffffff, 0x80000000, MASK]


class Node(ct.Structure):
    _fields_ = [(name,U) for name in ("op","a","b","value")]


class Program(ct.Structure):
    _fields_ = [("nodes",Node*128),("count",U),("root",U),("ty",U)]


class Stats(ct.Structure):
    _fields_ = [(n,U) for n in "nodes rounds unions before after steps limited before_cost after_cost".split()]

    def record(self):
        return {k:getattr(self,k) for k,_ in self._fields_}


class Limits(ct.Structure):
    _fields_ = [(n,U) for n in "nodes rounds steps ticks mul_cost shift_cost".split()]


def constant(k):
    return K,0,0,k


def program(nodes,root=None,ty=7):
    p = Program()
    p.count,p.root,p.ty = len(nodes),len(nodes)-1 if root is None else root,ty
    for i,n in enumerate(nodes):
        p.nodes[i] = Node(*n)
    return p


def read(p):
    assert p.ty in (7,10) and 0<=p.root<p.count<=128
    result = [(n.op,n.a,n.b,n.value) for n in p.nodes[:p.count]]
    for i,(op,a,b,v) in enumerate(result):
        assert X<=op<=(SHR if p.ty==7 else MUL)
        if op<=K:
            assert a==b==0 and (op==K or v==0)
        else:
            assert a<i and b<i and v==0
            if op in (SHL,SHR):
                assert result[b][0]==K and result[b][3]<32
    return result


def evaluate(nodes,root,x,y,z=None):
    values = []
    for op,a,b,k in nodes[:root+1]:
        if op==X: v=x
        elif op==Y: v=y
        elif op==K: v=k if z is None else z.BitVecVal(k,32)
        elif op==ADD: v=values[a]+values[b]
        elif op==SUB: v=values[a]-values[b]
        elif op==MUL: v=values[a]*values[b]
        elif op==AND: v=values[a]&values[b]
        elif op==OR: v=values[a]|values[b]
        elif op==XOR: v=values[a]^values[b]
        elif op==SHL: v=values[a]<<values[b]
        elif op==SHR:
            v=values[a]>>values[b] if z is None else z.LShR(values[a],values[b])
        else: raise AssertionError(op)
        values.append(v&MASK if z is None else v)
    return values[root]


def weighted(nodes,root,limits):
    live = {root}
    result = 0
    for i in range(root,-1,-1):
        if i in live:
            op,a,b,v = nodes[i]
            if op>K:
                live.update([a,b])
            result += {X:0,Y:0,MUL:limits.mul_cost,SHL:limits.shift_cost,SHR:limits.shift_cost}.get(op,1)
    return result


def directed():
    x,y = (X,),(Y,)
    return {
        "dead-tail":program([x,constant(0),(ADD,0,1),y,(MUL,2,3)],2),
        "factor":program([x,constant(3),(MUL,0,1),constant(5),(MUL,0,3),(ADD,2,4)]),
        "sub-factor":program([x,y,(MUL,0,1),constant(1),(ADD,1,3),(MUL,4,0),(SUB,5,2)]),
        "cost":program([x,constant(8),(MUL,0,1)]),
        "near-power":program([x,constant(31),(MUL,0,1)]),
        "modular":program([constant(MASK),constant(2),(ADD,0,1)]),
        "fold-and-reuse":program([x,constant(3),(ADD,0,1),constant(5),(ADD,2,3)]),
        "constant-high-bit":program([constant(0x80000000),constant(31),(SHR,0,1)]),
        "mask-full":program([x,constant(0xaaaa5555),(AND,0,1),constant(0x5555aaaa),(AND,3,0),(OR,2,4)]),
        "mask-overlap":program([x,constant(0x33),(AND,0,1),constant(0x66),(AND,3,0),(XOR,2,4)]),
        "commutative":program([x,y,(ADD,0,1),(ADD,1,0),(XOR,2,3)]),
        "congruence":program([x,y,constant(0),(ADD,0,2),(MUL,1,3),(MUL,1,0),(SUB,4,5)]),
        "xor-cancel":program([x,y,(XOR,0,1),(XOR,2,1)]),
        "absorb":program([x,y,(AND,0,1),(OR,0,2)]),
        "cancel":program([x,y,(ADD,0,1),(SUB,2,0)]),
        "right-zero":program([x,constant(31),(SHR,0,1),constant(1),(SHR,2,3)]),
        "left-zero":program([x,constant(16),(SHL,0,1),(SHL,2,1)]),
        "left-31":program([x,constant(16),(SHL,0,1),constant(15),(SHL,2,3)]),
        "logical-mask":program([x,constant(5),(SHL,0,1),(SHR,2,1)]),
        "logical-clear":program([x,constant(7),(SHR,0,1),(SHL,2,1)]),
        "inverse-unequal":program([x,constant(7),(SHR,0,1),constant(5),(SHL,2,3)]),
        "wrap-times":program([x,constant(0x80000001),(MUL,0,1)]),
        "maximum":program([x,y]+[(SUB,i-1,1) for i in range(2,128)]),
    }


def generate(rng):
    nodes = [(X,),(Y,)]
    end = rng.randrange(5,49)
    while len(nodes)<end:
        length = len(nodes)
        if rng.randrange(5)==0:
            nodes.append(constant(rng.choice(EDGES) if rng.randrange(3) else rng.getrandbits(32)))
            continue
        op = rng.randrange(ADD,SHR+1)
        a = length-1 if rng.randrange(4) else rng.randrange(length)
        if op in (SHL,SHR):
            b = length
            nodes.append(constant(rng.randrange(32)))
        else:
            b = rng.randrange(length)
        nodes.append((op,a,b))
    return program(nodes,rng.randrange(len(nodes)) if rng.randrange(5)==0 else None)


def build(args,folder,backend):
    library = folder/("test.dylib" if sys.platform=="darwin" else "test.so")
    obj = folder/"test.o"
    commands = [[args.compiler,"build",Path(__file__).with_name("egraph_api.aeth").resolve(),
                 "--sysroot",args.sysroot.resolve(),"--backend",backend,"--emit-obj","-O2","-o",obj],
                [*tool_argv(args.cc),"-dynamiclib" if sys.platform=="darwin" else "-shared",obj,"-o",library]]
    (folder/"commands.json").write_text(json.dumps(commands,default=str,indent=2)+"\n")
    with (folder/"build.log").open("w") as stream:
        for command in commands:
            subprocess.run(command,check=True,stdout=stream,stderr=subprocess.STDOUT,timeout=180)
    lib = ct.CDLL(str(library))
    lib.egraph_saturate.argtypes = [ct.POINTER(Program),ct.POINTER(Program),ct.POINTER(Stats),ct.POINTER(Limits)]
    lib.egraph_saturate.restype = ct.c_bool
    lib.egraph_valid.argtypes = [ct.POINTER(Program)]
    lib.egraph_valid.restype = ct.c_bool
    lib.egraph_defaults.argtypes = [ct.POINTER(Limits)]
    lib.egraph_defaults.restype = None
    return lib


def exercise(args,backend,corpus,oracle,z):
    folder = args.work_dir/backend
    folder.mkdir()
    lib = build(args,folder,backend)
    default = Limits()
    lib.egraph_defaults(ct.byref(default))
    assert (default.nodes,default.rounds,default.steps,default.ticks)==(256,6,250000,0)
    logs, snapshots = {}, {}
    samples, reductions, proofs, elapsed = 0, 0, 0, 0
    limits_hit = Counter()
    def rewrite(p,limits=None,in_place=False):
        nonlocal elapsed
        before = bytes(p)
        original = Program.from_buffer_copy(before)
        result,stats = (p if in_place else Program()),Stats()
        start = time.perf_counter_ns()
        ok = lib.egraph_saturate(ct.byref(p),ct.byref(result),ct.byref(stats),
                                 ct.byref(limits) if limits is not None else None)
        elapsed += time.perf_counter_ns()-start
        assert ok and lib.egraph_valid(ct.byref(result))
        if not in_place:
            assert before==bytes(p)
        lim = limits or default
        assert stats.nodes<=lim.nodes and stats.steps<=lim.steps and stats.rounds<=lim.rounds
        assert stats.before==original.count and stats.after==result.count and result.ty==original.ty
        assert stats.before_cost==weighted(read(original),original.root,lim)
        assert stats.after_cost==weighted(read(result),result.root,lim)
        assert stats.after_cost<=stats.before_cost and not stats.limited&64
        if stats.limited&~2:
            assert bytes(result)==before
        return result,stats

    for name,p in corpus.items():
        result,s = rewrite(p)
        src,dst = read(p),read(result)
        snapshots[name] = (dst,result.root,s.record())
        if s.limited:
            limits_hit[s.limited]+=1
        if s.after_cost<s.before_cost:
            reductions+=1
        for x,y in oracle:
            expected = evaluate(src,p.root,x,y)
            actual = evaluate(dst,result.root,x,y)
            samples+=1
            if expected!=actual:
                record = dict(case=name,x=x,y=y,expected=expected,actual=actual,
                              before=src,after=dst,stats=s.record())
                (folder/"counterexample.json").write_text(json.dumps(record,indent=2))
                raise AssertionError(record)
        if name.startswith("random-"):
            continue
        logs[name] = dict(before=src,root=p.root,after=dst,selected=result.root,stats=s.record())
        assert s.limited==0,(name,s.record())
        if z is not None:
            x,y = z.BitVecs("x y",32)
            solver = z.Solver()
            solver.set(timeout=5000)
            solver.add(evaluate(src,p.root,x,y,z)!=evaluate(dst,result.root,x,y,z))
            answer = solver.check()
            logs[name]["z3"] = str(answer)
            assert answer==z.unsat,(name,answer,solver.reason_unknown())
            proofs+=1
        if name in ("factor","cost"):
            assert dst==[(X,0,0,0),constant(3),(SHL,0,1,0)],(name,dst)
        if name in ("dead-tail","absorb","xor-cancel","mask-full"):
            assert dst==[(X,0,0,0)],(name,dst)
        if name in ("left-zero","right-zero","congruence","commutative"):
            assert dst==[constant(0)],(name,dst)
        same = Program.from_buffer_copy(bytes(p))
        in_place,same_stats = rewrite(same,in_place=True)
        assert bytes(in_place)==bytes(result) and bytes(same_stats)==bytes(s)
    (folder/"directed.json").write_text(json.dumps(logs,indent=2)+"\n")

    # Same classes, a different target cost. Slow shifts must leave *8 intact.
    prefer_mul = Limits.from_buffer_copy(bytes(default))
    prefer_mul.mul_cost,prefer_mul.shift_cost = 1,8
    mul,ms = rewrite(corpus["cost"],prefer_mul)
    assert mul.nodes[mul.root].op==MUL and ms.unions>=1
    # Exact preservation includes negative zero, subnormals, infinities and
    # different NaN payloads. Avoid host conversions of signaling NaNs.
    for bits in [0,1,0x80000000,0x7f800000,0xff800000,0x7fc12345,0x7f812345]:
        strict = program([(X,),constant(bits),(ADD,0,1),(MUL,2,1),(SUB,3,1)],ty=10)
        q,stat = rewrite(strict)
        assert bytes(strict)==bytes(q) and stat.nodes==stat.unions==stat.rounds==0

    budgets = {}
    for field,limit,expected,name in [("nodes",2,1,"factor"),("rounds",1,2,"factor"),
                                       ("steps",10,4,"factor"),("ticks",1,8,"maximum")]:
        cap = Limits.from_buffer_copy(bytes(default))
        setattr(cap,field,limit)
        original = corpus[name]
        q,s = rewrite(original,cap)
        budgets[field]=s.record()
        if field!="ticks" or s.limited:
            assert s.limited&expected,(field,s.record())
        for x,y in oracle:
            assert evaluate(read(original),original.root,x,y)==evaluate(read(q),q.root,x,y)
    # Invalid DAGs, illegal shifts and invalid budgets leave both outputs intact.
    malformed = [program([]),program([(X,),(SHL,0,0)]),
                 program([(X,),constant(32),(SHR,0,1)]),
                 program([(X,),(Y,),(AND,0,1)],ty=10),program([(X,),(SUB,1,0)],0)]
    too_big = program([(X,)])
    too_big.count=129
    malformed.append(too_big)
    marker = program([(Y,)])
    stamp = Stats(1,2,3,4,5,6,7,8,9)
    signature = bytes(marker),bytes(stamp)
    for invalid in malformed:
        assert not lib.egraph_saturate(ct.byref(invalid),ct.byref(marker),ct.byref(stamp),None)
        assert (bytes(marker),bytes(stamp))==signature
    bad_limits = Limits()
    p = corpus["cost"]
    assert not lib.egraph_saturate(ct.byref(p),ct.byref(marker),ct.byref(stamp),ct.byref(bad_limits))
    assert (bytes(marker),bytes(stamp))==signature
    assert not lib.egraph_saturate(None,ct.byref(marker),ct.byref(stamp),None)
    assert not lib.egraph_saturate(ct.byref(p),None,ct.byref(stamp),None)
    assert not lib.egraph_saturate(ct.byref(p),ct.byref(marker),None,None)
    return snapshots,dict(graphs=len(corpus),lower_cost=reductions,pairs=samples,strict_float=7,
                          smt_u32=proofs,limits_hit=limits_hit,budgets=budgets,
                          native_calls_with_ffi_ns=elapsed,slow_shift=ms.record())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler",default=os.environ.get("AETHC","aethc-native"))
    parser.add_argument("--sysroot",type=Path,default=ROOT)
    parser.add_argument("--cc",default=os.environ.get("CC","clang"))
    parser.add_argument("--work-dir",type=Path,required=True)
    parser.add_argument("--backend",choices=("llvm","c","both"),default="both")
    parser.add_argument("--seed",type=int,default=493)
    parser.add_argument("--random",type=int,default=512)
    parser.add_argument("--require-smt",action="store_true")
    args = parser.parse_args()
    if not 0<=args.random<=10000:
        parser.error("--random must be in 0..10000")
    try:
        import z3
    except (ImportError,OSError):
        z3 = None
    if not z3 and args.require_smt:
        parser.error("missing Z3 Python bindings")
    args.work_dir = args.work_dir.resolve()
    args.work_dir.mkdir(parents=True,exist_ok=False)
    rng = random.Random(args.seed)
    corpus = directed()
    for i in range(args.random):
        corpus[f"random-{i}"] = generate(rng)
    oracle = [(x,EDGES[-i-1]) for i,x in enumerate(EDGES)]
    oracle += [(rng.getrandbits(32),rng.getrandbits(32)) for _ in range(65)]
    report = dict(seed=args.seed,random=args.random,compiler=args.compiler,
                  smt=z3.get_version_string() if z3 else "unsupported",backends={})
    previous = None
    for backend in ("llvm","c") if args.backend=="both" else [args.backend]:
        observed,summary = exercise(args,backend,corpus,oracle,z3)
        if previous is not None:
            assert previous==observed,"backend output or deterministic statistics changed"
        previous = observed
        report["backends"][backend] = summary
        (args.work_dir/"summary.json").write_text(json.dumps(report,indent=2)+"\n")
        print(backend,summary,flush=True)


if __name__=="__main__":
    main()
