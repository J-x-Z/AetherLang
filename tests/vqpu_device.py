#!/usr/bin/env python3
"""Test QISA feedback on generated CPU workgroups or a required real GPU."""
import argparse
import ctypes as ct
import hashlib
import json
import math
from pathlib import Path
import struct
import sys
import tempfile

from device_support import Tools, options, cpu_dispatch


def reference(path, source):
    raw = Path(source).read_bytes()
    magic, version, total, q, bits, n, constants, flags = struct.unpack_from("<8I", raw)
    assert (magic, version, total, q, bits, constants, flags) == (0x31495141, 1, len(raw), 2, 2, 0, 0)
    U, F = ct.c_uint32, ct.c_float
    words = (U * (16 + 4*n))(1, n, q, 1 << q, 64, 80)
    words[16:] = struct.unpack_from(f"<{4*n}I", raw, 32)
    matrix = (F * (n*8))()
    for i in range(n):
        op = words[16 + i*4]
        r = math.sqrt(0.5)
        if op in (1, 2, 8):
            matrix[i*8:(i+1)*8] = [r,0,r,0,r,0,-r,0] if op == 1 else [0,0,1,0,1,0,0,0]
    ctl = (U * 1280)()
    psi = (F * 32)()
    view = (F * 64)()
    for row in (0, 640):
        ctl[row + 21] = ctl[row + 23] = 1
        ctl[row + 32] = 0 if not row else 0xffffffff
    buffers = words, matrix, ctl, psi, view
    cpu_dispatch(path, 140307, buffers, 2)
    assert ctl[0] == ctl[640] == 101
    assert all(abs(abs(psi[j]) - math.sqrt(0.5)) < 1.e-6 for j in (0,6,16,22))
    cpu_dispatch(path, 140307, buffers, 2)
    for g in (0, 1):
        base = g*640
        assert ctl[base] == 103 and ctl[base+2] == g and ctl[base+5] == 4
        assert ctl[base+64+8*4+3] == 10-g
        assert list(psi[g*16:g*16+8]) == [1.]+[0.]*7
    print("CPU feedback trajectories=2 corrected=0")


def transfer_preflight(required_mib):
    from quantum_scale import MIB, allowance, headroom
    required = required_mib * MIB
    total, available = headroom()
    if allowance(total, available, required) < required:
        raise RuntimeError(f"transfer preflight failed: need {required}, available {available}")
    print("transfer preflight", dict(required=required, available=available))


def handoff(t, backend, sender, relay, width):
    exe = t.out / f"handoff-{backend}"
    t.build("tests/regressions/compute/vq_handoff.aeth", exe, backend)

    def deliver(directory, sequence, size):
        packet = directory / "out.aqx"
        receipt = directory / "out.receipt"
        meta = struct.unpack("<QQQ32s", receipt.read_bytes())
        assert meta[:3] == (2**64 - 15, sequence, size)
        digest = hashlib.sha256()
        with packet.open("rb") as stream:
            for block in iter(lambda: stream.read(1 << 20), b""):
                digest.update(block)
        assert packet.stat().st_size == size and digest.digest() == meta[3]
        packet.replace(directory / "in.aqx")
        receipt.replace(directory / "in.receipt")

    for n in (2, width):
        with tempfile.TemporaryDirectory(dir=t.out) as name:
            work = Path(name)
            first = 4294967311
            size = 96 + 2 * 641 * 4
            t.run([exe, *sender, n, "send"], needle="retained=0", cwd=work)
            deliver(work, first, size + (32 << n))
            if n == 2:
                t.run([exe, *relay, n, "invalid"], needle="digest=1", cwd=work)
                path = work / "in.aqx"
                data = path.read_bytes()
                for bad, code in ((data[:-1], 71), (data + b"x", 71),
                                  (data[:2] + b"\0" + data[3:], 72),
                                  (data[:-1] + bytes([data[-1] ^ 1]), 73)):
                    path.write_bytes(bad)
                    t.run([exe, *relay, n, "relay"], status=code, needle=f"failure={code}", cwd=work)
                path.write_bytes(data)
            t.run([exe, *relay, n, "relay"], needle="retained=0", cwd=work)
            deliver(work, first + 1, size + (16 << n))
            done = t.run([exe, *sender, n, "finish"], needle="retained=0", cwd=work)
            assert f"bits=6,3 epoch=4 fence=2 spent={4*n+11} stale=1 replay=1" in done
            print(f"PASS AQX1 {backend} {sender[2]} → {relay[2]} → {sender[2]} 2x{n}")

def main():
    p = argparse.ArgumentParser(description=__doc__)
    options(p)
    p.add_argument("--qisac", type=Path)
    p.add_argument("--bin-dir", type=Path, help="exercise packaged tools and controllers")
    p.add_argument("--peer", choices=["metal", "vulkan"], help="also move live batches between sessions")
    p.add_argument("--bench", action="store_true")
    p.add_argument("--transfer-qubits", type=int, choices=[17, 22], default=17)
    a = p.parse_args()
    if a.bench and not a.device:
        p.error("--bench requires --device")
    if (a.peer or a.transfer_qubits == 22) and not a.device:
        p.error("device transfer testing requires --device")
    t = Tools(a)
    if a.bin_dir:
        a.qisac = a.bin_dir / "qisac"
    qc = a.qisac.resolve() if a.qisac else t.out / "qisac"
    if not a.qisac:
        t.build("src_aether/core/qisac.aeth", qc, a.backends[0], link=False)
    images = []
    for name, params in [("feedback", []), ("teleport", ["1.57", "0.42"]), ("bell_service", [])]:
        images.append(t.out / f"{name}.aqi")
        t.run([qc, "build", f"examples/vqpu/{name}.aeth", images[-1], *params])
    source = t.sysroot / "runtime/device/vqpu.aeth"
    cpu, info = t.kernel(source, "cpu")
    assert info["layout"] == 140307
    t.run([sys.executable, "-B", __file__, "--cpu-check", cpu, images[0]], needle="corrected=0")
    if a.device and a.bin_dir:
        image = t.quantum_kernel("vqpu")
    elif a.device or a.spirv:
        image, info = t.kernel(source, a.device or "vulkan")
        assert info["layout"] == 140307
    if a.peer:
        peer_args = argparse.Namespace(**vars(a))
        peer_args.device, peer_args.provider = a.peer, None
        peer_args.work_dir, peer_args.devicec = t.out / "peer", t.devicec
        peer = Tools(peer_args)
        peer_image = peer.quantum_kernel("vqpu")
    for backend in a.backends:
        app = t.out / f"resident-{backend}"
        t.build("tests/regressions/compute/vqpu_resident.aeth", app, backend)
        if a.device:
            output = t.run([app, t.provider, image, a.device, *images], needle="remaining=0")
            for needle in ("cpu_matching=256 submissions=1 passes=2 scheduling_read=0",
                           "teleport outcomes=4 restore=pre+post", "stale_rejected=1 replay_rejected=1",
                           "historical16 amplitudes=65536", "roundtrip16 amplitudes=65536",
                           "split amplitudes=256 gates=384", "deep amplitudes=256 gates=384"):
                assert needle in output, output
            print(backend, output)
        move = t.out / f"transfer-{backend}"
        t.build("tests/regressions/compute/vq_roundtrip.aeth", move, backend)
        if a.device:
            cmd = [move, t.provider, image, a.device]
            if a.transfer_qubits == 22:
                # Two CPU pools of 256 MiB, 64 MiB queue, 256 MiB for
                # the runtime, driver allocations and host temporaries.
                transfer_preflight(2 * 256 + 64 + 256)
                cmd.append("22")
            output = t.run(cmd, needle="transfer remaining=0")
            assert "logical=31 widest=3 components=2 state_bytes=96" in output
            assert f"grid={a.transfer_qubits} gates=65 amplitudes={1 << a.transfer_qubits}" in output
            print(backend, output)
        if a.peer:
            relocate = t.out / f"relocate-{backend}"
            t.build("tests/regressions/compute/vq_relocate.aeth", relocate, backend)
            args = [relocate, t.provider, image, a.device, peer.provider, peer_image, a.peer]
            if a.transfer_qubits == 22:
                # Both 192 MiB queues can be live at once, plus staging,
                # providers and the host runtime.
                transfer_preflight(2 * 192 + 256 + 1)
                args.append("22")
            output = t.run(args, needle="rollback=ok")
            assert f"relocate q={a.transfer_qubits} groups=2" in output, output
            assert output.count("checkpoint=ok pending=ok remaining=0") == 2, output
            handoff(t, backend, [t.provider, image, a.device], [peer.provider, peer_image, a.peer],
                    a.transfer_qubits)
            print(backend, output)

    if a.bench:
        from vqpu_bench import bench
        bench(t, image, a.backends[-1])
    print(json.dumps(dict(passed=len(t.records), gpu=a.device, results=str(t.out/"results.json"))))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--cpu-check"]:
        reference(*sys.argv[2:])
    else:
        main()
