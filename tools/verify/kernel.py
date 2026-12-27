"""Replay kernel for a bounded fragment of aether.checked.1.

A value is (atom, mathematical offset). The zone records upper bounds
atom_i - atom_j <= d[i][j], with atom 0 fixed at zero. Operations that
might wrap carry no affine constraints. No unknown condition proves a goal.
"""
from dataclasses import dataclass

VERSION = "zone-4"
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


def unsigned_division_range(op, x, y, u, v):
    """Enclose [x,y] / or % [u,v] with 0 <= x <= y and 0 < u <= v."""
    if op == 47:
        return x // v, y // u
    # Remainder wraps to zero at each multiple. Endpoint residues alone
    # cannot bound the intervening values, even with a constant divisor.
    if y < u:
        return x, y
    return 0, min(y, v - 1)


@dataclass(frozen=True)
class Array:
    # Array values and their read-only views share a snapshot. A second
    # store, or havoc at an inductive head, discards the previous one.
    length: int
    index: tuple | None = None
    value: tuple | None = None


def read_array_type(n):
    if (n.get("t")==20 and n.get("inner")==14 and n.get("array_len",0)>0
            and 1<=n.get("array_element",0)<=9):
        return n["array_len"], n["array_element"]
    return None


@dataclass(frozen=True)
class Shared:
    array: Array
    element: int


class Zone:
    def __init__(self):
        self.env = {}
        self.d = [[0]]
        self.terms = {}

    def copy(self):
        child = Zone()
        child.env = self.env.copy()
        child.d = [row[:] for row in self.d]
        child.terms = self.terms.copy()
        return child

    def fresh(self, n, lo=None, hi=None):
        if n["t"] == 14 and 1 <= n.get("inner", 0) <= 9:
            return Array(n["len"])
        layout = read_array_type(n)
        if layout:
            return Shared(Array(layout[0]),layout[1])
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

    @property
    def differences(self):
        # A guard may establish start <= end *after* i < end-start.
        # Test the original operands in the current path before interpreting
        # machine subtraction as a mathematical equality.
        for (op, t, end, start), value in self.terms.items():
            if op == 45:
                lo, hi = limits(t)
                if lo <= -self.upper(start, end) and self.upper(end, start) <= hi:
                    yield value, end, start

    def sum_facts(self, a, b):
        """Yields bounds on a+b-base using only nonwrapping differences."""
        # Atoms retain their values when a binding is reassigned. A zone
        # copied under a branch can refine the bounds of each term.
        yield a, *self.interval(b)
        yield b, *self.interval(a)
        for d, end, start in self.differences:
            # a+b-end = (a-start)+(b-d), since d=end-start exactly.
            high = min(self.upper(a,start)+self.upper(b,d),
                       self.upper(b,start)+self.upper(a,d))
            low = -min(self.upper(start,a)+self.upper(d,b),
                       self.upper(start,b)+self.upper(d,a))
            yield end, low, high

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


class Call:
    """Project each reachable scalar return onto the caller's original atoms.

    Every upper bound is joined with max, independently, across all exits.
    Never export a callee's locals, array stores, assumptions or fresh ids.
    """
    def __init__(self, site, func, size):
        self.site, self.func = site, func
        self.forward = [-INF] * size
        self.reverse = [-INF] * size
        self.exits = 0

    def record(self, z, value):
        if value is None or isinstance(value, (Array,Shared)):
            raise Unknown(self.site, "expected a scalar return")
        for i in range(len(self.forward)):
            atom = (i, 0)
            self.forward[i] = max(self.forward[i], z.upper(value, atom))
            self.reverse[i] = max(self.reverse[i], z.upper(atom, value))
        self.exits += 1

    def result(self, z):
        if not self.exits:
            raise Unknown(self.site, "no feasible callee return")
        value = z.fresh(self.site, -self.reverse[0], self.forward[0])
        for i, (forward, reverse) in enumerate(zip(self.forward, self.reverse)):
            atom = (i, 0)
            if not (z.constrain(value, atom, forward) and z.constrain(atom, value, reverse)):
                raise Unknown(self.site, "inconsistent call projection")
        return value


class Kernel:
    def __init__(self, func, functions=None):
        self.func = func
        self.functions = functions or {}
        self.calls = []
        self.steps = 0
        self.checked = []
        self.returns = 0

    def tick(self,n):
        self.steps += 1
        if self.steps > 6000:
            raise Unknown(n, "verification step budget")

    def claim(self, n, rule, **details):
        item = {"id":n["id"],"line":n.get("line"),"column":n.get("column"),"rule":rule,**details}
        if self.calls:
            item.update(function=self.calls[-1].func["id"], via=[c.site["id"] for c in self.calls])
        self.checked.append(item)

    def arithmetic(self, n, z, a, b):
        lo,hi = limits(n["t"])
        x,y = z.interval(a)
        u,v = z.interval(b)
        op = n["op"]
        if op == 43:
            l,h = x+u,y+v
            facts = list(z.sum_facts(a,b))
            for base,low,high in facts:
                start,end = z.interval(base)
                l,h = max(l,start+low),min(h,end+high)
        elif op == 45:
            l,h = -z.upper(b,a),z.upper(a,b)
        elif op == 42:
            bounds = [x*u,x*v,y*u,y*v]
            l,h = min(bounds),max(bounds)
        elif op in (47,37):
            if u<=0<=v or lo<0 and x<=lo<=y and u<=-1<=v:
                raise Unknown(n, "division trap not excluded")
            self.claim(n,"defined-division")
            if lo == 0 and 0 <= x <= y <= hi and 0 < u <= v <= hi:
                l,h = unsigned_division_range(op, x, y, u, v)
                self.claim(n,"unsigned-divmod",bounds=[l,h])
                return z.fresh(n, l, h)
            return z.fresh(n)
        else:
            raise Unknown(n,"unmodelled arithmetic")
        # Keys name immutable values, never source bindings. Reassignment
        # and loop havoc cannot reuse a stale identity. Subtraction is ordered.
        left, right = (a, b) if op == 45 or a <= b else (b, a)
        key = (op, n["t"], left, right)
        if not lo <= l <= h <= hi:
            if op != 45:
                return z.fresh(n)
            # Remember only the machine value, with no affine constraints.
            if key not in z.terms:
                z.terms[key] = z.fresh(n)
            return z.terms[key]
        self.claim(n,"no-wrap",bounds=[l,h])
        if key in z.terms:
            value = z.terms[key]
        elif l == h:
            value = const(l)
        elif op in (43, 45) and u == v:
            value = (a[0], a[1] + (u if op == 43 else -u))
        elif op == 43 and x == y:
            value = (b[0], b[1] + x)
        else:
            value = z.fresh(n, l, h)
            z.terms[key] = value
        if op == 43:
            # Even an affine shortcut such as start+1 can refine start:
            # 1 < end-start implies start+1 < end.
            for base, low, high in facts:
                if not (z.constrain(value, base, high) and z.constrain(base, value, -low)):
                    raise Unknown(n, "inconsistent sum projection")
        return value

    def call(self, n, z):
        f = self.functions.get(n.get("ref"))
        if (not f or not f.get("body") or f.get("flags", 0) & 2 or f.get("effects") not in (0,1)
                or f.get("allowed") not in (0,1) or not 1 <= n.get("t", 0) <= 9
                or not any(v["k"] == 8 and v.get("op") in (101, 102) for v in traverse(f))):
            raise Unknown(n, "call requires a contracted pure or read-only scalar function")
        if len(self.calls) >= 8 or f is self.func or any(c.func is f for c in self.calls):
            raise Unknown(n, "recursive call or verification depth budget")
        args, params = n.get("args", []), f.get("args", [])
        if len(args) != len(params):
            raise Unknown(n, "unmodelled call ABI")
        values = [self.expr(a, z) for a in args]
        for p,v in zip(params,values):
            if p.get("t") in (20,21) or isinstance(v,Shared):
                if not isinstance(v,Shared) or read_array_type(p)!=(v.array.length,v.element):
                    raise Unknown(n,"incompatible shared array argument")
        inner = z.copy()
        inner.env = {p["id"]:v for p, v in zip(params, values)}
        frame = Call(n, f, len(z.d))
        self.calls.append(frame)
        try:
            if self.block(f["body"], [inner]):
                raise Unknown(n, "missing callee return")
        finally:
            self.calls.pop()
        result = frame.result(z)
        self.claim(n, "checked-call", callee=f["id"], exits=frame.exits)
        return result

    def index(self, n, z, write=False):
        base = self.expr(n["x"], z)
        if not isinstance(base, Array):
            raise Unknown(n, "raw index requires caller lifetime and allocation evidence")
        index = self.expr(n["y"], z)
        l, h = z.interval(index)
        if l < 0 or h >= base.length:
            raise Unknown(n, "index outside established range")
        self.claim(n, "index-store" if write else "index", bounds=[l,h], extent=base.length)
        return base, index

    def expr(self, n, z):
        self.tick(n)
        k = n["k"]
        if k==25 and n.get("ref") in z.env:
            return z.env[n["ref"]]
        if k in (22,26,51) and 1<=n["t"]<=9:
            a,b = limits(n["t"])
            return const((n["v"]-a)%(b-a+1)+a)
        if k==15:
            return self.call(n,z)
        if k==17 and n.get("op")==38 and n["t"]==20 and n.get("inner")==14:
            src = n["x"]
            if src["k"]==25 and src["t"]==14 and 1<=src.get("inner",0)<=9:
                base = self.expr(src,z)
                if isinstance(base,Array) and base.length==src["len"]:
                    return Shared(base,src["inner"])
            raise Unknown(n,"shared borrow needs a direct fixed-size array")
        if k==17 and n.get("op")==42 and n["t"]==14:
            view = self.expr(n["x"],z)
            if not isinstance(view,Shared) or (view.array.length,view.element)!=(n["len"],n["inner"]):
                raise Unknown(n,"missing shared array layout")
            self.claim(n,"shared-array",extent=n["len"],element=n["inner"])
            return view.array
        if k in (29,30) and n["t"]==14:
            for v in ([n["x"]] if k==30 else n.get("args",[])):
                self.expr(v,z)
            return z.fresh(n)
        if k==19:
            base, index = self.index(n,z)
            if (base.index is not None and z.upper(index,base.index)<=0 and
                    z.upper(base.index,index)<=0):
                self.claim(n,"read-after-write")
                return base.value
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
            if q["k"] in (11,12,59):
                raise Unknown(q,"loop transfer outside induction fragment")
            if q["k"]==14:
                dst=q["x"]
                if dst["k"]==19:
                    dst=dst["x"]
                if dst["k"]!=25:
                    raise Unknown(q,"nonlocal loop mutation")
                if dst["ref"] in z.env:
                    z.env[dst["ref"]]=z.fresh(dst)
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
        elif k==14 and n["x"]["k"]==19 and not n.get("op"):
            dst=n["x"]["x"]
            if dst["k"]!=25 or dst.get("ref") not in z.env:
                raise Unknown(n,"nonlocal array write")
            base, index = self.index(n["x"],z,write=True)
            z.env[dst["ref"]]=Array(base.length,index,self.expr(n["y"],z))
        elif k==8 and n.get("op")==101:
            if self.calls:
                # Only the selected root has caller-supplied hypotheses.
                self.require(n,z,"call-precondition")
                return [z]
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
            value=self.expr(n["x"],z) if "x" in n else None
            if self.calls:
                self.calls[-1].record(z,value)
            else:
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
        if not f.get("body") or f.get("flags",0)&2 or f.get("effects") not in (0,1):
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
