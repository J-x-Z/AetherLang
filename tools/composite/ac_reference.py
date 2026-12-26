"""Independent checked-tree evaluator and strict, bit-oriented AC1 comparisons."""
from array import array
import math
import operator
import random
import re
import struct
from ac_abi import X, Y

SYMBOL = re.compile(r"[A-Za-z_][A-Za-z_0-9]{0,62}\Z", re.ASCII)
U32 = (1 << 32) - 1
BINARY = {43:operator.add,45:operator.sub,42:operator.mul,38:operator.and_,
          124:operator.or_,94:operator.xor,263:operator.lshift,264:operator.rshift}


def validate_graph(raw):
    if not isinstance(raw,list) or not 1<=len(raw)<=128:
        raise ValueError("expected 1..128 graph nodes")
    graph=[]
    def source(q):
        if q=="x": return X
        if q=="y": return Y
        if type(q) is int and 0<=q<len(graph): return q
        raise ValueError("graph reference must be x, y or an earlier node index")
    for i,node in enumerate(raw):
        if isinstance(node,str):
            node={"function":node}
        if (not isinstance(node,dict) or set(node)-{"x","y","function","no_fuse"} or
            not isinstance(node.get("function"),str) or not SYMBOL.fullmatch(node["function"]) or
            type(node.get("no_fuse",False)) is not bool):
            raise ValueError("invalid pointwise node %d"%i)
        graph.append(dict(function=node["function"],x=source(node.get("x",i-1 if i else "x")),
                          y=source(node.get("y","y")),no_fuse=node.get("no_fuse",False)))
    reached={len(graph)-1}
    for i in reversed(range(len(graph))):
        if i not in reached:
            raise ValueError("unreachable node %d"%i)
        reached.update((graph[i]["x"],graph[i]["y"]))
    return graph


def chains(graph, max_span):
    """Yield reusable chains. Only external Y is shared inside a composition."""
    final={}
    for i,v in enumerate(graph):
        final[v["x"]]=final[v["y"]]=i
    out={}
    for span in range(1,min(max_span,len(graph))+1):
        for i in range(len(graph)+1-span):
            group=graph[i:i+span]
            if span>1 and (any(v["no_fuse"] for v in group) or any(
                q["x"]!=j-1 or final[j-1]!=j or q["y"]!=group[0]["y"]
                for j,q in enumerate(group[1:],i+1))):
                continue
            key=tuple(n["function"] for n in group)
            out.setdefault(key,[]).append(i)
    return out


def f32(x):
    try:
        return struct.unpack("=f",struct.pack("=f",x))[0]
    except OverflowError:
        return math.copysign(math.inf,x)


def as_float(word):
    return struct.unpack("=f",struct.pack("=I",word))[0]


def bits(x):
    return struct.unpack("=I",struct.pack("=f",x))[0]


def binary(fp, op, a, b):
    if op not in BINARY or (fp and op not in (43,45,42)) or (op in (263,264) and not 0<=b<=31):
        raise ValueError("operator or shift is outside the AC1 contract")
    value=BINARY[op](a,b)
    return f32(value) if fp else value&U32


class Reference:
    """Interpret name bindings in the original checked tree, not optimized nodes."""
    def __init__(self,checked,graph):
        if checked["format"]!="aether.checked.1" or len(checked["modules"])!=1:
            raise ValueError("AC1 expects one standalone Core module")
        self.functions={f["name"]:f for f in checked["functions"]}
        if len(self.functions)!=len(checked["functions"]):
            raise ValueError("ambiguous pointwise function")
        types={self.functions.get(v["function"],{}).get("t") for v in graph}
        if types not in ({7},{10}):
            raise ValueError("use one shared element type u32 or f32 for the graph")
        self.fp=10 in types
        self.kind=1 if self.fp else 2
        self.graph=graph
        self.dtype="f32" if self.fp else "u32"

    def read(self,v,names):
        k=v["k"]
        if k==25: return names[v["ref"]]
        if k==22 and not self.fp: return v["v"]
        if k==23 and self.fp: return f32(float(v["name"]))
        if k==16: return binary(self.fp,v["op"],self.read(v["x"],names),self.read(v["y"],names))
        raise ValueError("cannot evaluate expression kind %d"%k)

    def call(self,name,x,y):
        f=self.functions[name]
        args=f["args"]
        if f["effects"] or f.get("flags")!=8 or len(args)!=2:
            raise ValueError("only pure public two-argument functions are tunable")
        env={args[0]["id"]:x,args[1]["id"]:y}
        for stmt in f["body"][0]["body"]:
            if stmt["k"]==7: env[stmt["id"]]=self.read(stmt["x"],env)
            elif stmt["k"]==10: return self.read(stmt["x"],env)
            else: raise ValueError("only immutable local values and a return are supported")
        raise ValueError("a pointwise kernel must return a value")

    def execute(self,x,y,names=None):
        if self.fp:
            x,y=as_float(x),as_float(y)
        if names:
            for name in names: x=self.call(name,x,y)
        else:
            values={X:x,Y:y}
            for i,v in enumerate(self.graph):
                values[i]=self.call(v["function"],values[v["x"]],values[v["y"]])
            x=values[i]
        return bits(x) if self.fp else x

    def vector(self,x,y,names=None):
        return array("I",(self.execute(a,b,names) for a,b in zip(x,y)))

    def check_dag(self,dag,names,x,y):
        if dag["type"]!=self.dtype or dag["format"]!="aether.composite.1":
            raise ValueError("checked and lowered types differ")
        actual=array("I")
        for a,b in zip(x,y):
            values=[]
            for op,l,r,v in dag["nodes"]:
                if op<=3:
                    z=(a,b,v)[op-1]
                    if self.fp: z=as_float(z)
                else:
                    z=binary(self.fp,(43,45,42,38,124,94,263,264)[op-4],values[l],values[r])
                values.append(z)
            value=values[dag["root"]]
            actual.append(bits(value) if self.fp else value)
        return compare(self.vector(x,y,names),actual,self.fp,0)


EDGES=(0,1,2,3,31,32,255,256,0x7fffffff,U32,0x80000000,0x80000001,0x007fffff,0x00800000,
       0xff800000,0x7f800000,0x7f800001,0x7fc00021,0xffc00001,0x7f7fffff,0xff7fffff,
       0x3f800000,0x3f7fffff,0x3f800001,0xbf800000,0x33800000)


def inputs(n,seed,fp):
    rnd=random.Random(seed)
    def make(shift):
        if fp and n>=64:
            seq=(bits(f32(rnd.uniform(-100,100))) if i%4 else rnd.getrandbits(32) for i in range(n))
        else:
            seq=(rnd.getrandbits(32) for i in range(n))
        data=array("I",seq)
        for i in range(min(n,len(EDGES))):
            data[i]=EDGES[(i+shift)%len(EDGES)]
        return data
    return make(0),make(9)


def compare(want,got,fp,ulp):
    if len(want)!=len(got): raise ValueError("different output lengths")
    rejected=0
    max_ulp=0
    nan_payloads=0
    for i,(a,b) in enumerate(zip(want,got)):
        if a==b: continue
        if fp:
            left,right=as_float(a),as_float(b)
            if math.isnan(left) and math.isnan(right):
                nan_payloads+=1
                continue
            # Preserve both signs of zero and all non-finite classifications.
            if (ulp and left and right and math.isfinite(left) and math.isfinite(right)
                    and (a^b)<0x80000000 and abs(a-b)<=ulp):
                max_ulp=max(max_ulp,abs(a-b))
                continue
        rejected+=1
        raise ValueError("different word %d, expected %08x, got %08x"%(i,a,b))
    return dict(words=len(want),max_ulp=max_ulp,nan_payloads=nan_payloads,
                bitwise=(not max_ulp and not nan_payloads),rejected=rejected)
