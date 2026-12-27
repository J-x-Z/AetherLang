"""Force verified u32 labels through ACX devices, including a host bridge."""
from array import array
from contextlib import ExitStack
import ctypes as ct
import hashlib

from ac_abi import I, Step, Stats, plain
from ac_reference import compare, inputs
from ac_verify import Device


def labels(rt, kit, work, report):
    graph = report["graph"]
    assert [node["function"] for node in graph] == ["remap_bits", "imag_lane"]
    budget = 16 << 20
    n = 4097
    x, y = inputs(n, 519, False)
    expected = array("I", ((2 * (((a << 1) | (a >> 31)) ^ b) + 1) & 0xffffffff
                            for a, b in zip(x, y)))
    devices = {}
    plans = []
    with ExitStack() as stack:
        for domain, filename in ((1, "metal.dylib"), (2, "vulkan.so")):
            kernels = [next((c for c in report["candidates"] if c["verified"]
                             and c["domain"] == domain and c["functions"] == [node["function"]]), None)
                       for node in graph]
            if not all(kernels):
                continue
            objects = [work/c["object"] for c in kernels]
            for path, c in zip(objects, kernels):
                assert hashlib.sha256(path.read_bytes()).hexdigest() == c["sha256"]
            dev = stack.enter_context(Device(rt, domain, kit/"runtime/device"/filename, objects[0], budget))
            devices[domain] = dev, kernels, (0, dev.load(objects[1]))
        handles = [devices[d][0].session if d in devices else None for d in (1, 2)]
        for left in devices:
            for right in devices:
                pair = (left, right)
                steps = (Step*2)(*(Step(node["x"], node["y"], d, 0, devices[d][2][i], 3, None)
                                   for i, (node, d) in enumerate(zip(graph, pair))))
                error = I()
                prepare = rt.lib.acx_prepare
                assert not prepare(steps, 2, 2, n, budget, None, None, ct.byref(error)) and error.value == -108
                assert not prepare(steps, 2, 2, 4194241, budget, *handles, ct.byref(error)) and error.value == -105
                before = {d: dev.stats()["passes"] for d, (dev, _, _) in devices.items()}
                session = prepare(steps, 2, 2, n, budget, *handles, ct.byref(error))
                assert session and not error.value
                try:
                    a, b = x.buffer_info()[0], y.buffer_info()[0]
                    buf = ct.create_string_buffer(4*n + 2)
                    dst = ct.addressof(buf)+1
                    assert rt.lib.acx_run(session, a, b, a+1, n) == -106
                    assert not rt.lib.acx_run(session, a, b, dst, n)
                    result = compare(expected, array("I", buf.raw[1:-1]), False, 0)
                    assert not buf.raw[0] and not buf.raw[-1]
                    stats = Stats()
                    assert not rt.lib.acx_stats(session, ct.byref(stats))
                    assert stats.runs == 1 and stats.calls == 0 and stats.dispatches == 2
                    assert stats.uploaded == n*8*len(set(pair)) and stats.downloaded == n*4*len(set(pair))
                finally:
                    rt.lib.acx_close(session)
                passes = {}
                for d, (dev, kernels, _) in devices.items():
                    after = dev.stats()
                    assert not after["buffers"] and not after["pending"]
                    count = after["passes"]-before[d]
                    assert count == pair.count(d)
                    passes[kernels[0]["backend"]] = count
                plans.append(dict(ids=[devices[d][1][i]["id"] for i, d in enumerate(pair)],
                                  passes=passes, stats=plain(stats), verification=result))
    return plans
