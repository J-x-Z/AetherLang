"""Small executable specification for the post-ownership Core subset.

No FFI, general unsafe memory, host callbacks or dynamic code. Trusted typing
and borrow checking precede this evaluator. All exits follow the compiler's
explicit cleanup edges. Fuel exhaustion is not a trap or a proof.
"""
from dataclasses import dataclass
import itertools
import operator
import time
from kernel import Unknown, limits, read_array_type, traverse


class Trap(Exception):
    def __init__(self, n, reason):
        self.node = n
        super().__init__(reason)


class Excluded(Exception):
    """The outer function's precondition did not hold."""


class Exit(Exception):
    def __init__(self, k, value):
        self.kind, self.value = k, value


@dataclass
class Cell:
    value: object
    live: bool = True


@dataclass(frozen=True)
class Ref:
    cell: Cell
    mutable: bool


def copy_value(v):
    # Values are copied. A reference always addresses the original place.
    if isinstance(v, dict):
        return {k: Cell(copy_value(c.value), c.live) for k,c in v.items()}
    if isinstance(v, list):
        return [Cell(copy_value(c.value), c.live) for c in v]
    return v


def external(v):
    if isinstance(v, dict):
        return {k: external(c.value) for k,c in v.items()}
    if isinstance(v, list):
        return [external(c.value) for c in v]
    if isinstance(v, Ref):
        raise ValueError("references cannot escape the reference machine")
    return v


def wrap(t, x):
    a,b = limits(t)
    return a+(x-a)%(b-a+1)


def argument(n, x):
    layout=read_array_type(n)
    if layout:
        # Each supplied array owns separate backing storage for this call.
        # The function only receives a shared reference to that storage.
        value=argument({"t":14,"len":layout[0],"inner":layout[1]},x)
        return Ref(Cell(value),False)
    if n["t"]==14 and n["len"]<=4096 and isinstance(x, list) and len(x)==n["len"]:
        return [Cell(argument({"t":n["inner"]}, v)) for v in x]
    if 1<=n["t"]<=9 and type(x) in (int,bool):
        a,b=limits(n["t"])
        if a<=x<=b:
            return int(x)
    raise Unknown(n,"argument must be representable in its declared type")


OPS = {43:operator.add, 45:operator.sub, 42:operator.mul, 38:operator.and_,
       124:operator.or_, 94:operator.xor, 60:operator.lt, 62:operator.gt,
       257:operator.eq, 258:operator.ne, 259:operator.le, 260:operator.ge}


def binary(n,a,b):
    op,t = n["op"], n["t"]
    if not 1<=t<=9 or type(a)!=int or type(b)!=int:
        raise Unknown(n,"non-integer operation")
    if op in OPS:
        return wrap(t, int(OPS[op](a,b)))
    if op in (47,37):
        if b==0 or (t%2==0 and a==limits(t)[0] and b==-1):
            raise Trap(n,"integer division")
        q=abs(a)//abs(b)*(-1 if (a<0)!=(b<0) else 1)
        return q if op==47 else a-b*q
    if op in (263,264):
        b%=8<<((t-2)//2)
        return wrap(t,a<<b if op==263 else a>>b)
    raise Unknown(n,"unsupported binary operator")


class Machine:
    def __init__(self, ir, fuel=4096, deadline=None):
        self.deadline=deadline
        self.funcs={f["id"]:f for f in ir["functions"]}
        self.fuel, self.depth = fuel, 0
        self.events=[]

    def step(self,n):
        self.fuel-=1
        if self.deadline is not None and self.fuel%256==0 and time.monotonic()>=self.deadline:
            raise TimeoutError("reference execution budget exhausted")
        if self.fuel<0:
            raise Unknown(n,"reference fuel exhausted")

    def run(self,f,args):
        if not isinstance(args,(list,tuple)):
            raise ValueError("arguments must be a JSON array")
        if len(args)!=len(f.get("args",[])):
            raise ValueError("argument count mismatch")
        values=[argument(n,x) for n,x in zip(f.get("args",[]),args)]
        return external(self.call(f,values))

    def call(self,f,values):
        if not f.get("body") or f.get("flags",0)&2 or self.depth>=32:
            raise Unknown(f,"call depth, extern or missing body")
        if len(values)!=len(f.get("args",[])):
            raise Unknown(f,"unmodelled ABI")
        self.depth+=1
        env={p["id"]:Cell(v) for p,v in zip(f.get("args",[]),values)}
        if f.get("flags",0)&2048:
            self.events.append({"drop":f["name"],"args":[external(x) for x in values]})
        try:
            self.block(f["body"],env)
            if f.get("t"):
                raise Unknown(f,"missing return value")
        except Exit as e:
            if e.kind!=10:
                raise Unknown(f,"malformed control transfer")
            return e.value
        finally:
            for c in env.values():
                c.live=False
            self.depth-=1

    def place(self,n,env,write=False):
        self.step(n)
        k=n["k"]
        if k==25 and n.get("ref") in env:
            c=env[n["ref"]]
        elif k==17 and n.get("op")==42:
            r=self.expr(n["x"],env)
            if not isinstance(r,Ref) or (write and not r.mutable):
                raise Unknown(n,"pointer or non-exclusive write")
            c=r.cell
        elif k in (18,19):
            x=n["x"]
            if x["k"] in (25,18,19) or (x["k"]==17 and x.get("op")==42):
                base=self.place(x,env,write).value
            else:
                base=self.expr(x,env)
            if isinstance(base,Ref):
                if not base.cell.live or (write and not base.mutable):
                    raise Unknown(n,"invalid member borrow")
                base=base.cell.value
            if k==18 and isinstance(base,dict) and n.get("name") in base:
                c=base[n["name"]]
            elif k==19 and isinstance(base,list):
                i=self.expr(n["y"],env)
                if i<0 or i>=len(base):
                    raise Trap(n,"index out of range")
                c=base[i]
            else:
                raise Unknown(n,"unbounded access or external layout")
        else:
            raise Unknown(n,"unknown place")
        if not c.live and not (write and k==25):
            raise Unknown(n,"expired borrow or use after move")
        return c

    def expr(self,n,env):
        self.step(n)
        k,t,op=n["k"],n.get("t",0),n.get("op")
        if k in (22,26,51) and 1<=t<=9:
            return wrap(t,n["v"])
        if k in (25,18,19) or k==17 and op==42:
            c=self.place(n,env)
            if t==22:
                c.live=False
                self.events.append({"move":n.get("name","place"),"id":n["id"]})
                return c.value
            return copy_value(c.value)
        if k==16:
            a=self.expr(n["x"],env)
            if op==261:
                return int(bool(a) and bool(self.expr(n["y"],env)))
            if op==262:
                return int(bool(a) or bool(self.expr(n["y"],env)))
            return binary(n,a,self.expr(n["y"],env))
        if k==17:
            if op==38 and t in (20,21):
                return Ref(self.place(n["x"],env,t==21),t==21)
            if op in (45,33,126) and 1<=t<=9:
                x=self.expr(n["x"],env)
                return wrap(t, -x if op==45 else int(not x) if op==33 else ~x)
        if k==20:
            if 2<=t<=9 and 1<=n["x"]["t"]<=9:
                return wrap(t,self.expr(n["x"],env))
            if t==22 and n["x"].get("t")==13:
                return self.expr(n["x"],env)
        if k==15 and n.get("ref") in self.funcs:
            return self.call(self.funcs[n["ref"]],[self.expr(v,env) for v in n.get("args",[])])
        if k==28:
            return {v["name"]:Cell(self.expr(v["x"],env)) for v in n.get("args",[])}
        if k in (29,30) and 0<=n["len"]<=4096 and 1<=n.get("inner",0)<=9:
            if k==30:
                x=self.expr(n["x"],env)
                return [Cell(x) for _ in range(n["len"])]
            return [Cell(self.expr(v,env)) for v in n.get("args",[])]
        if k==32:
            try:
                self.block(n["body"],env)
            except Exit as e:
                if e.kind!=33:
                    raise
                return e.value
            if not t:
                return None
        if k==35:
            return None
        if k==56 and op==1:
            raise Trap(n,"explicit trap")
        raise Unknown(n,"expression outside reference subset")

    def block(self,seq,env):
        locals_=[]
        try:
            for n in seq:
                self.step(n)
                k=n["k"]
                if k==6:
                    self.block(n.get("body",[]),env)
                elif k==7 and "x" in n:
                    env[n["id"]]=Cell(self.expr(n["x"],env))
                    locals_.append(n["id"])
                elif k==14:
                    c=self.place(n["x"],env,True)
                    old=c.value
                    value=self.expr(n["y"],env)
                    c.value=binary(n,old,value) if n.get("op") else value
                    c.live=True
                elif k==8:
                    if self.expr(n["x"],env):
                        if n.get("op")==101 and self.depth==1:
                            raise Excluded()
                        if n.get("op") in (101,102,103):
                            raise Trap(n,{101:"callee precondition",102:"postcondition",103:"loop invariant"}[n["op"]])
                        self.block(n.get("body",[]),env)
                    elif "z" in n:
                        self.block([n["z"]],env)
                elif k==9:
                    while self.expr(n["x"],env):
                        try:
                            self.block(n["body"],env)
                        except Exit as e:
                            if e.kind==11:
                                break
                            if e.kind!=12:
                                raise
                elif k in (10,11,12,33):
                    raise Exit(k,self.expr(n["x"],env) if "x" in n else None)
                elif k==13:
                    self.expr(n["x"],env)
                elif k==56 and n.get("op")==1:
                    raise Trap(n,"explicit trap")
                else:
                    raise Unknown(n,"statement outside reference subset")
        finally:
            for key in locals_:
                env.pop(key).live=False


def witness(ir,f,limit=512):
    """Search a small boundary-biased grid. No result implies nothing."""
    points=[0,1,2,7,8,9,31,32,33,-1]
    for n in traverse(f):
        if n["k"] in (22,51):
            points.extend([n["v"],n["v"]-1,n["v"]+1])
    domains=[]
    for p in f.get("args",[]):
        if 1<=p["t"]<=9:
            lo,hi=limits(p["t"])
            domains.append(list(dict.fromkeys([x for x in [0,1,lo,hi,hi-1]+points if lo<=x<=hi]))[:24])
        elif p["t"]==14 and p["len"]<=64 and 1<=p.get("inner",0)<=9:
            domains.append([[0]*p["len"]])
        elif (layout:=read_array_type(p)) and layout[0]<=64:
            domains.append([[0]*layout[0]])
        else:
            return None
    if len(domains)>8:
        return None
    for args in itertools.islice(itertools.product(*domains),limit):
        try:
            Machine(ir,1024).run(f,args)
        except Excluded:
            continue
        except (Unknown,RecursionError):
            continue
        except Trap as t:
            return {"args":list(args),"trap":str(t),"id":t.node["id"],
                    "line":t.node.get("line"),"column":t.node.get("column")}
    return None
