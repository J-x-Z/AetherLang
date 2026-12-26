#!/usr/bin/env python3
"""Check the stored Systems 0.4 measurements offline. No SDK, compilation or device access."""
import argparse
import csv
import hashlib
import json
import struct
from collections import defaultdict
from functools import lru_cache
from itertools import product
from pathlib import Path

from profile import GOALS, select
from lto_checks import oracle

DATA = Path(__file__).resolve().parents[2] / "docs/results/systems04"
BACKENDS = ("c", "llvm")
MASK = 0xffffffff
HASHES = {}
ROWS = {}


def read(name):
    data = (DATA / name).read_bytes()
    if name.endswith((".json", ".csv")):
        data = data.replace(b"\r\n", b"\n")
    HASHES[name] = hashlib.sha256(data).hexdigest()
    return data


def report(name):
    return json.loads(read(name))


def records(name):
    lines = csv.DictReader(read(name).decode("ascii").splitlines())
    rows = [{k: int(v) if v.isdigit() and k != "checksum" else v for k, v in row.items()} for row in lines]
    ROWS[name] = len(rows)
    return rows


def groups(rows, fields, expected, trials, first=0):
    buckets = defaultdict(list)
    for row in rows:
        key = tuple(row[f] for f in fields.split())
        buckets[key].append(row)
    assert set(buckets) == set(expected), fields
    for key, data in buckets.items():
        assert [r["trial"] for r in data] == list(range(first, first+trials)), key
        assert all(r.get("elapsed_ns", 1) > 0 for r in data), key
    return buckets


def pct(values):
    data = sorted(values)
    return {f"p{p}": data[(len(data)*p-1)//100] if data else None for p in (50, 95, 99)}


def queues():
    data = report("queue/queue.json")
    assert not data["quick"] and data["method"]["warmup"] == 1
    assert (data["method"]["trials"], data["method"]["requests"]) == (31, 131072)
    assert data["backends"]["c"]["checks"] == data["backends"]["llvm"]["checks"]
    checksum = (0xabcd9876*128 + 7*sum(range(128))) * 1024
    writes = {}
    for file, engines, batches in (("samples", ("aether", "aether-fixed", "c-direct"), (1, 32)),
                                   ("input", ("generic", "write"), (1, 8, 32))):
        rows = records(f"queue/{file}.csv")
        keys = product(BACKENDS, engines, ("split", "packed"), batches)
        timings = groups(rows, "backend engine format batch", keys, 31)
        for (b, engine, ring, n), samples in timings.items():
            assert all(r["requests"] == 131072 for r in samples)
            q = {p: round(x, 4) for p, x in pct(r["elapsed_ns"]/131072 for r in samples).items()}
            if file == "samples":
                assert all(int(r["checksum"]) == checksum for r in samples)
                stats = {p+"_ns_per_request": x for p, x in q.items()}
                assert dict(engine=engine, format=ring, batch=n, **stats) in data["backends"][b]["summary"]
            else:
                writes[f"{b}/{engine}/{ring}/{n}"] = q
    return dict(read_checksum=checksum, input_ns_per_request=writes)


def devices():
    data = report("device/device.json")
    timings = groups(records("device/mmio.csv"), "backend mode",
                     product(BACKENDS, ("lookup", "static", "c_bank")), 31)
    for (b, mode), samples in timings.items():
        assert all(r["accesses"] == 524288 for r in samples)
        value = pct(r["elapsed_ns"]/524288 for r in samples)["p50"]
        assert data[b]["ns_per_access"][mode] == round(value, 4)
        assert data[b]["rejected"] == 36 and data[b]["devices"]["models"] == 6
    return {b: data[b]["ns_per_access"] for b in BACKENDS}


def ir_and_protocol():
    ir = report("ir/ir.json")
    assert ir["c"] == ir["llvm"]
    assert ir["c"]["ir"] == dict(fields=4096, ops=15, optimized=13, visible=10, budget=59801600)
    assert ir["c"]["region"] == dict(two_processes=1, bytes=4096, transfers=3, rejected=8)
    traces = ir["c"]["traces"]
    assert [t["code"] for t in traces] == [4608, 4352]
    assert all(t["actions"] == [2, 2, 1] and t["projected"]-t["extra"] == 52428800 for t in traces)
    frame = read("protocol/final.apr")
    assert frame == struct.pack("<4sIIHBBIIQQQIIQQIHBxI4x8B", b"APR1", 96, 1196773458, 3, 4, 1, 10, 32,
                                16, 0x1122334455667788, 0, 0, 0, (9 << 32) | 7, (1 << 32)+5,
                                48000, 2, 1, 2, 0, 127, 128, 255, 19, 0, 74, 204)
    data = report("protocol/protocol.json")
    elapsed = {}
    for b in BACKENDS:
        relay, run = data[b]["relay"], data[b]["runtime"]
        assert relay["chain"] == ["c-seed", "cpp", "rust", "swift", "aether", "c"]
        assert relay["sha256"] == HASHES["protocol/final.apr"] and relay["bytes"] == len(frame)
        assert run["frames"] == 20000 and run["message_roundtrips"] == 28 and run["shared_processes"] == 2
        assert run["unix"] and run["tcp_loopback"] and run["ring_elapsed_ns"] > 0
        elapsed[b] = run["ring_elapsed_ns"]/run["frames"]
    return dict(anonymous_reservations=len(traces), relay_bytes=len(frame), ring_ns_per_frame=elapsed)


def capture(name, analysis):
    data = read(name)
    events = []
    offset = batches = 0
    while offset < len(data):
        magic, size, *stats = struct.unpack_from("<4sI22Q4I", data, offset)
        assert magic == b"AVP1" and size >= 200 and (size-200) % 48 == 0
        batches += 1
        assert stats[20] == batches and stats[21] == analysis["workload"]
        assert stats[22] == {"local": 1, "synthetic": 3}[analysis["origin"]] and stats[23] == 1
        events.extend(struct.iter_unpack("<4Q4I", data[offset+200:offset+size]))
        assert stats[19] == len(events)
        offset += size
    assert offset == len(data) and batches == analysis["batches"]
    assert len(events) == stats[16] == analysis["events"] == analysis["exported"]
    assert stats[17] == stats[18] == stats[25] == analysis["dropped"] == analysis["filtered"] == 0
    kinds = [e[4] for e in events]
    assert stats[:16] == analysis["counts"] == analysis["sampled"] == [kinds.count(i) for i in range(16)]
    assert (events[0][0], events[-1][0]) == (analysis["first_ns"], analysis["last_ns"])
    assert all(a[0] <= b[0] for a, b in zip(events, events[1:]))
    assert sum(e[3] for e in events if e[4] == 6) == analysis["device_ns"]
    assert sum(e[4] == 10 and e[2] == 0 for e in events) == analysis["empty_wakes"]


def profiles():
    data = report("profile/profile.json")
    capture("profile/synthetic.avp", data["c"]["synthetic"])
    synthetic = read("profile/synthetic.avt")
    assert struct.unpack_from("<4sIII", synthetic) == (b"AVT1", len(synthetic), 4, 0)
    assert len(synthetic) == 144+4*192
    results = {}
    for b in BACKENDS:
        run = data[b]
        assert run["cross_backend_replay"] and run["synthetic"] == data["c"]["synthetic"]
        assert run["synthetic_sha256"] == HASHES["profile/synthetic.avp"]
        capture(f"profile/{b}/queue.avp", run["analysis"])
        table = read(f"profile/{b}/queue.avt")
        assert struct.unpack_from("<4sIII", table) == (b"AVT1", 1296, 6, 0) and len(table) == 1296
        request = struct.unpack_from("<12Q8I", table, 16)
        assert request == (4352216321, 0, 1, 0, 0, 0, 2000, 100, 0, 0, 0, 0, 3, 1, 1, 0, 2, 64, 3, 576)
        rows = run["local"]["trials"]
        assert len(rows) == 6
        for i, r in enumerate(rows):
            t = struct.unpack_from("<10IQ2I6Q2I10Q", table, 144+192*i)
            assert t[0] == i+1 == r["id"] and t[9:14] == (1, request[0], 1, 3, 576)
            assert t[13:18] == tuple(r[k] for k in ("jobs", "elapsed_ns", "p50_ns", "p95_ns", "p99_ns"))
            assert t[18:21] == (0, 561, 0)  # No metered energy. Four known cost components.
            assert t[21:] == (r["cpu_ns"], 0, 0, 0, r["wakeups"], r["signals"], 0, 0, 0, r["idle_ns"])
        choices = {goal: select(rows, goal)[0] for goal in GOALS}
        assert choices == run["goals"] and list(choices.values()) == run["local"]["selected"]
        o = run["overhead"]
        for label, elapsed, count in (("count", "counter", "counter"), ("record", "full", "record"),
                                      ("period16", "period16", "record")):
            assert o[label+"_ns_per_call"] == o[elapsed+"_ns"]/o[count+"_calls"]
        results[b] = dict(events=run["analysis"]["events"], goals=choices, cost="model")
    return results


@lru_cache(maxsize=31)
def dx_checksum(trial):
    # examples/systems/dx/workflow.h uses uint32 arithmetic and a uint64 rolling hash.
    phase = trial+1
    total = 0
    for i in range(65543):
        a, b = i*0xa83d4c95+phase, i*0x9e3779b9 ^ phase
        x = (((a*7+0x12345678+phase*17) ^ b) & 0xfffffff7) >> 3
        y = ((((x+i)*5+(0x10203040 ^ phase)) ^ b) & 0xe0f7ffff) >> 3
        total = (total*65599 + min((y+i)//7, 0x2ffffff)) & 0xffffffffffffffff
    return f"{total:016x}"


def dx(folder="dx", segmented=False):
    data = report(folder+"/dx.json")
    assert data["backends"]["c"] == data["backends"]["llvm"]
    assert data["backends"]["llvm"]["fallbacks"] == 35
    assert data["trials"] == 31 and data["warmups"] == 1 and data["count"] == 65543
    assert "metal" in data["hardware"]
    devices = tuple(data["hardware"])
    assert set(devices)==({"metal"} if folder=="dx-pilot" else {"metal","vulkan"})
    keys = product(devices, (0, 1), (0, 1))
    timings = groups(records(folder+"/samples.csv"), "device specialized optimized", keys, 31)
    metal = data["hardware"]["metal"]
    encoding = metal.get("encoding", "drain")  # Original reports predate the marker.
    assert encoding in ("drain", "segmented"), encoding
    assert (encoding=="segmented")==segmented
    if folder=="dx-segmented":
        assert "RAW/WAR/WAW" in metal["barrier_checks"]
    assert ("drain_summary" in metal) == (encoding == "segmented")
    if encoding == "segmented":
        controls = product(("metal-drain",), (0, 1), (0, 1))
        timings.update(groups(records(folder+"/metal-drain.csv"), "device specialized optimized", controls, 31))
    hashes = [dx_checksum(i) for i in range(31)]
    result = {}
    for (dev, spec, opt), samples in timings.items():
        submits = 1 if opt else 3
        drain = dev == "metal-drain" or (dev == "metal" and encoding == "drain")
        physical = 4 if drain else submits
        stats = dict(specialized=spec, optimized=opt, physical_submits=physical)
        for r in samples:
            assert r["dispatches"] == 4 and r["logical_submits"] == submits and r["commands"] == 13-2*opt
            assert r["physical_submits"] == physical and r["wall_ns"] > 0 and r["gpu_ns"] >= 0
            assert r["checksum"] == hashes[r["trial"]], r
        for key in ("wall_ns", "gpu_ns"):
            values = [r[key] for r in samples if r[key]]
            stats[key+"_n"] = len(values)
            stats.update({key+"_"+p: x for p, x in pct(values).items()})
        summary = metal["drain_summary"] if dev == "metal-drain" else data["hardware"][dev]["summary"]
        assert stats in summary
        result[f"{dev}/specialized={spec}/optimized={opt}"] = [stats["wall_ns_p50"], stats["gpu_ns_p50"]]
    return dict(verified_trials=len(hashes), median_wall_gpu_ns=result)


def block_checksum(trial):
    words = [(i*2654435761+trial) & MASK for i in range(8191)]
    total = 0
    for _ in range(6):
        x = 0x12345678
        for i, word in enumerate(words):
            words[i] = (word+x) & MASK
            x ^= words[i]
        total += x
    return total & MASK


def blocks():
    data = report("blocks/blocks.json")
    assert data["status"] == "passed" and data["x86"]["execution"] == "Rosetta"
    assert data["backends"]["c"]["checks"] == data["backends"]["llvm"]["checks"]
    for key in ("feedback", "hash", "float_hash"):
        assert data["backends"]["c"]["checks"][key] == data["x86"][key]
    checks = [block_checksum(i) for i in range(1, 10)]
    variants = ("interpreter", "cached", "aot", "native")
    results = {}
    for b in BACKENDS:
        rows = records(f"blocks/timing-{b}.csv")
        timings = groups(rows, "mode", product(variants), 9, first=1)
        medians = {}
        for (mode,), samples in timings.items():
            assert [int(r["checksum"]) for r in samples] == checks
            for r in samples:
                assert (r["words"], r["rounds"]) == (8191, 6)
                assert r["guest_steps"] == (0 if mode == "native" else 6*(8191*7+4))
                if mode in ("interpreter", "cached"):
                    assert r["interpreted"]+r["cached"] == r["guest_steps"]
                if mode == "cached":
                    assert r["hits"] and r["translations"] == 3 and r["cached"] > r["interpreted"]
            medians[mode] = pct(r["elapsed_ns"]/(8191*6) for r in samples)["p50"]
        assert data["backends"][b]["median_ns_per_word"] == medians
        results[b] = {k: round(x, 4) for k, x in medians.items()}
    return results


def vector_checksums():
    # Generate the shared input prefix once, including vector_ref.h's extreme values.
    buf = bytearray(16383*32)
    state = 0x6c078965
    for i in range(len(buf)):
        state = (state*1664525+1013904223) & MASK
        buf[i] = state >> 24
    buf[:16] = bytes.fromhex("0080ff7fffff000000000080ffffffff")
    transform = {
        "be32": (4, lambda x: x[::-1]), "descriptor": (16, lambda x: x[8:]),
        "xy16": (4, lambda x: struct.pack("<ii", int.from_bytes(x[:2], "little", signed=True)-32768,
                                           int.from_bytes(x[2:], "little", signed=True)+32767)),
        "metadata": (32, lambda x: x[16:]), "header": (32, lambda x: x[:16]),
        "affine32": (4, lambda x: ((int.from_bytes(x, "little")*0x80000003-15) & MASK).to_bytes(4, "little")),
        "rgba8": (4, lambda x: (x[2], x[1], x[0], x[3])),
    }
    hashes = {}
    for kind, (size, operation) in transform.items():
        acc = 0
        for n in range(1, 16384):
            for byte in operation(buf[(n-1)*size:n*size]):
                acc = (acc*31+byte) & 0xffffffffffffffff
            if n in (3, 31, 1024, 16383):
                hashes[kind, n, int(n in (31, 16383))] = acc
    return hashes


def vector():
    data = report("vector/vector.json")
    saved = report("vector/vector-summary.json")
    rows = records("vector/vector.csv")
    assert len(rows) == data["samples"] == 1512 and len(saved) == 56
    hashes = vector_checksums()
    paths = {"generic": (1,), "auto": (1, 2, 4, 8), "c_direct": (0,)}
    keys = [(b, *cfg, mode) for b, cfg, mode in product(BACKENDS, hashes, paths)]
    timings = groups(rows, "backend kind count offset mode", keys, 9)
    large = {}
    for b, (kind, n, off) in product(BACKENDS, hashes):
        medians = {}
        for mode in paths:
            samples = timings[b, kind, n, off, mode]
            for r in samples:
                assert r["path"] in paths[mode] and r["repeats"] == (1048576+n-1)//n
                assert int(r["checksum"]) == hashes[kind, n, off], r
            medians[mode] = pct(r["elapsed_ns"]/(n*r["repeats"]) for r in samples)["p50"]
        ratio = medians["generic"]/medians["auto"]
        assert dict(backend=b, kind=kind, count=n, offset=off, median_ns_per_record=medians,
                    generic_over_auto=ratio) in saved
        if n == 16383:
            large[f"{b}/{kind}"] = round(ratio, 4)
    return dict(large_generic_over_auto=large, verified_inputs=len(hashes))


def native_probes(data):
    expected = [("fused", 8191), ("separate", 8191)]
    expected.extend(product(("prefetch_0", "prefetch_32", "prefetch_128", "prefetch_512"),
                            (16385, 2097153)))
    hashes, medians = {}, {}
    for cpu in ("baseline", "native"):
        rounding, *rows = records(f"lto/native/{cpu}.csv")
        assert rounding["case"] == "rounding" and rounding["trial"] == rounding["elapsed_ns"] == 0
        assert rounding["result"] == data[cpu]["different_roundings"] == 4170
        for (name, n), samples in groups(rows, "case words", expected, 9, first=1).items():
            repeats = {8191: 512, 16385: 128, 2097153: 2}[n]
            for r in samples:
                assert r["repetitions"] == repeats
                if name.startswith("prefetch"):
                    visits = (n+15)//16
                    assert r["result"] == (visits*(visits-1)//2*16*2654435761*repeats) & MASK
                assert r["result"] == hashes.setdefault((name, n), r["result"])
            medians[f"{cpu}/{name}/{n}"] = pct(r["elapsed_ns"] for r in samples)["p50"]
    return medians


def lto():
    data = report("lto/results.json")
    assert data["status"] == "passed" and data["trials"] == 9 and not data["skipped"]
    assert (data["count"], data["words"], data["rounds"]) == (500000, 8191, 256)
    langs, modes = ("c", "cpp", "rust", "swift"), ("reference", "ffi", "static", "thin", "full")
    rows = records("lto/samples.csv")
    timings = groups(rows, "language requested", product(langs, modes), 9)
    expected = {}
    for trial in range(9):
        seed = (0xfffffffb+trial*65537) & MASK
        expected[trial] = (seed, *oracle(seed, 500000, 256))
        assert sorted(r["slot"] for r in rows if r["trial"] == trial) == list(range(20))
    medians = {}
    for (lang, mode), samples in timings.items():
        key = lang+"-"+mode
        info = data["clients"][key]
        assert info["mode"] == mode and not info.get("fallback")
        for r in samples:
            assert (r["steps"], r["words"], r["rounds"], r["mode"]) == (500000, 8191, 256, mode)
            assert min(r["scalar_ns"], r["batch_ns"]) > 0
            assert (r["seed"], r["step"], r["batch"]) == expected[r["trial"]]
        scalar = pct(r["scalar_ns"]/500000 for r in samples)
        batch = pct(r["batch_ns"]/(8191*256) for r in samples)
        assert info["scalar_ns_per_step"] == scalar and info["batch_ns_per_word"] == batch
        medians[key] = [round(scalar["p50"], 6), round(batch["p50"], 6)]
    assert {k: v["selected"] for k, v in data["compatibility"].items()} == {
        "import": "thin", "strict": "rejected", "no-native": "rejected", "target": "static",
        "missing-linker": "static", "missing-tools": "static", "version": "static"}
    control = oracle(0xfffffff9, 32769, 9)
    assert set(data["integrations"]) == {"cmake-c", "cmake-cpp", "cargo", "swiftpm"}
    assert all((r["step"], r["batch"]) == control for r in data["integrations"].values())
    return dict(median_scalar_batch_ns_per_unit=medians, native_median_total_ns=native_probes(data["native"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="Regenerate summary.json after checking the measurements")
    args = parser.parse_args()
    if not __debug__:
        parser.error("verification requires assertions")
    summary = dict(queue=queues(), device_median_ns_per_access=devices(), ir_protocol=ir_and_protocol(),
                   profile=profiles(), dx=dx(), dx_pilot=dx("dx-pilot",True),
                   dx_segmented=dx("dx-segmented",True), blocks_median_ns_per_word=blocks(), vector=vector(), lto=lto())
    host = report("queue/queue.json")
    assert host["cpu"] == report("lto/results.json")["cpu"] == report("vector/vector.json")["processor"]
    assert host["compiler_sha256"] == report("dx/dx.json")["compiler_sha256"] == report("vector/vector.json")["compiler_sha256"]
    summary.update(host={k: host[k] for k in ("system", "cpu", "compiler", "cc", "compiler_sha256")},
                   rows=ROWS, timing_rows=sum(ROWS.values())-2, sha256=HASHES)
    path = DATA / "summary.json"
    if args.write:
        path.write_text(json.dumps(summary, indent=2, sort_keys=True)+"\n", encoding="utf-8")
    elif json.loads(path.read_bytes()) != summary:
        raise SystemExit("Systems 0.4 results or hashes differ from summary.json")
    print(f"Systems 0.4 verified {len(HASHES)} files, {sum(ROWS.values())} CSV rows including 2 rounding checks.")


if __name__ == "__main__":
    main()
