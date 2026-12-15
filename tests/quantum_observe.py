#!/usr/bin/env python3
"""Independent product oracle, generated workgroups and optional real GPU checks."""

import argparse
import ctypes as ct
import json
from itertools import product
import math
import os
from pathlib import Path
import random
from statistics import median

from device_support import ROOT, Tools, cpu_dispatch, options
from quantum_scale import MIB, allowance, headroom


def reference(psi, label):
    """Sequential single-wire matrices. No bit masks or parity shortcuts from the kernel."""
    target = psi[:]
    for q, axis in enumerate(reversed(label)):
        stride = 1 << q
        for i in range(len(psi)):
            if i & stride:
                continue
            j = i + stride
            a, b = target[i], target[j]
            if axis == "X":
                target[i], target[j] = b, a
            elif axis == "Y":
                target[i], target[j] = -1j * b, 1j * a
            elif axis == "Z":
                target[j] = -b
    return math.fsum((x.conjugate() * y).real for x, y in zip(psi, target))


def workgroups(lib):
    U, F = ct.c_uint32, ct.c_float
    rng = random.Random(132199)
    for width, shift in ((1, 0), (4, 0), (5, 0), (9, 1)):
        n = 1 << width
        labels = ["I" * width, "Y" * width, "Z" * width, "X" * width]
        if width == 4:
            labels = ["".join(axes) for axes in product("IXYZ", repeat=width)]
        elif width > 1:
            labels += ["Y" + "I" * (width - 2) + "X", "XYZY" + "Z" * (width - 4)]
        count = len(labels)
        groups = count << shift
        ctl = (U * 1280)()
        ctl[640], ctl[650] = 101, n - 1
        # Poison neighbouring banks. A global XOR without the base would cross banks.
        psi = (F * (6 * n))(*([math.nan] * (6 * n)))
        amplitudes = [complex(rng.random() - 0.5, rng.random() - 0.5) for _ in range(n)]
        norm = math.sqrt(math.fsum(abs(a) ** 2 for a in amplitudes))
        amplitudes = [a / norm for a in amplitudes]
        psi[4 * n :] = [v for a in amplitudes for v in (a.real, a.imag)]
        plan = (U * (5 + 3 * count))(n, 4 * n, 640, shift, count)
        for i, label in enumerate(labels):
            x, z = [
                sum((axis in types) << q for q, axis in enumerate(reversed(label))) for types in ("XY", "ZY")
            ]
            plan[5 + 3 * i : 8 + 3 * i] = (x, z, label.count("Y"))
        work = (F * (1 + count + groups))()
        ticks = (U * groups)()
        args = [plan, ctl, psi, work, ticks]
        for status, ready in ((101, n - 1), (102, n - 1), (101, n - 2), (103, n - 1)):
            ctl[640], ctl[650] = status, ready
            cpu_dispatch(lib, 270643, args, groups)
            if shift:
                assert list(ticks) == [1] * groups
                cpu_dispatch(lib, 270643, args, groups)
            assert not any(ticks)
            valid = status in (101, 102) and ready == n - 1
            assert work[0] == valid
            for i, label in enumerate(labels):
                expected = reference(amplitudes, label) if valid else 0.0
                assert abs(work[1 + i] - expected) < 4e-7, (label, expected, work[1 + i])
        ctl[640] = 101
        short = (F * (len(psi) - 1))()
        cpu_dispatch(lib, 270643, [plan, ctl, short, work, ticks], groups, status=5)


def analytic(theta, phi, offset=0.125):
    # The prepared state has support only on |00> and |11>. Differentiate
    # the closed form with both contributions of the shared parameter.
    s, z = math.sin(theta), math.cos(theta)
    phase = phi - theta + offset
    c, y = math.cos(phase), math.sin(phase)
    f = -1.25 * c + 0.375 * y
    slope = s * (1.25 * y + 0.375 * c)
    return [s * c, -s * c, s * y, z, 1], s * f + 0.5 * z - 0.75, [z * f - slope - 0.5 * s, slope, slope]


def verify(report, rows, defaults, gradient, device, width):
    assert report["qubits"] == width and report["backend"] == device
    assert report["device"] and report["retained"] == 0 and report["peak_bytes"] > 0
    assert len(report["results"]) == len(rows)
    gpu = device in ("metal", "vulkan")
    limit = 5e-6 if gpu else 1e-11
    for args, result in zip(rows, report["results"]):
        params = list(defaults)
        assert len(args) == len(report["slots"])
        for slot, value in zip(report["slots"], args):
            params[slot] = value
        terms, energy, grad = analytic(*params)
        assert len(result["terms"]) == len(terms)
        assert all(abs(a - b) < limit for a, b in zip(result["terms"], terms)), result
        assert abs(result["energy"] - energy) < limit
        if gradient:
            assert len(result["gradient"]) == len(args)
            assert all(
                abs(grad[i] - value) < limit for i, value in zip(report["slots"], result["gradient"])
            ), result
        else:
            assert "gradient" not in result
    rotations = sum((2, 1, 1)[i] for i in report["slots"]) if gradient else 0
    runs = len(rows) * (1 + 2 * rotations) if device != "cpu" else len(rows)
    assert report["runs"] == runs
    if gpu:
        assert report["submits"] == 1 + 2 * runs
        assert report["downloaded"] == 4 + runs * 24  # one probe and five products plus status
        assert report["passes"] >= report["submits"]
    else:
        assert report["device"] == "CPU"
        assert report["submits"] == report["passes"] == report["downloaded"] == report["uploaded"] == 0


def cli(t, backend, paths):
    tools = t.args.bin_dir or (t.out / ("tools " + backend))
    if not t.args.bin_dir:
        tools.mkdir(exist_ok=True)
        t.run(
            ["sh", ROOT / "jxz/build.sh", tools / "jxz"],
            extra_env={"AETHC": str(t.compiler), "AETHER_BACKEND": backend},
        )
        t.build("src_aether/core/qisac.aeth", tools / "qisac", backend, link=False)
        t.build("tools/quantum/vqobserve.aeth", tools / "vqobserve", backend)
    for key in ("AETHER_QISAC", "AETHER_VQOBSERVE"):
        t.env.pop(key, None)
    env = {"PATH": str(tools) + os.pathsep + os.environ["PATH"]}
    command = [tools / "jxz", "qisa"]
    root = t.sysroot / "examples/vqpu"
    circuit = root / "two_spin.aeth"
    fixture = root / "two_spin.json"
    spec = json.loads(fixture.read_text())
    image = t.out / "two spin 量子.aqi"
    task = t.out / "task 扫描.json"
    device = t.device or "cpu"
    t.run([*command, "build", circuit, image, "0.1", "0.3"], extra_env=env)
    snapshot = image.read_bytes()
    defaults = [0.1, 0.3, 0.125]

    def run(program, job, assets, expected=None, budget=64, mode=device):
        out = t.run(
            [*command, "observe", "--budget-mib", budget, mode, program, job, *assets],
            status=1 if expected else 0,
            needle=expected,
            extra_env=env,
        )
        if expected:
            assert out == "", out[:200]
            return None
        return json.loads(out, parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))

    for slots, rows, gradient in [
        ([0, 1], spec["bindings"], True),
        ([1, 0], [[0.32, -2.4]], True),
        (None, None, True),
        ([0], [[0.25], [0.75]], False),
        ([], None, False),
    ]:
        current = {"terms": spec["terms"], "gradient": gradient}
        if slots is not None:
            current["slots"] = slots
        if rows is not None:
            current["bindings"] = rows
        task.write_text(json.dumps(current))
        stats = run(image, task, paths)
        assert stats["slots"] == (slots if slots is not None else [0, 1, 2])
        verify(stats, rows or [[defaults[i] for i in stats["slots"]]], defaults, gradient, device, 2)
    if (
        t.args.bin_dir
        and paths
        and (t.args.bin_dir / "runtime/device" / ("pauli-" + device + ".adk")).exists()
    ):
        direct = run(image, fixture, [])
        verify(direct, spec["bindings"], defaults, True, device, 2)
    if device == "cpu":
        for mode in ("blocks", "sparse", "mps", "density"):
            verify(run(image, fixture, [], mode=mode), spec["bindings"], defaults, True, mode, 2)
        run(image, fixture, [], "tableau excludes rotations", mode="tableau")

        # A 31-wire GHZ state would require 32 GiB of dense complex128 storage.
        # Demand the exact signed correlations with at most one MiB of pool space.
        src = t.out / "wide.aeth"
        wide = t.out / "wide.aqi"
        prefix = "fn kernel(){let q:QReg=qreg(31);init(q);h(q[0]);"
        tail = "suspend();reset(q);qfree(q);}"
        src.write_text(prefix + "".join(f"cx(q[{i}],q[{i + 1}]);" for i in range(30)) + tail)
        t.run([*command, "build", src, wide], extra_env=env)
        words = ["X" * 31, "Y" + "X" * 29 + "Y", "Z" + "I" * 29 + "Z", "X" * 30 + "I"]
        task.write_text(json.dumps({"terms": [{"pauli": w} for w in words]}))
        for mode in ("sparse", "mps", "tableau"):
            result = run(wide, task, [], budget=1, mode=mode)
            assert 0 < result["peak_bytes"] <= MIB and result["retained"] == 0
            if mode == "mps":
                assert result["peak_bytes"] == (31 + 5) * 2 * 2**2 * 16  # rank two at every cut
            assert result["runs"] == 1 and result["device"] == "CPU" and result["backend"] == mode
            got = result["results"][0]
            assert abs(got["energy"] - 1) < 1e-11 and len(got["terms"]) == 4
            assert all(abs(x - y) < 1e-11 for x, y in zip(got["terms"], [1, -1, 1, 0]))
        for mode in ("blocks", "density", "cpu"):
            run(wide, task, [], "budget", budget=1, mode=mode)
        src.write_text(prefix + "cx(q[0],q[30]);" + tail)
        t.run([*command, "build", src, wide], extra_env=env)
        run(wide, task, [], "adjacent", mode="mps")
        # The same non-local two-wire operation is tiny in a block bank.
        small = run(wide, task, [], budget=1, mode="blocks")
        assert 0 < small["peak_bytes"] < 2048 and small["retained"] == 0
        assert abs(small["results"][0]["energy"] - 1) < 1e-11
        print("Exact QISA products: 31 wires under one MiB and signed compact gradients passed")

    # Validate all rows first. Invalid input must not invoke even a broken provider.
    # ENOENT shares its number with several VM codes. Missing user input
    # must never be diagnosed as a missing device or a bad kernel.
    run(image, t.out / "missing input.json", [], "file or stream error")
    run(t.out / "missing image.aqi", fixture, [], "file or stream error")
    invalid_paths = [t.out / "missing"] * 3 if paths else []
    for changes, reason in [
        ({"slots": [0, 0]}, "slot selection"),
        ({"slots": [-1]}, "slots"),
        ({"slots": [3]}, "slots"),
        ({"bindings": [[0, 0], [1, False]]}, "bindings at 1"),
        ({"bindings": [[0], [1]]}, "bindings"),
        ({"gradient": 1}, "task fields"),
        ({"gradent": True}, "task fields"),
        ({"terms": []}, "terms"),
        ({"terms": [{"pauli": "IQ"}]}, "terms"),
        ({"terms": [{"pauli": "ZZ", "weight": None}]}, "terms"),
        ({"terms": [{"pauli": "ZZ", "w": 5}]}, "terms"),
        ({"terms": [{"pauli": "Z\0"}]}, "terms"),
        ({"bindings": [[0.0, 0.5]] * 4097}, "bindings"),
    ]:
        task.write_text(json.dumps({**spec, **changes}))
        run(image, task, invalid_paths, reason)
    for raw, reason in [
        (b'{"terms":[],"\\u0074erms":[]}', "duplicate JSON key"),
        (b'{"terms":[\xff]}', "JSON byte"),
        (b'{"terms":[{"pauli":"ZZ","weight":1e400}]}', "out of range"),
    ]:
        task.write_bytes(raw)
        run(image, task, invalid_paths, reason)
    interrupted = t.out / "mid.aeth"
    interrupted.write_text(
        "fn kernel(){let q:QReg=qreg(2);init(q);let b:Bit=mz(q[0]);suspend();reset(q);qfree(q);}"
    )
    early = t.out / "mid.aqi"
    t.run([*command, "build", interrupted, early], extra_env=env)
    task.write_text(json.dumps({"terms": spec["terms"]}))
    run(early, task, invalid_paths, "unitary prefix")
    early.write_bytes(snapshot[:-1])
    run(early, fixture, invalid_paths, "QISA pc")
    if paths:
        run(image, fixture, [paths[0], paths[1], paths[1]], "Pauli kernel")
        run(image, fixture, [t.out / "missing", *paths[1:]], "provider")
    if t.args.wide or not paths:
        width = 22
        expanded = t.out / "two_spin_high.aeth"
        expanded.write_text(circuit.read_text().replace("qreg(2)", "qreg(22)").replace("q[1]", "q[21]"))
        big = t.out / "high.aqi"
        t.run([*command, "build", expanded, big, "0.1", "0.3"], extra_env=env)
        terms = [{**term, "pauli": term["pauli"][0] + "I" * 20 + term["pauli"][1]} for term in spec["terms"]]
        task.write_text(json.dumps({**spec, "bindings": [[0.45, -0.3]], "terms": terms}))
        run(big, task, paths, "budget" if not paths else "status=6", budget=128 if not paths else 31)
        if t.args.wide:
            if allowance(*headroom(), 512 * MIB) < 512 * MIB:
                raise RuntimeError("insufficient host headroom for 22q CLI check")
            stats = run(big, task, paths)
            verify(stats, [[0.45, -0.3]], defaults, True, device, width)
            print(device, "22q JXZ", stats)
    assert image.read_bytes() == snapshot
    print("JXZ observe", device, backend, "parameter rows, signed gradients, validation and cleanup passed")


def compare(t, backend, main_adk, readout, baseline):
    exe = t.out / ("observe-latency-" + backend)
    t.build("tests/regressions/compute/observe_latency.aeth", exe, backend)
    output = t.run([exe, t.provider, main_adk, t.device, baseline.resolve(), readout])
    records = {}
    for line in output.splitlines():
        width, group, old, new = map(int, line.split())
        records.setdefault((width, group), []).append([old, new])
    summary = {}
    for width in (16, 22):
        for group, name in enumerate(("diagonal", "mixed", "off_diagonal")):
            pairs = records[width, group]
            assert len(pairs) == 24 and all(a > 0 and b > 0 for a, b in pairs)
            old, new = map(median, zip(*pairs))
            summary[f"{width}/{name}"] = dict(
                old_ns=old, new_ns=new, faster=sum(a > b for a, b in pairs), pairs_ns=pairs
            )
            print(t.device, backend, width, name, "ns", old, new)
    (t.out / ("observe-timing-" + backend + ".json")).write_text(json.dumps(summary, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    options(parser)
    parser.add_argument(
        "--bin-dir", type=Path, help="exercise packaged JXZ, runtime and observation commands"
    )
    parser.add_argument("--wide", action="store_true", help="require real 22q FP64/FP32 comparison")
    parser.add_argument(
        "--compare-kernel",
        type=Path,
        help="time a trusted baseline Pauli ADK against this build on the same device",
    )
    args = parser.parse_args()
    if args.wide and not args.device:
        parser.error("--wide requires --device")
    if args.compare_kernel and not args.wide:
        parser.error("--compare-kernel requires --wide")
    if args.bin_dir:
        args.bin_dir = args.bin_dir.resolve()
        args.devicec = args.bin_dir / "devicec"
        if args.device and not args.provider:
            name = "metal.dylib" if args.device == "metal" else "vulkan.so"
            args.provider = args.bin_dir / "runtime/device" / name
    t = Tools(args)
    source = t.sysroot / "runtime/device"
    paths = []
    if not args.device:
        workgroups(t.kernel(source / "pauli.aeth", "cpu")[0])
        if args.spirv:
            t.kernel(source / "pauli.aeth", "vulkan")
        print("Pauli workgroups: CPU oracle, live bank, reduction passes, bounds and lifecycle passed")
    else:
        main_adk = t.kernel(source / "vqpu.aeth")[0]
        readout = t.kernel(source / "pauli.aeth")[0]
        paths = [t.provider, main_adk, readout]
        for backend in args.backends:
            exe = t.out / ("observe-" + backend)
            t.build("tests/regressions/compute/observe.aeth", exe, backend)
            args_run = [exe, t.provider, main_adk, args.device, readout]
            if args.wide:
                # One 64 MiB CPU vector, at most 64 MiB on device plus
                # compiler/driver staging, loader, code and diagnostic buffers.
                if allowance(*headroom(), 512 * MIB) < 512 * MIB:
                    raise RuntimeError("insufficient host headroom for required 22q observation")
                args_run.append("wide")
            output = t.run(args_run, needle="retained=0")
            if args.wide:
                assert "q=22 terms=8 submits=1 passes=2 read=36" in output
                assert "replay q=22 runs=11 submits=22 read=108 matrices=10" in output
            print(args.device, backend, output, end="")
            if args.compare_kernel:
                compare(t, backend, main_adk, readout, args.compare_kernel)
    for backend in args.backends[:1] if args.bin_dir else args.backends:
        cli(t, backend, paths)


if __name__ == "__main__":
    main()
