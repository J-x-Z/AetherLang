"""Exercise CLI shots, broadcast messages and resident histogram reduction."""

import argparse
import ctypes as ct
import math
import os
import re
from pathlib import Path

from device_support import ROOT, Tools, cpu_dispatch, options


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    options(parser)
    parser.add_argument("--bin-dir", type=Path, help="use packaged tools directly")
    args = parser.parse_args()
    if args.bin_dir:
        args.bin_dir = args.bin_dir.resolve()
        args.devicec = args.bin_dir / "devicec"
    t = Tools(args)
    root = args.bin_dir or ROOT
    sample = root / "runtime/device/sample.aeth"
    cpu_reduction(t.kernel(sample, "cpu")[0])
    if args.device:
        vq = t.kernel(root / "runtime/device/vqpu.aeth")[0]
        reduce = t.kernel(sample)[0]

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
            source = ROOT / f"examples/vqpu/{name}.aeth"
            image = t.out / f"{name} image.aqi"
            jxz("build", source, image, *params)
            return image

        bell = build("bell_service")
        feedback = build("feedback")
        teleport = build("teleport", 0.73, -0.52)
        router = build("router")
        jxz("run", feedback, 31, needle="live=0")
        if args.bin_dir:
            checkpoint = t.out / "reloaded.aqs"
            t.run([tools / "qresume", "save", teleport, checkpoint, 2], needle="live=0")
            t.run([tools / "qresume", "resume", teleport, checkpoint], needle="epoch=2")

        def collect(mode, image, shots, seed, mask, *messages, parallel=1023, error=None):
            extra = [t.provider, vq, reduce, parallel] if mode in ("metal", "vulkan") else []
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
                expected_id = 2 if mode == "metal" else 3
                n = math.ceil(shots / parallel)
                submits = n * (3 + len(messages))
                length = 4 * ((1 << mask.bit_count()) + 4)
                for text in [
                    f"backend={expected_id} ",
                    f"batches={n} ",
                    f"submits={submits} ",
                    f"syncs={submits} ",
                    f"downloaded={length} ",
                ]:
                    assert text in out, out
                assert re.search(r" device=\S", out), out
            return counts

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
        if args.device:
            collect(args.device, feedback, 1, 7, 1, parallel=4097, error=1)
            jxz("sample", args.device, feedback, 1, 0, 1, t.provider, vq, vq, 1, status=1, needle="status=30")
    print("PASS", len(t.records), "checks", args.device or "CPU")


if __name__ == "__main__":
    main()
