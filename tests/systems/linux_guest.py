#!/usr/bin/env python3
"""Link C ABI clients against a Linux Systems SDK and run one diskless TCG guest."""
import argparse
import json
from pathlib import Path
import sys

from support import Check, EXAMPLES, TESTS

sys.path[:0] = [str(TESTS.parent), str(TESTS.parent / "engineering04")]
from engineering04.linux_guest import ARCH, boot
from measure import checksum


INIT = """#!/bin/busybox sh
set -eu
[ "$$" = 1 ] && [ -f /aether-test-ramdisk ] || exit 64
trap 'echo AETHER-LINUX-EXIT "$?"; /bin/busybox reboot -f' EXIT
/bin/busybox uname -mrs
/bin/busybox ip link set dev lo up
cd /tmp
"""


def build(t, zig, target):
    cc = [zig, "cc", "-target", target.replace("-unknown", ""), "-O2", "-std=c11",
          "-UNDEBUG", "-s", "-I", t.sdk / "include"]
    files, archives, plan = {}, {}, []

    def client(name, source, libs, args="", flags=()):
        inputs = []
        for lib in libs.split():
            path = t.sdk / "lib" / f"libaether_{lib}.a"
            if lib not in archives:
                archives[lib] = checksum(path)
            inputs.append(path)
        exe = t.out / name
        t.run(*cc, *flags, source, *inputs, "-lm", "-lpthread", "-o", exe)
        files["bin/" + name] = exe
        # Shell arguments are fixed test literals. Paths from the host stay on the host.
        plan.append(f'echo SYSTEMS-BEGIN {name}\n/bin/{name} {args}\necho SYSTEMS-END {name}\n')

    client("ir", TESTS / "ir.c", "ir region pool")
    client("region", EXAMPLES / "region.c", "region pool")
    client("device", TESTS / "device.c", "devices device")
    client("endpoint", t.sdk / "examples/doorbell.c", "endpoint devices device region commands pool")
    client("vector", t.sdk / "examples/vector.c", "vector")
    client("queue", TESTS / "queue.c", "queue")
    client("input", TESTS / "queue_input.c", "queue", "1 65568")
    client("schedule", TESTS / "queue_schedule.c", "queue", "256")
    client("threads", TESTS / "queue_threads.c", "queue", "2048")
    client("protocol", TESTS / "protocol.c", "protocol_io protocol",
           flags=["-I", t.sdk / "examples/protocol/generated"])
    client("blocks", EXAMPLES / "blocks/host.c", "blocks")
    client("profile", TESTS / "profile.c", "profile", "capture.avp policy.avp")
    client("dx", TESTS / "dx_commands.c", "dx", flags=["-I", EXAMPLES / "dx"])
    init = INIT + "".join(plan) + "echo AETHER-LINUX-PASS\n"
    return files, archives, init.encode()


def verify(lines, target, names):
    assert any(s.startswith("Linux ") and s.endswith(" " + target.split("-")[0]) for s in lines)
    assert "AETHER-LINUX-EXIT 0" in lines
    results = {}
    for name in names:
        start, stop = "SYSTEMS-BEGIN " + name, "SYSTEMS-END " + name
        assert lines.count(start) == lines.count(stop) == 1, name
        body = lines[lines.index(start) + 1:lines.index(stop)]
        assert body, name
        results[name] = json.loads(body[0]) if len(body) == 1 and body[0].startswith("{") else body
    assert results["ir"]["fields"] == 4096 and results["ir"]["optimized"] == 13
    region = results["region"]
    assert region["two_processes"] == 1 and region["bytes"] == 4096 and region["transfers"] == 3
    device = results["device"]
    assert device["models"] == 6 and device["dispatchers"] == 2 and device["mmio"]
    assert results["endpoint"] == dict(backend="plan",pixels=0,command_bytes=120,fence=12345,gpu_ns=0)
    assert len(results["input"])==12
    assert all(int(v.split(",")[4])==65568 for v in results["input"])
    assert results["vector"][0].startswith("5 queue entries -> 40 bytes, path ")
    assert results["queue"][0].startswith("queue wire,") and results["queue"][0].endswith("passed")
    assert results["threads"][:2] == ["fifo=SPSC producers=1 verified=2048",
                                       "fifo=MPSC producers=4 verified=8192"]
    for i, ring in enumerate(("split", "packed")):
        assert results["schedule"][i].startswith(f"random={ring} batches=256 ")
        assert results["threads"][2+i].startswith(f"ring={ring} async=2048 workers=2 ")
    proto = results["protocol"]
    assert proto["abi"] == 1 and proto["message_roundtrips"] == 28
    assert proto["unix"] and proto["tcp_loopback"] and proto["shared_processes"] == 2 and proto["frames"] == 20000
    assert results["blocks"] == ["result=2147483648 overflow=1 steps=3"]
    assert results["profile"]["record_calls"] == 65536
    assert results["dx"][0].startswith("DX command states,") and results["dx"][0].endswith("passed")
    return results


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sdk", required=True, type=Path)
    p.add_argument("--arch", required=True, choices=ARCH)
    p.add_argument("--linux-dir", required=True, type=Path, help="offline kernel and rootfs tree")
    p.add_argument("--work-dir", required=True, type=Path)
    p.add_argument("--zig", default="zig")
    args = p.parse_args()
    t = Check(args)
    assets = args.linux_dir.resolve(strict=True)
    files, archives, init = build(t, args.zig, ARCH[args.arch][0])
    binaries = {Path(k).name: checksum(v) for k, v in files.items()}
    report = boot(args.arch, assets, t.out, files, init, 120)
    results = verify(report.pop("console"), report["target"], binaries)
    report.update(archives=archives, binaries=binaries, results=results,
                  execution="TCG, CPU only", timings="diagnostic only")
    t.save("linux", report)


if __name__ == "__main__":
    main()
