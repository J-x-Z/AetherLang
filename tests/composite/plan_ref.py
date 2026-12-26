"""Small-graph reference: enumerate compositions and sweep allocation intervals."""
from itertools import chain

X, NONE, Y = 0xffffffff, 0xfffffffe, 0xfffffffd


def paths(nodes, candidates):
    # This generator is for fixtures with validated candidates only. Fusion
    # is legal if each intermediate has precisely the next node as its reader.
    table = [[] for _ in nodes]
    for k in candidates:
        first, end = k.node, k.node+k.span
        if k.span > 1:
            if any(nodes[i].flags & 2 for i in range(first, end)):
                continue
            if any(nodes[i].flags & 1 or nodes[i+1].x != i or
                   any(i in (v.x, v.y) for v in nodes[i+2:]) for i in range(first, end-1)):
                continue
        table[first].append(k)

    def visit(i):
        if i == len(nodes):
            yield []
        else:
            for k in table[i]:
                for suffix in visit(i+k.span):
                    yield [k, *suffix]
    return visit(0)


def score(cfg, nodes, sequence, transfers):
    """Independent event timeline, never consult the native planner."""
    def ceil(n, d):
        return (n+d-1)//d

    costs = dict(transfers=0, transfer_ns=0, energy_pj=0, switches=0)
    domain = {X: cfg.input_domain, Y: cfg.input_domain}
    sizes = {X: cfg.x_bytes, Y: cfg.y_bytes}
    for i, node in enumerate(nodes):
        sizes[i] = node.bytes
        for key in (node.x, node.y):
            if key in (X, Y) and not sizes[key]:
                sizes[key] = node.bytes
    available = list(cfg.queue_ns)
    busy = [0, 0, 0]
    ready = {(arg, cfg.input_domain): 0 for arg in (X, Y)}
    last_use, alloc = {}, []
    gate, compile_ns, previous = 0, 0, None
    timeline = []

    def ensure(key, target):
        nonlocal gate
        if (key, target) not in ready:
            src = domain[key]
            start = max(gate, ready[key, src])
            edge = transfers[src*3+target]
            kib = ceil(sizes[key], 1024)
            time = edge.fixed_ns+kib*edge.ns_per_kib
            gate = start+time
            ready[key, target] = gate
            alloc.append((start, key, sizes[key]))
            costs["transfers"] += 1
            costs["transfer_ns"] += time
            costs["energy_pj"] += kib*edge.pj_per_kib
        return ready[key, target]

    for k in sequence:
        dst = k.domain
        i, j = k.node, k.node+k.span-1
        deps = dict.fromkeys(x for x in chain.from_iterable((v.x, v.y) for v in nodes[i:j+1])
                             if x != NONE and not i <= x <= j)
        t0 = costs["transfer_ns"]
        arrivals = [ensure(key, dst) for key in deps]
        start = max(gate, available[dst], *arrivals)
        duration = k.ns+k.dispatch_ns
        finish = start+duration
        available[dst] = finish
        busy[dst] += duration
        gate = start if cfg.flags & 2 else finish
        compile_ns += ceil(k.compile_ns, cfg.compile_divisor or 1)
        costs["energy_pj"] += k.energy_pj
        costs["switches"] += int(previous is not None and dst != previous)
        previous = dst
        for key in deps:
            last_use[key] = max(last_use.get(key, 0), finish)
        domain[j], ready[j, dst] = dst, finish
        # Negative keys are per-operation scratch allocations.
        scratch = -j-1
        alloc += [(start, j, sizes[j]), (start, scratch, k.scratch)]
        last_use[j] = last_use[scratch] = finish
        timeline.append((start, finish, costs["transfer_ns"]-t0))

    outputs = [i for i, v in enumerate(nodes) if v.flags & 1 or i+1 == len(nodes)]
    for key in outputs:
        ensure(key, cfg.output_domain)
        last_use[key] = float("inf")
    latency = max([gate, *ready.values()])+compile_ns
    period = (max(*busy, costs["transfer_ns"])+compile_ns) if cfg.flags & 2 else latency
    # An interval is live from allocation until its last consumer finishes.
    peak = max(sum(n for a, key, n in alloc if a <= time < last_use[key]) for time, _, _ in alloc)
    if cfg.memory_limit and peak > cfg.memory_limit or cfg.deadline_ns and latency > cfg.deadline_ns:
        return None
    energy = costs["energy_pj"]
    weights = (cfg.latency_weight, cfg.energy_weight, cfg.memory_weight)
    if not any(weights):
        weights = (1, 0, 1)
    weighted = sum(x*y for x, y in zip(weights, (latency, energy, ceil(peak, 1024))))
    cost = [latency, period, peak, energy, weighted, latency, latency][cfg.objective]
    costs.update(cost=cost, latency_ns=latency, period_ns=period, peak=peak, groups=len(sequence))
    ids = [0 for _ in nodes]
    for k in sequence:
        ids[k.node] = k.id
    return (cost, latency, peak, energy, costs["switches"], ids), costs, timeline


def best(cfg, nodes, candidates, transfers):
    scores = (score(cfg, nodes, path, transfers) for path in paths(nodes, candidates))
    return min((s for s in scores if s is not None), key=lambda s: s[0], default=None)
