#!/usr/bin/env python3
"""Diskless ARM64 Linux to native host over three local VirtIO serial ports."""
import argparse
import json
import math
import os
from pathlib import Path
import platform
import shutil
import socket
import subprocess
import time

from scanner import HERE, INIT, ROOT, checksum
from engineering04.linux_guest import initramfs

NAMES = ("control", "pixels", "input")


def percentiles(samples):
    seq = sorted(samples)
    assert seq and seq[0] > 0
    return dict(count=len(seq), **{f"p{p}": seq[math.ceil(len(seq)*p/100)-1] for p in (50, 95, 99)})


def summarize(a, console):
    host = [json.loads(row) for row in (a.work_dir / "host.jsonl").read_text().splitlines()]
    guest, progress = [json.loads(row) for row in console if row.startswith("{")]
    totals = host.pop()
    assert len(host) == totals["frames"] == guest["frames"] == a.frames
    assert a.frames == progress["blocked_encodes"] == len(progress["release_rtt_ns"])
    assert progress["input_dispatches"] == 2*a.frames
    for port in ("ctrl", "pixels", "input"):
        assert totals[port+"_tx"] == guest[port+"_rx"]
        assert totals[port+"_rx"] == guest[port+"_tx"]
    assert not totals["pixels_tx"] and totals["ctrl_tx"] == 104*a.frames
    assert totals["pixels_rx"] == sum(row["adl1"] for row in host)
    assert totals["ctrl_rx"] == sum(row["apr1"] for row in host)
    assert totals["input_tx"] == totals["input_rx"] == progress["input_dispatches"]*96
    for i, row in enumerate(host, 1):
        assert row["serial"] == i and row["generation"] == (i-1)//16+1
        assert row["mode"] == (1 if i%16 == 1 else 2 if i%4 else 3)
        assert row["apr1"] == (144 if row["mode"] == 2 else 128)
        assert sum(row["input_rtt_ns"]) <= row["hold_ns"] and row["hold_ns"] >= a.hold_us*1000
    return dict(host_bytes=totals, guest_bytes=guest, frames=a.frames, verified_pixels=64*32*a.frames,
                full_frame_equivalent_bytes=64*32*4*a.frames, guest_to_host_bytes=sum(
                    guest[k+"_tx"] for k in ("ctrl", "input", "pixels")), host_to_guest_bytes=sum(
                    totals[k+"_tx"] for k in ("ctrl", "input", "pixels")),
                generations=host[-1]["generation"], stale_deltas_rejected=host[-1]["generation"]-1,
                duplicate_commits_rejected=a.frames, blocked_encodes=progress["blocked_encodes"],
                input_dispatches_before_release=progress["input_dispatches"],
                image_modes={name: sum(row["mode"] == code for row in host)
                             for code, name in enumerate(("full", "patch", "repeat"), 1)},
                minimum_hold_us=a.hold_us, host_hold_ns=percentiles([x["hold_ns"] for x in host]),
                host_input_rtt_ns=percentiles([sample for row in host for sample in row["input_rtt_ns"]]),
                guest_release_rtt_ns=percentiles(progress["release_rtt_ns"]))


def exercise(a):
    work = a.work_dir
    work.mkdir(parents=True, exist_ok=False)
    env = dict(os.environ, TMPDIR=str(work)+"/", CLANG_MODULE_CACHE_PATH=str(work / "modules"))
    records = []

    def record(*cmd):
        row = list(map(str, cmd))
        records.append(row)
        (work / "commands.json").write_text(json.dumps(records, indent=2)+"\n")
        return row

    def run(*cmd):
        subprocess.run(record(*cmd), cwd=work, env=env, timeout=120, check=True)

    H, G = a.host_sdk, a.guest_sdk
    for item in ("examples/commit.ap", "protocols/input.generated.h", "protocols/commit/protocol.h"):
        assert checksum(H / item) == checksum(G / item), item
    run(H / "bin/aether-transport", "generate", H / "examples/commit.ap", HERE / "lanes.atr",
        "--out", work / "control")
    assert checksum(work / "control/protocol.h") == checksum(H / "protocols/commit/protocol.h")
    run(H / "bin/aether-protocol", "generate", ROOT / "examples/systems/protocol/guest.ap",
        "--out", work / "input")
    for side, sdk, cc in (("host", H, [a.cc]), ("guest", G, [a.zig, "cc", "-target", "aarch64-linux-gnu", "-s"])):
        libs = [sdk / "lib" / f"libaether_{k}.a" for k in ("transport", "protocol", "delta", "commit", "input")]
        run(*cc, "-std=c11", "-O2", "-UNDEBUG", "-Wall", "-Wextra", "-Werror", "-I", work,
            "-I", sdk / "include", "-I", sdk / "protocols", HERE / f"lanes_{side}.c", *libs, "-o", work / side)

    assets = a.assets / "arm64"
    kernel, = (assets / "boot").glob("vmlinuz*")
    cfg, = (assets / "boot").glob("config*")
    for option in ("CONFIG_VIRTIO_CONSOLE=y", "CONFIG_VIRTIO_PCI=y", "CONFIG_PCI_HOST_GENERIC=y"):
        assert option in cfg.read_text().splitlines(), option
    script = INIT + "mount -t sysfs sysfs /sys\n"
    for i, name in enumerate(NAMES, 1):
        script += f'[ "$(cat /sys/class/virtio-ports/vport0p{i}/name)" = "aether.{name}" ]\n'
    script += f"/bin/guest {a.frames}\necho AETHER-LINUX-PASS\n"
    files = {"bin/busybox": assets / "usr/bin/busybox", "init": script.encode(),
             "bin/guest": work / "guest", "aether-test-ramdisk": b""}
    libc = assets / "usr/lib/aarch64-linux-gnu"
    for name in ("ld-linux-aarch64.so.1", "libc.so.6", "libm.so.6", "librt.so.1", "libpthread.so.0"):
        files["lib/"+name] = libc / name
    ram = work / "lanes.cpio.gz"
    initramfs(files, ram)
    qemu = shutil.which(a.qemu)
    assert qemu
    cmd = [qemu, "-machine", "virt,accel=tcg", "-cpu", "cortex-a72", "-m", "384M", "-smp", "2",
           "-nodefaults", "-display", "none", "-monitor", "none", "-no-reboot", "-nic", "none",
           "-serial", "stdio", "-kernel", kernel, "-initrd", ram, "-append",
           "console=ttyAMA0 quiet panic=1 rdinit=/init", "-device", "virtio-serial-pci,id=vser"]
    ports = [socket.socketpair() for _ in NAMES]
    h = [x.fileno() for x, _ in ports]
    g = [x.fileno() for _, x in ports]
    for i, name in enumerate(NAMES):
        cmd += ["-chardev", f"socket,id={name},fd={g[i]}", "-device",
                f"virtserialport,bus=vser.0,nr={i+1},chardev={name},name=aether.{name}"]
    started = time.monotonic()
    console, host = work / "console.log", work / "host.jsonl"
    children = []
    try:
        with console.open("wb") as log, host.open("wb") as data:
            cfg = dict(cwd=work, env=env, stdin=subprocess.DEVNULL)
            children.append(subprocess.Popen(record(*cmd), pass_fds=g, stdout=log, stderr=subprocess.STDOUT, **cfg))
            for _, endpoint in ports:
                endpoint.close()
            # Hold the host descriptors through the guest's final read.
            children.append(subprocess.Popen(record(work / "host", *h, a.frames, a.hold_us),
                                             pass_fds=h, stdout=data, stderr=log, **cfg))
            assert children[1].wait(timeout=90) == 0, console.read_text(errors="replace")[-1500:]
            assert children[0].wait(timeout=15) == 0, console.read_text(errors="replace")[-1500:]
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait()
        for pair in ports:
            for endpoint in pair:
                endpoint.close()
    lines = console.read_text(errors="replace").splitlines()
    assert "AETHER-LINUX-PASS" in lines and "AETHER-LINUX-EXIT 0" in lines, lines[-8:]
    assert any(line.startswith("Linux ") and line.endswith(" aarch64") for line in lines)
    report = summarize(a, lines)
    report.update(kernel=kernel.name, host=platform.platform(), acceleration="TCG", ports=NAMES,
                  seconds_including_boot=time.monotonic()-started, sha256={
                      "kernel":checksum(kernel), "ramdisk":checksum(ram), "host_sdk":checksum(H / "sdk.json"),
                      "guest_sdk":checksum(G / "sdk.json"), "host":checksum(work / "host"),
                      "guest":checksum(work / "guest"), "policy":checksum(HERE / "lanes.atr")})
    (work / "lanes.json").write_text(json.dumps(report, indent=2)+"\n")
    print(json.dumps(report))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("host-sdk", "guest-sdk", "assets", "work-dir"):
        parser.add_argument("--"+name, type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--frames", type=int, default=128)
    parser.add_argument("--hold-us", type=int, default=2000)
    parser.add_argument("--zig", default="zig")
    parser.add_argument("--cc", default=os.environ.get("CC", "clang"))
    parser.add_argument("--qemu", default="qemu-system-aarch64")
    args = parser.parse_args()
    if not __debug__ or not 16 <= args.frames <= 512 or not 0 <= args.hold_us <= 50000:
        parser.error("enable assertions, use 16..512 frames and 0..50000 us")
    exercise(args)
