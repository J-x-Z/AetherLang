"""Exercise CLI shots, broadcast messages and resident histogram reduction."""

import argparse
import ctypes as ct
import json
import math
from statistics import median
import os
import re
import struct
from pathlib import Path

from device_support import DEVICE_BACKENDS, ROOT, Tools, cpu_dispatch, options

# Wire IDs predate CUDA. They cannot be inferred from the provider ID.
SAMPLE_MODES = {
    "metal": 6, "vulkan": 7, "cuda": 15,
    "metal-parity": 9, "vulkan-parity": 10, "cuda-parity": 16,
    "metal-shared": 11, "vulkan-shared": 12, "cuda-shared": 17,
    "metal-branch": 13, "vulkan-branch": 14, "cuda-branch": 18,
}


def qisa_fixture(path, words, qubits=1, bits=2):
    # QISA v1 permits backedges independently of the source front end.
    n = len(words)
    header = struct.pack("<8I", 0x31495141, 1, 32 + 24 * n, qubits, bits, n, 0, 0)
    path.write_bytes(header + b"".join(struct.pack("<4I", *w) for w in words) + bytes(8 * n))
    return path


def joint_image(path, n):
    words = [(op, q, 0, 0) for q in range(n) for op in (11, 12)]
    words += [(1, n-1, 0, 0)] + [(8, q, n-1, 0) for q in range(n-1)]
    # The first readout is a reset of an unobserved, entangled wire.
    words += [(18, 0, 0, 0), (16, 1, 0, 0), (13, 0, 31, 0), (13, n-1, 0, 0)]
    words += [(op, q, 0, 0) for q in range(n) for op in (16, 17)] + [(20, 0, 0, 0)]
    return qisa_fixture(path, words, n, 32)


def retry_image(path):
    # Repeat H, measurement and reset until bit 0 is one. Consume one
    # message and a fresh draw after convergence, so replay changes bins.
    return qisa_fixture(path, [
        (11, 0, 0, 0), (12, 0, 0, 0), (1, 0, 0, 0), (13, 0, 0, 0),
        (16, 0, 0, 0), (18, 0, 0, 0), (14, 0, 0, 2), (19, 7, 1, 0),
        (1, 0, 0, 0), (13, 0, 1, 0), (16, 0, 0, 0), (17, 0, 0, 0),
        (20, 0, 0, 0),
    ])

def uniform(seed, draw):
    w = (seed + (draw + 1) * 2654435769) & 0xffffffff
    w = ((w ^ (w >> 16)) * 2146121005) & 0xffffffff
    w = ((w ^ (w >> 15)) * 2221713035) & 0xffffffff
    return (((w ^ (w >> 16)) >> 9) + 0.5) / 8388608


def branching_image(path):
    # Q0 controls whether a hidden measurement of Q1 breaks the Bell pair.
    # Q3 must stay independent and keep the per-shot draw offset.
    words = [(op, q, 0, 0) for q in range(4) for op in (11, 12)]
    words += [(1, 0, 0, 0), (1, 1, 0, 0), (8, 2, 1, 0), (1, 3, 0, 0), (13, 0, 31, 0),
              (14, 31, 0, 15), (16, 1, 0, 0), (13, 2, 0, 0), (13, 1, 1, 0), (13, 3, 2, 0)]
    words += [(op, q, 0, 0) for q in range(4) for op in (16, 17)] + [(20, 0, 0, 0)]
    return qisa_fixture(path, words, 4, 32)


def branching_expected(shots, seed):
    counts = [0] * 16
    for i in range(shots):
        first = int(uniform(seed + i, 0) >= .5)
        bell = int(uniform(seed + i, 1) >= .5)
        independent = int(uniform(seed + i, 3 + first) >= .5)
        counts[8 * first + 4 * independent + (1 if first else 3) * bell] += 1
    return counts


def branch_test(t, jxz, assets, mode, images):
    bell, feedback, teleport, four, wide = images
    fork = branching_image(t.out / "conditional.aqi")
    seed, mask = 0xfffffff0, 0x80000007
    shots = 33
    analytic = branching_expected(shots, seed)
    assert analytic == [5, 0, 0, 3, 3, 0, 0, 5, 7, 3, 0, 0, 3, 4, 0, 0]
    for image, n, bits, replies in (
        (fork, shots, mask, ()), (fork, 1, mask, ()), (fork, 8193, mask, ()),
        (feedback, 257, 3, ()), (teleport, 199, 3, ()),
        (bell, 4096, 6, (7, 1)), (four, 1021, 255, ()), (wide, 67, 3, ()),
        (joint_image(t.out / "ten.aqi", 10), 257, 0x80000001, ()),
    ):
        reference = json.loads(jxz("sample", "--json", "blocks", image, n, seed, bits, *replies))
        row = json.loads(jxz("sample", "--json", mode, image, n, seed, bits, *assets, *replies))
        assert row["backend"] == mode and row["device"] != "CPU" and row["retained"] == 0
        assert row["mode"] == SAMPLE_MODES[mode], row
        assert row["counts"] == reference["counts"] and sum(row["counts"]) == n, row
        assert row["submits"] == row["batches"] == 1
        assert row["downloaded"] == 4 * (5 + len(row["counts"]))
        if image == fork:
            assert row["counts"] == branching_expected(n, seed)
            if n == shots:
                assert (row["widest"], row["components"], row["forks"]) == (2, 3, 5)
                assert row["state_bytes"] < 8 * 16 * n
            elif n == 1:
                assert row["forks"] == 0
        if image == wide:
            assert row["widest"] == 2 and row["components"] == 21
    # No CPU fallback for a loop or an oversized component. A WAIT is
    # checked on the GPU even when other branches complete successfully.
    for image, bits, extra, error in (
        (retry_image(t.out / "retry-branch.aqi"), 1, (7, 1), 25),
        (joint_image(t.out / "eleven.aqi", 11), 1, (), 25),
        (bell, 6, (8, 1), 22), (bell, 6, (), 22), (bell, 6, (7, 1, 7, 1), 22),
    ):
        out = jxz("sample", mode, image, 5, seed, bits, *assets, *extra, status=1)
        assert f"status={error}\n" in out and "retained=0" in out, out
        if error == 25:
            assert "submits=0 " in out
    # Force recycling of worker slots and a final short cohort.
    row = json.loads(jxz("sample", "--json", "--budget-mib", 1, mode, fork, 65537, seed, mask, *assets))
    assert row["batches"] > 1 and row["counts"] == branching_expected(65537, seed)
    print("PASS", mode, "projection, transcript, slot recycling, rejection", row["forks"])


def born_reference(lib):
    # Traverse synthetic, nonuniform complex leaves. A direct enumeration
    # of conditional subspaces supplies the independent expected counts.
    U, F = ct.c_uint32, ct.c_float
    plan = (U * 13)(4, 7, 91, 0xfffffff0, 1, 7, 8, 0, 1, 4, 0, 8, 4)
    ctl, psi, tree = (U * 640)(), (F * 32)(), (F * 16)()
    ctl[0], ctl[10] = 101, 15
    weights = [2, 1, 1, 0, 2, 2, 0, 0, 1, 3, 0, 0, 1, 0, 1, 2]
    for i, w in enumerate(weights):
        psi[2 * i + (i % 2)] = math.sqrt(w / sum(weights)) * (-1) ** (i // 2)
    bits, bins, ticks = (U * 91)(*([2] * 91)), (U * 20)(), (U * 2)()
    expected = [0] * 20
    for shot in range(91):
        word, keys = 2, range(16)
        for i in range(4):
            left, right = keys[:len(keys) // 2], keys[len(keys) // 2:]
            p0 = sum(weights[k] for k in left)
            p1 = sum(weights[k] for k in right)
            if uniform(plan[3] + shot, plan[5 + i * 2]) * (p0 + p1) >= p0:
                word |= plan[6 + i * 2]
                keys = right
            else:
                keys = left
        expected[word] += 1
    for corrupt in (False, True):
        if corrupt:
            psi[0] = 1.0
            bins[:] = [0] * 20
            expected = [0] * 16 + [91, 0, 0, 0]
        for _ in range(5):
            cpu_dispatch(lib, 72622387, [plan, ctl, psi, tree, bits, bins, ticks], 2)
        assert list(ticks) == [0, 0] and list(bins) == expected, (list(bins), expected)

def cpu_reduction(lib):
    # Exercise the actual compiled device program on CPU. No precomputed counts.
    U = ct.c_uint32
    ctl, params, hist = (U * 1280)(), (U * 3)(0, 0xFFFFFFFF, 0), (U * 8)()

    def launch():
        cpu_dispatch(lib, 1332, [ctl, params, hist], 2)

    launch()
    assert (ctl[4], ctl[644]) == (0xFFFFFFFF, 0)
    for frame in (0, 640):
        ctl[frame] = 102
        ctl[frame + 12] = 9
        ctl[frame + 13] = 21
    params[:] = [1, 9, 1]
    launch()
    assert list(ctl[17:20]) == list(ctl[657:660]) == [2, 21, 1]
    launch()
    assert hist[4] == 2
    params[:] = [2, 0x80000001, 0]
    for frame in (0, 640):
        ctl[frame] = 103
        ctl[frame + 3] = 0x80000001
    ctl[2] = 0x80000000
    ctl[642] = 1
    launch()
    assert list(hist) == [0, 1, 1, 0, 2, 0, 0, 0]
    ctl[0] = 104
    ctl[15] = 21
    ctl[643] = 0
    launch()
    assert list(hist[4:]) == [2, 1, 0, 1]
    params[:] = [3, 0, 0]
    for a, b, alive in [(100, 101, 2), (102, 101, 1), (103, 104, 0)]:
        ctl[0], ctl[640] = a, b
        hist[:] = [0] * 8
        launch()
        assert list(hist) == [alive, 2, 0, 0, 0, 0, 0, 0]


def parity_reference(lib):
    U = ct.c_uint32
    for bins, rank, stride in [(8, 2, 15), (8, 0, 15), (32, 2, 1)]:
        shots = 997
        plan = (U * 6)(shots, 731, rank, 7, 0, stride)
        words = (U * 2)(3, 5)
        hist = (U * bins)()
        cpu_dispatch(lib, 1331, [plan, words, hist], math.ceil(shots / (stride * 64)))
        expected = [0] * bins
        for i in range(shots):
            x = (731 + (i + 1) * 2654435769) & 0xFFFFFFFF
            x = ((x ^ (x >> 16)) * 2146121005) & 0xFFFFFFFF
            x = ((x ^ (x >> 15)) * 2221713035) & 0xFFFFFFFF
            x ^= x >> 16
            v = 7
            for k in range(rank):
                if x >> k & 1:
                    v ^= words[k]
            expected[v] += 1
        assert list(hist) == expected, (list(hist), expected)


def parity_bench(t, exe, backend, kernel):
    t.build("examples/quantum/parity_ghz.aeth", exe, backend)
    output = t.run([exe, *([t.device, t.provider, kernel] if t.device else [])], needle="remaining=0")
    assert "n=1024 shots=1048576" in output
    assert "plan 0 rank=1" in output and "plan 1 rank=2" in output
    if t.device:
        assert "submits=24 syncs=24" in output and "download=768" in output
    stats = {}
    for i, mode in enumerate(("Z", "X", "X_noise")):
        values = [
            [int(n) for n in row.split()[2:]] for row in output.splitlines() if row.startswith(f"batch {i} ")
        ]
        assert len(values) == 8
        assert all(sum(row[3:]) == 1048576 for row in values)
        odd = sum(sum(row[-4:]) for row in values)
        assert abs(odd / (8 * 1048576) - (0.25 if i == 2 else 0)) < 0.002
        stats[mode] = dict(
            cpu_ns=median(r[1] for r in values[1:]),
            gpu_ns=median(r[2] for r in values[1:]) if t.device else None,
            first_ns=values[0][1:3],
            odd=odd,
        )
    (t.out / f"parity-{backend}.json").write_text(json.dumps(stats, indent=2) + "\n")
    print("GHZ 1024", backend, stats)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    options(parser, devices=tuple(DEVICE_BACKENDS))
    parser.add_argument("--bin-dir", type=Path, help="use packaged tools directly")
    parser.add_argument("--wide", action="store_true", help="require a 22-wire shared state and 2^20 shots")
    parser.add_argument("--bench-shared", action="store_true", help="compare terminal sampling against full trajectories")
    args = parser.parse_args()
    if args.device == "cuda" and not args.bin_dir:
        parser.error("CUDA requires a --bin-dir SDK built with --bundle-cuda")
    if (args.wide or args.bench_shared) and not args.device:
        parser.error("wide and timing runs need --device")
    t = Tools(args)
    root = args.bin_dir or ROOT
    sample = root / "runtime/device/sample.aeth"
    cpu_reduction(t.kernel(sample, "cpu")[0])
    born_reference(t.kernel(root / "runtime/device/born.aeth", "cpu")[0])
    parity = root / "runtime/device/parity.aeth"
    parity_reference(t.kernel(parity, "cpu")[0])
    kernel = None
    if args.device:
        kernel = t.quantum_kernel("parity")
        vq = t.quantum_kernel("vqpu")
        reduce = t.quantum_kernel("sample")
        born = t.quantum_kernel("born")
        branch = t.quantum_kernel("branch")

    for backend in args.backends[:1] if args.bin_dir else args.backends:
        tools = args.bin_dir or (t.out / ("tools " + backend))
        if not args.bin_dir:
            tools.mkdir(exist_ok=True)
            t.run(
                ["sh", ROOT / "jxz/build.sh", tools / "jxz"],
                extra_env={"AETHC": str(t.compiler), "AETHER_BACKEND": backend},
            )
            for name, src in [
                ("qisac", "src_aether/core/qisac.aeth"),
                ("vqsample", "tools/quantum/vqsample.aeth"),
                ("vqrun", "tools/quantum/vqrun.aeth"),
            ]:
                t.build(src, tools / name, backend, link=name == "vqsample")
        env = {"PATH": str(tools) + os.pathsep + os.environ["PATH"]}
        for variable in ("AETHER_QISAC", "AETHER_VQSAMPLE", "AETHER_VQRUN"):
            t.env.pop(variable, None)

        if args.bin_dir:
            for variable in ("AETHER_DEVICE_BUILD", "AETHER_DEVICEC"):
                t.env.pop(variable, None)
            cli = [tools / "jxz", "device", sample, "--target", "cpu", "-o", t.out / "packaged.dylib"]
            t.run(cli, extra_env=env)
            cpu_reduction(t.out / "packaged.dylib")
            t.run([tools / "aqprobe", tools / "aq-broker", t.out / "absent.so"], 1, "status=40", env)
            t.run(
                [tools / "aether-qplugins", "--env", t.out / "empty", "query", "stim"], 1, '"status": 40', env
            )
            assert not (tools / "runtime/quantum/__pycache__").exists()

        def jxz(*argv, status=0, needle=None):
            return t.run([tools / "jxz", "qisa", *argv], status, needle, env)

        def build(name, *params):
            source = root / f"examples/vqpu/{name}.aeth"
            image = t.out / f"{name} image.aqi"
            jxz("build", source, image, *params)
            return image

        bell = build("bell_service")
        for invalid in ("cud", "cuda0", "cuda-branch-extra", "metal-", "vulkan-parityx"):
            assert not jxz("sample", "--json", invalid, bell, 3, 7, 6, 7, 1, status=1, needle="status=25")
        feedback = build("feedback")
        teleport = build("teleport", 0.73, -0.52)
        router = build("router")
        noisy = build("noisy_clifford")
        jxz("run", feedback, 31, needle="live=0")
        wide = build("scale_feedback")
        jxz("run", "--budget-mib", 1, wide, 731, needle="live=0")
        for command in ("run", "sample"):
            for amount in ("0", "-1", "8796093022208", "2.3"):
                jxz(command, "--budget-mib", amount, feedback, status=2, needle="positive integer")
        if args.bin_dir:
            checkpoint = t.out / "reloaded.aqs"
            t.run([tools / "qresume", "save", teleport, checkpoint, 2], needle="live=0")
            t.run([tools / "qresume", "resume", teleport, checkpoint], needle="epoch=2")

        def collect(mode, image, shots, seed, mask, *messages, parallel=1023, error=None):
            extra = [t.provider, vq, reduce, parallel] if mode in DEVICE_BACKENDS else []
            out = jxz(
                "sample", mode, image, shots, seed, mask, *extra, *messages, status=int(error is not None)
            )
            if extra:
                assert "retained=0" in out, out
            if error is not None:
                assert f"status={error}\n" in out and "bin " not in out, out
                return
            counts = {int(a): int(b) for a, b in re.findall(r"^bin (\d+) (\d+)$", out, re.M)}
            assert sum(counts.values()) == shots, out
            if extra:
                expected_id = DEVICE_BACKENDS[mode]
                n = math.ceil(shots / parallel)
                submits = n * (3 + len(messages))
                length = 4 * ((1 << mask.bit_count()) + 4)
                for text in [
                    f"backend={expected_id} ",
                    f"mode={SAMPLE_MODES[mode]} ",
                    f"batches={n} ",
                    f"submits={submits} ",
                    f"syncs={submits} ",
                    f"downloaded={length} ",
                ]:
                    assert text in out, out
                assert re.search(r" device=\S", out), out
            return counts

        # Synthesize phase oracles as actual Aether code, lower the result
        # through the public QISA API and exercise the same packaged CLI.
        grover = t.out / f"grover-{backend}"
        synthesized = t.out / f"search-{backend}.aqi"
        t.build(root / "examples/vqpu/grover.aeth", grover, backend, link=False)
        t.run([grover, synthesized], needle="marked=5 probability=0.94531250")
        expected = collect("blocks", synthesized, 4096, 731, 7)
        assert abs(expected[5] / 4096 - 121 / 128) < 0.015
        if args.device:
            assert collect(args.device, synthesized, 4096, 731, 7, parallel=256) == expected
        print("Grover", backend, expected)

        four = build("four_banks", math.pi / 3)
        banks = collect("blocks", four, 1021, 0xfffffff0, 255)
        assert len(banks) == 16 and all((x >> 4) == ((x & 15) ^ 4) for x in banks)
        tiny = joint_image(t.out / "joint-5.aqi", 5)
        endpoints = collect("blocks", tiny, 1009, 731, 0x80000001)
        assert set(endpoints) == {0, 3}
        if args.device:
            branch_test(t, jxz, [] if args.bin_dir else [t.provider, branch], args.device + "-branch",
                        (bell, feedback, teleport, four, wide))
            shared = args.device + "-shared"
            assets = [] if args.bin_dir else [t.provider, vq, born]

            def tree(image, shots, seed, mask, width, components):
                out = jxz("sample", "--json", shared, image, shots, seed, mask, *assets)
                r = json.loads(out)
                assert r["shots"] == sum(r["counts"]) == r["parallel"] == shots, r
                assert r["backend"] == shared and r["retained"] == 0 and "rank" not in r, r
                assert r["mode"] == SAMPLE_MODES[shared], r
                assert (r["widest"], r["components"], r["batches"]) == (width, components, 1), r
                assert r["downloaded"] == 4 * (components + 4 + (1 << mask.bit_count())), r
                print("shared", backend, image.name, {k: v for k, v in r.items() if k != "counts"})
                return {k: v for k, v in enumerate(r["counts"]) if v}

            assert tree(synthesized, 4096, 731, 7, 3, 1) == expected
            assert tree(four, 1021, 0xfffffff0, 255, 8, 4) == banks
            assert tree(tiny, 1009, 731, 0x80000001, 5, 1) == endpoints
            for image in (feedback, bell):
                out = jxz("sample", shared, image, 13, 73, 1, *assets, status=1)
                assert "submits=0 " in out and "status=25\n" in out and "retained=0" in out, out
            full = joint_image(t.out / "joint-31.aqi", 31)
            out = jxz("sample", shared, full, 1, 731, 1, *assets, status=1)
            assert "status=3\n" in out and "submits=0 " in out and "retained=0" in out, out
            joint = joint_image(t.out / "joint-22.aqi", 22)
            out = jxz("sample", "--budget-mib", 1, shared, joint, 1, 731, 1, *assets, status=1)
            assert "status=6\n" in out and "submits=0 " in out and "retained=0" in out, out
            if args.wide:
                from quantum_scale import MIB, allowance, headroom
                if allowance(*headroom(), 384 * MIB) < 384 * MIB:
                    raise RuntimeError("insufficient headroom for 22-wire terminal sampling")
                shots = 1 << 20
                ones = sum(uniform(731 + i, 0) >= .5 for i in range(shots))
                actual = tree(joint, shots, 731, 0x80000001, 22, 1)
                assert actual == {0: shots - ones, 3: ones}, actual
                print("22-wire terminal", backend, actual)
            if args.bench_shared:
                # Include process start and driver initialization on both
                # paths. Warm each once and alternate the order by pair.
                fixture = joint_image(t.out / "joint-12.aqi", 12)
                timings = {args.device: [], shared: []}
                ones = sum(uniform(731 + i, 0) >= .5 for i in range(4096))
                for pair in range(10):
                    for mode in list(timings)[::1 if pair % 2 == 0 else -1]:
                        paths = assets if mode == shared else (
                            [] if args.bin_dir else [t.provider, vq, reduce, "auto"]
                        )
                        result = json.loads(jxz("sample", "--json", mode, fixture, 4096, 731, 0x80000001, *paths))
                        assert result.pop("counts") == [4096 - ones, 0, 0, ones] and not result["retained"]
                        if pair:
                            timings[mode].append(dict(ms=t.records[-1]["seconds"] * 1000, **result))
                (t.out / f"terminal-{backend}.json").write_text(json.dumps(timings, indent=2) + "\n")
                print("terminal CLI", backend, {k: median(r["ms"] for r in rows) for k, rows in timings.items()})

        retry = retry_image(t.out / "retry.aqi")
        fuel = qisa_fixture(t.out / "fuel.aqi", [(21, 0, 1, 0), (14, 0, 1, 1), (20, 0, 0, 0)])
        many = qisa_fixture(t.out / "many.aqi", [
            (21, 0, 1, 0), *([(18, 0, 0, 0)] * 257), (20, 0, 0, 0),
        ])
        expected = collect("blocks", retry, 1024, 731, 3, 7, 1)
        assert set(expected) == {1, 3}
        collect("blocks", fuel, 1, 731, 1, error=21)
        assert collect("blocks", many, 1, 731, 1) == {1: 1}
        if args.device:
            for size in ("auto", 113):
                out = jxz("sample", args.device, retry, 1024, 731, 3, t.provider, vq, reduce, size, 7, 1)
                assert "retained=0" in out
                traffic = int(re.search(r"downloaded=(\d+)", out)[1])
                fixed = 32 + (4 if size == "auto" else 0)  # histogram and grid handshake
                assert fixed < traffic < 1024 * 4 and (traffic - fixed) % 8 == 0, out
                assert {int(a): int(b) for a, b in re.findall(r"^bin (\d+) (\d+)$", out, re.M)} == expected, out
            collect(args.device, fuel, 1, 731, 1, error=21)
            collect(args.device, retry, 7, 731, 3, error=22)
            out = jxz("sample", args.device, many, 1, 731, 1, t.provider, vq, reduce, "auto")
            assert "bin 1 1\n" in out and "retained=0" in out and "downloaded=28 " in out, out
        print("retry", backend, expected)

        # A packed index has one bit per selected classical wire. Empty
        # bins must not disappear or shift the indices of later outcomes.
        script = t.out / ("shot-parity-" + backend)
        t.build(root / "examples/vqpu/shot_parity.ath", script, backend, link=False)

        def document(mode, image, mask, *extra, reverse=False):
            opts = ("--budget-mib", 64, "--json") if reverse else ("--json", "--budget-mib", 64)
            raw = jxz("sample", *opts, mode, image, 257, 4294967295, mask, *extra)
            result = json.loads(raw)
            signed = sum((-1) ** i.bit_count() * n for i, n in enumerate(result["counts"]))
            assert json.loads(t.run([script], stdin=raw)) == signed / 257
            assert result["shots"] == sum(result["counts"]) == 257
            assert result["mask"] == mask and len(result["counts"]) == 1 << mask.bit_count()
            assert result["seed"] == 4294967295 and result["backend"] == mode
            assert result["retained"] == 0 and result["peak_bytes"] > 0
            assert result["device"] and result["device"] != "unknown"
            if mode in ("blocks", "parity"):
                assert result["device"] == "CPU" and result["submits"] == 0
            else:
                assert result["device"] != "CPU" and result["submits"] > 0
                assert result["mode"] == SAMPLE_MODES[mode], result
            return result

        result = document("blocks", feedback, 3)
        counts = result["counts"]
        assert counts[2:] == [0, 0]
        assert {i: n for i, n in enumerate(counts) if n} == collect("blocks", feedback, 257, 4294967295, 3)
        pair = document("blocks", bell, 6, 7, 1, reverse=True)["counts"]
        parity_json = document("parity", noisy, 7, 0.25)
        assert parity_json["flip_x"] == 0.25 and parity_json["events"] > 0
        assert not jxz("sample", "--json", "blocks", bell, 257, 0, 6, status=1, needle="status=22")
        if args.device:
            assert document(args.device, feedback, 3, t.provider, vq, reduce, 64)["counts"] == counts
            if args.bin_dir and (tools / "runtime/device" / ("sample-" + args.device + ".adk")).exists():
                for other in sorted(DEVICE_BACKENDS.keys() - {args.device}):
                    wrong = tools / "runtime/device" / ("vqpu-" + other + ".adk")
                    if wrong.is_file():
                        # A valid ADK for a different device must not redirect execution.
                        assert not jxz("sample", "--json", args.device, bell, 3, 7, 6,
                                       t.provider, wrong, reduce, 64, 7, 1, status=1, needle="status=32")
                assert document(args.device, feedback, 3)["counts"] == counts
                assert document(args.device, bell, 6, 7, 1)["counts"] == pair
                assert not jxz(
                    "sample", "--json", args.device, bell, 3, 7, 6, 7, 1, 7, 1, status=1, needle="status=22"
                )
                assert document(args.device, bell, 6, "--batch", 64, 7, 1)["counts"] == pair
                gpu = document(args.device + "-parity", noisy, 7, 0.25)
                assert gpu["counts"] == parity_json["counts"]
                for key in ("flip_x", "rank", "offset", "events"):
                    assert gpu[key] == parity_json[key], (key, gpu, parity_json)
                assert not jxz(
                    "sample",
                    "--json",
                    args.device,
                    bell,
                    3,
                    7,
                    6,
                    "--batch",
                    64,
                    status=1,
                    needle="status=22",
                )
                assert not jxz(
                    "sample", "--json", args.device, bell, 3, 7, 6, "--batch", status=1, needle="status=1"
                )
                print("Installed GPU sampling, fixed and adaptive batches, parity and JSON passed")

        # 22-wire grid with final partial batch. Only the portable kernel
        # handshake and the final histogram are downloaded here.
        expected = collect("blocks", wide, 5, 731, 3)
        if args.device:
            cmd = [args.device, wide, 5, 731, 3, t.provider, vq, reduce, 2]
            jxz("sample", "--budget-mib", 1, *cmd, status=1, needle="status=6")
            wide_output = jxz("sample", "--budget-mib", 80, *cmd)
            assert (
                "batches=3" in wide_output
                and "submits=10" in wide_output
                and "downloaded=36 retained=0" in wide_output
            ), wide_output
            assert {
                int(a): int(b) for a, b in re.findall(r"^bin (\d+) (\d+)$", wide_output, re.M)
            } == expected
            # Adaptive batch size controls storage only. A closed experiment
            # may resume a YIELD on the next dispatch, never by reading a bit.
            fixed = cmd[:-1]
            for budget, capacity in [(40, 1), (80, 2), (128, 3)]:
                result = jxz("sample", "--budget-mib", budget, *fixed, "auto")
                hist = {int(a): int(b) for a, b in re.findall(r"^bin (\d+) (\d+)$", result, re.M)}
                batches = math.ceil(5 / capacity)
                assert f"parallel={capacity}\n" in result and f"batches={batches} " in result, result
                assert f"submits={1 + 3 * batches} " in result and "downloaded=36 retained=0" in result
                assert int(re.search(r"passes=(\d+)", result)[1]) <= 1 + 64 * batches, result
                assert hist == expected, result
            for budget, batch in [(32, "auto"), (40, 2), (80, 0)]:
                result = jxz("sample", "--budget-mib", budget, *fixed, batch, status=1)
                assert f"status={6 if batch else 1}\n" in result
                assert "submits=0" in result and "retained=0" in result and "bin " not in result
            tiny = jxz(
                "sample",
                "--budget-mib",
                1,
                args.device,
                bell,
                4096,
                731,
                6,
                t.provider,
                vq,
                reduce,
                "auto",
                7,
                0,
            )
            assert 1 < int(re.search(r"parallel=(\d+)", tiny)[1]) < 4096
            assert {int(a): int(b) for a, b in re.findall(r"^bin (\d+) (\d+)$", tiny, re.M)} == collect(
                "blocks", bell, 4096, 731, 6, 7, 0
            )
            # Multiple cooperating workgroups, waiting for external events.
            waiting = t.out / "wide-wait.aeth"
            waiting.write_text(
                "fn kernel() { let q:QReg=qreg(17); init(q); h(q[16]); cx(q[16],q[0]); "
                "let b:Bit=wait(7); if b {x(q[0]);} let low:Bit=mz(q[0]); let high:Bit=mz(q[16]); "
                "reset(q); qfree(q); }\n"
            )
            wait_image = waiting.with_suffix(".aqi")
            jxz("build", waiting, wait_image)
            for bit in (0, 1):
                expected = collect("blocks", wait_image, 11, 357, 6, 7, bit)
                result = jxz("sample", args.device, wait_image, 11, 357, 6, t.provider, vq, reduce, 4, 7, bit)
                hist = {int(a): int(b) for a, b in re.findall(r"^bin (\d+) (\d+)$", result, re.M)}
                assert hist == expected and set(hist) == ({1, 2} if bit else {0, 3}), result

        # The common seed stream must match within Aether. Do not impose
        # this equality on external SDK samplers.
        for basis in (0, 1):
            cpu = collect("blocks", bell, 4096, 731, 6, 7, basis)
            assert set(cpu) == {0, 3} and abs(cpu[0] / 4096 - 0.5) < 0.05, cpu
            for mode in ["auto", "sparse", "tableau", "mps", "density"]:
                assert collect(mode, bell, 4096, 731, 6, 7, basis) == cpu, mode
            if args.device:
                assert collect(args.device, bell, 4096, 731, 6, 7, basis) == cpu
            print(backend, "X" if basis else "Z", cpu)
        for mode in ["blocks", *([args.device] if args.device else [])]:
            assert set(collect(mode, feedback, 257, 0xFFFFFF80, 3, parallel=64)) == {0, 1}
            assert collect(mode, router, 17, 2, 12, 12, 1, 13, 1, 12, 0, 13, 0) == {3: 17}
            assert len(collect(mode, teleport, 255, 31, 3)) == 4
            collect(mode, bell, 3, 7, 6, error=22)
            collect(mode, bell, 3, 7, 6, 8, 1, error=22)
            collect(mode, bell, 3, 7, 6, 7, 1, 7, 0, error=22)
            collect(mode, bell, 3, 7, 6, 7, 2, error=22)
            collect(mode, feedback, 1, 7, 4, error=11)
            collect(mode, feedback, 0, 7, 1, error=1)
            collect(mode, feedback, 1, 7, 0, error=1)
        collect("tableau", teleport, 2, 0, 3, error=25)
        for bad, why in [
            ("0.25junk", 1),
            ("NaN", 1),
            ("0xFp-9000", 1),
            ("-1", 1),
            ("1.2", 1),
            ("1e-400", 19),
            ("1e-12", 19),
        ]:
            jxz("sample", "parity", noisy, 1, 7, 7, bad, status=1, needle=f"status={why}\n")
        for bad in (feedback, teleport, bell):
            jxz("sample", "parity", bad, 1, 7, 3, 0, status=1, needle="status=25")
        for p in (0, 0.25, 1):
            for n in (129, 4097):

                def parity_counts(mode, *files):
                    out = jxz("sample", mode, noisy, n, 731, 7, p, *files)
                    if files:
                        assert "submits=1 passes=1 syncs=1" in out and "downloaded=32 retained=0" in out
                    hist = {int(a): int(b) for a, b in re.findall(r"^bin (\d+) (\d+)$", out, re.M)}
                    assert set(hist) <= {0, 2, 5, 7} and sum(hist.values()) == n
                    flips = hist.get(0, 0) + hist.get(5, 0)
                    assert abs(flips / n - p) < math.sqrt(math.log(48e6) / (2 * n))
                    if p in (0, 1):
                        assert flips == p * n
                    return hist

                expected = parity_counts("parity")
                if args.device:
                    assert parity_counts(args.device + "-parity", t.provider, kernel) == expected
        parity_bench(t, t.out / f"parity-ghz-{backend}", backend, kernel)
        if args.device:
            collect(args.device, feedback, 1, 7, 1, parallel=4097, error=1)
            jxz("sample", args.device, feedback, 1, 0, 1, t.provider, vq, vq, 1, status=1, needle="status=30")
    print("PASS", len(t.records), "checks", args.device or "CPU")


if __name__ == "__main__":
    main()
