"""Replay kernel for a bounded fragment of aether.checked.1.

A value is (atom, mathematical offset). The zone records upper bounds
atom_i - atom_j <= d[i][j], with atom 0 fixed at zero. Operations that
might wrap lose their affine identity. No unknown condition proves a goal.
"""
from dataclasses import dataclass

VERSION = "zone-1"
INF = float("inf")
COMPLEMENT = {60: 260, 62: 259, 259: 62, 260: 60, 257: 258, 258: 257}


class Unknown(Exception):
    def __init__(self, node, reason):
        self.node = node
        super().__init__(reason)


def limits(t):
    if t == 1:
        return 0, 1
    if 2 <= t <= 9:
        bits = 8 << ((t - 2) // 2)
        return (0, 2**bits - 1) if t & 1 else (-(2**(bits-1)), 2**(bits-1)-1)
    raise ValueError("unsupported scalar type")


def const(v):
    return 0, v


@dataclass(frozen=True)
class Array:
    length: int


class Zone:
    def __init__(self):
        self.env = {}
        self.d = [[0]]
        self.products = {}

    def copy(self):
        child = Zone()
        child.env = self.env.copy()
        child.d = [row[:] for row in self.d]
        child.products = self.products.copy()
        return child

    def fresh(self, n, lo=None, hi=None):
        if n["t"] == 14:
            return Array(n["len"])
        if not 1 <= n["t"] <= 9:
            raise Unknown(n, "non-integer, raw pointer or external storage")
        a, b = limits(n["t"])
        lo, hi = max(a, a if lo is None else lo), min(b, b if hi is None else hi)
        if lo > hi or len(self.d) >= 96:
            raise Unknown(n, "invalid interval or atom budget")
        if lo == hi:
            return const(lo)
        size = len(self.d)
        row = [hi + self.d[0][j] for j in range(size)]
        for r in self.d:
            r.append(r[0] - lo)
        self.d.append(row+[0])
        return size, 0

    def upper(self, x, y):
        return self.d[x[0]][y[0]] + x[1] - y[1]

    def interval(self, x):
        return -self.upper(const(0), x), self.upper(x, const(0))

    def constrain(self, a, b, delta):
        # Add a-b <= delta to an already transitively closed zone.
        i, j, c = a[0], b[0], delta - a[1] + b[1]
        if self.d[j][i] + c < 0:
            return False
        if self.d[i][j] > c:
            left = [row[i]+c for row in self.d]
            right = self.d[j][:]
            for cost, row in zip(left, self.d):
                for k, distance in enumerate(right):
                    row[k] = min(row[k], cost + distance)
        return True

    def refine(self, a, op, b):
        if op in (62, 260):
            return self.refine(b, 60 if op==62 else 259, a)
        if op == 257:
            return self.constrain(a,b,0) and self.constrain(b,a,0)
        if op == 258:
            if self.upper(a,b) <= 0:
                return self.constrain(a,b,-1)
            if self.upper(b,a) <= 0:
                return self.constrain(b,a,-1)
            return True  # conservative convex hull
        return self.constrain(a,b,-1 if op==60 else 0)


def traverse(root):
    stack = [root]
    while stack:
        n = stack.pop()
        yield n
        for key in ("x","y","z"):
            if key in n:
                stack.append(n[key])
        stack.extend(n.get("args", []))
        stack.extend(n.get("body", []))


class Kernel:
    def __init__(self, func):
        self.func = func
        self.steps = 0
        self.checked = []
        self.returns = 0

    def tick(self,n):
        self.steps += 1
        if self.steps > 6000:
            raise Unknown(n, "verification step budget")

    def claim(self, n, rule, **details):
        item = {"id":n["id"],"line":n.get("line"),"column":n.get("column"),"rule":rule,**details}
        self.checked.append(item)

    def arithmetic(self, n, z, a, b):
        lo,hi = limits(n["t"])
        x,y = z.interval(a)
        u,v = z.interval(b)
        op = n["op"]
        if op == 43:
            l,h = x+u,y+v
        elif op == 45:
            l,h = -z.upper(b,a),z.upper(a,b)
        elif op == 42:
            bounds = [x*u,x*v,y*u,y*v]
            l,h = min(bounds),max(bounds)
        elif op in (47,37):
            if u<=0<=v or lo<0 and x<=lo<=y and u<=-1<=v:
                raise Unknown(n, "division trap not excluded")
            self.claim(n,"defined-division")
            return z.fresh(n)
        else:
            raise Unknown(n,"unmodelled arithmetic")
        if not lo<=l<=h<=hi:
            return z.fresh(n)  # unknown modulo result is still in machine range
        self.claim(n,"no-wrap",bounds=[l,h])
        if l==h:
            return const(l)
        if op in (43,45) and u==v:
            return a[0], a[1]+(u if op==43 else -u)
        if op==43 and x==y:
            return b[0], b[1]+x
        if op==42:
            key = tuple(sorted((a,b)))
            if key not in z.products:
                z.products[key] = z.fresh(n,l,h)
            return z.products[key]
        return z.fresh(n,l,h)

    def expr(self, n, z):
        self.tick(n)
        k = n["k"]
        if k==25 and n.get("ref") in z.env:
            return z.env[n["ref"]]
        if k in (22,26,51) and 1<=n["t"]<=9:
            a,b = limits(n["t"])
            return const((n["v"]-a)%(b-a+1)+a)
        if k==19:
            base = self.expr(n["x"],z)
            if not isinstance(base,Array):
                raise Unknown(n,"raw index requires caller lifetime and allocation evidence")
            l,h=z.interval(self.expr(n["y"],z))
            if l<0 or h>=base.length:
                raise Unknown(n, "index outside established range")
            self.claim(n,"index",bounds=[l,h],extent=base.length)
            return z.fresh(n)
        if k==16 and 2<=n["t"]<=9:
            return self.arithmetic(n,z,self.expr(n["x"],z),self.expr(n["y"],z))
        if k==20 and 2<=n["t"]<=9:
            value=self.expr(n["x"],z)
            l,h=z.interval(value)
            lo,hi=limits(n["t"])
            return value if lo<=l<=h<=hi else z.fresh(n)
        raise Unknown(n,"unsupported expression or call")

    def branch(self,n,z,truth):
        self.tick(n)
        if n["k"]==17 and n.get("op")==33:
            return self.branch(n["x"],z,not truth)
        if n["k"]==16 and n["op"] in (261,262):
            both = n["op"]==261
            # Short circuit. The right operand may trap on the other path.
            skip=[] if both==truth else self.branch(n["x"],z.copy(),not both)
            for p in self.branch(n["x"],z,both):
                skip.extend(self.branch(n["y"],p,truth))
            return skip
        if n["k"]==16 and n["op"] in COMPLEMENT:
            a,b = self.expr(n["x"],z),self.expr(n["y"],z)
            op = n["op"] if truth else COMPLEMENT[n["op"]]
            return [z] if z.refine(a,op,b) else []
        value=self.expr(n,z)
        return [z] if z.refine(value,257,const(int(truth))) else []

    def require(self,guard,z,rule):
        if self.branch(guard["x"],z.copy(),True):
            raise Unknown(guard,rule+" not entailed")
        self.claim(guard,rule)

    def loop(self,n,z):
        # Verify initiation, then havoc all assigned scalar bindings and
        # check a single inductive step. Other aliases/effects are rejected.
        cond=n["x"]
        if cond["k"]!=32 or len(cond.get("body",[]))!=1:
            raise Unknown(n,"loop needs an explicit invariant")
        seq=cond["body"][0].get("body",[])
        if len(seq)<2 or seq[-1]["k"]!=33 or any(q["k"]!=8 or q.get("op")!=103 for q in seq[:-1]):
            raise Unknown(n,"unsupported loop header")
        for g in seq[:-1]:
            self.require(g,z,"initiation")
        for q in traverse(n):
            if q["k"] in (11,12,15,59):
                raise Unknown(q,"loop transfer or call outside induction fragment")
            if q["k"]==14:
                if q["x"]["k"]!=25:
                    raise Unknown(q,"nonlocal loop mutation")
                if q["x"]["ref"] in z.env:
                    z.env[q["x"]["ref"]]=z.fresh(q["x"])
        heads=[z]
        for g in seq[:-1]:
            heads=[p for h in heads for p in self.branch(g["x"],h,False)]
        exits=[]
        for h in heads:
            exits.extend(self.branch(seq[-1]["x"],h.copy(),False))
            for entering in self.branch(seq[-1]["x"],h,True):
                for after in self.block(n["body"],[entering]):
                    for g in seq[:-1]:
                        self.require(g,after,"preservation")
        return exits

    def stmt(self,n,z):
        self.tick(n)
        k=n["k"]
        if k==6:
            if n.get("flags",0)&1024:
                raise Unknown(n,"unsafe block")
            return self.block(n.get("body",[]),[z])
        if k==7:
            z.env[n["id"]]=self.expr(n["x"],z)
        elif k==14 and n["x"]["k"]==25 and n["x"]["ref"] in z.env:
            key=n["x"]["ref"]
            val=self.expr(n["y"],z)
            z.env[key]=self.arithmetic(n,z,z.env[key],val) if n.get("op") else val
        elif k==8 and n.get("op")==101:
            self.claim(n,"precondition")
            return self.branch(n["x"],z,False)
        elif k==8 and n.get("op")==102:
            self.require(n,z,"postcondition")
        elif k==8:
            yes=self.branch(n["x"],z.copy(),True)
            no=self.branch(n["x"],z,False)
            return self.block(n.get("body",[]),yes)+self.block([n["z"]] if "z" in n else [],no)
        elif k==9:
            return self.loop(n,z)
        elif k==10:
            if "x" in n:
                self.expr(n["x"],z)
            self.returns+=1
            return []
        elif k==13:
            self.expr(n["x"],z)
        else:
            raise Unknown(n,"unmodelled transfer or external effect")
        return [z]

    def block(self,stmts,states):
        for n in stmts:
            states=[after for s in states for after in self.stmt(n,s)]
            if len(states)>128:
                raise Unknown(n,"path budget")
        return states

    def run(self):
        f=self.func
        if not f.get("body") or f.get("flags",0)&2 or f.get("effects",0):
            raise Unknown(f,"external, impure or absent body")
        z=Zone()
        for p in f.get("args",[]):
            z.env[p["id"]]=z.fresh(p)
        tail=self.block(f["body"],[z])
        if not self.returns and not tail:
            raise Unknown(f,"no feasible exit or inconsistent preconditions")
        if not any(c["rule"]!="precondition" for c in self.checked):
            raise Unknown(f,"no local safety claim in this fragment")
        return self.checked
