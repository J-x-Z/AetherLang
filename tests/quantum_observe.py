#!/usr/bin/env python3
"""Independent product oracle, generated workgroups and optional real GPU checks."""

import argparse
import ctypes as ct
import math
import random

from device_support import Tools, cpu_dispatch, options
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
    for width, shift in ((1, 0), (5, 0), (9, 1)):
        n = 1 << width
        labels = ["I" * width, "Y" * width, "Z" * width, "X" * width]
        if width > 1:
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    options(parser)
    parser.add_argument("--wide", action="store_true", help="require real 22q FP64/FP32 comparison")
    args = parser.parse_args()
    if args.wide and not args.device:
        parser.error("--wide requires --device")
    t = Tools(args)
    if not args.device:
        workgroups(t.kernel("runtime/device/pauli.aeth", "cpu")[0])
        if args.spirv:
            t.kernel("runtime/device/pauli.aeth", "vulkan")
        print("Pauli workgroups: CPU oracle, live bank, reduction passes, bounds and lifecycle passed")
    else:
        main_adk = t.kernel("runtime/device/vqpu.aeth")[0]
        readout = t.kernel("runtime/device/pauli.aeth")[0]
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
            print(args.device, backend, output, end="")


if __name__ == "__main__":
    main()
