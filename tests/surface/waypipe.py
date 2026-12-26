#!/usr/bin/env python3
"""Local Waypipe reference. No SSH, network, system display or user compositor.

Minimal wl_compositor v4 and wl_shm v1 endpoints exchange an actual mapped
buffer through a pair of Waypipe processes. The observer only relays the
opaque Waypipe byte stream and counts bytes at compositor commit boundaries.
"""
import argparse
import array
import csv
import errno
import hashlib
import json
import math
import mmap
import os
from pathlib import Path
import platform
import random
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

HERE = Path(__file__).resolve()
ROOT = HERE.parents[2]
WIDTH, HEIGHT = 640, 360
STRIDE = WIDTH * 4
SIZE = HEIGHT * STRIDE
SCENES = ("desktop", "editor", "scroll", "dense")


def frames(samples):
    """Shared deterministic fixture. The first frame of each scene resets history."""
    bg = b"".join(struct.pack("<I", 0xff000000 | (y*1271 + x//12))
                  for y in range(HEIGHT) for x in range(WIDTH))
    rng = random.Random(20261226)
    full = (0, 0, WIDTH, HEIGHT)
    for scene in SCENES:
        pixels = bytearray(bg)
        yield scene, 0, bg, full
        for i in range(1, samples + 1):
            damage = full
            if scene == "editor":
                x, y = i*29 % (WIDTH-16), i*13 % (HEIGHT-12)
                damage = (x, y, 16, 12)
                for j in range(y, y+12):
                    at = j*STRIDE+x*4
                    pixels[at:at+64] = struct.pack("<I", 0xff00aa00+i)*16
            elif scene == "scroll":
                pixels[:-12*STRIDE] = pixels[12*STRIDE:]
                for j in range(12):
                    at = (HEIGHT-12+j)*STRIDE
                    pixels[at:at+STRIDE] = struct.pack("<I", 0xff118800+i*13+j)*WIDTH
            elif scene == "dense":
                pixels[:] = rng.randbytes(SIZE)
                pixels[3::4] = b"\xff"*(WIDTH*HEIGHT)
            yield scene, i, bytes(pixels), damage


def message(obj, opcode, *fields):
    payload = bytearray()
    for value in fields:
        if isinstance(value, str):
            data = value.encode("ascii")+b"\0"
            payload += struct.pack("<I", len(data))+data+bytes(-len(data)%4)
        else:
            payload += struct.pack("<I", value)
    return struct.pack("<II", obj, ((8+len(payload)) << 16) | opcode)+payload


class Endpoint:
    def __init__(self, channel):
        self.channel = channel
        self.channel.settimeout(45)
        self.data = bytearray()
        self.fds = []

    def read(self):
        while True:
            if len(self.data) >= 8:
                obj, op, n = struct.unpack_from("<IHH", self.data)
                assert n >= 8 and n%4 == 0
                if len(self.data) >= n:
                    payload = bytes(self.data[8:n])
                    del self.data[:n]
                    return obj, op, payload
            data, aux, flags, _ = self.channel.recvmsg(65536, socket.CMSG_SPACE(16))
            if not data:
                raise EOFError("Wayland endpoint disconnected")
            assert not flags & socket.MSG_CTRUNC
            self.data.extend(data)
            for level, kind, values in aux:
                assert level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS
                self.fds.extend(array.array("i", values))

    def expect(self, obj, op, *fields):
        received = self.read()
        assert received == (obj, op, message(obj, op, *fields)[8:]), received


def registry():
    return (message(2, 0, 1, "wl_compositor", 4), message(2, 0, 2, "wl_shm", 1))


def fixture(samples):
    assert os.environ.get("AETHER_WAYPIPE_FIXTURE") == "1"
    images = list(frames(samples))
    with socket.socket(fileno=int(os.environ["WAYLAND_SOCKET"])) as s, tempfile.TemporaryFile(dir=".") as file:
        ep = Endpoint(s)
        s.sendall(message(1, 1, 2)+message(1, 0, 3))
        for event in registry():
            received = ep.read()
            assert received == (2, 0, event[8:])
        ep.expect(3, 0, 0)
        ep.expect(1, 1, 3)
        s.sendall(message(2, 0, 1, "wl_compositor", 4, 4)+message(2, 0, 2, "wl_shm", 1, 5))
        ep.expect(5, 0, 0)
        ep.expect(5, 0, 1)
        s.sendall(message(4, 0, 6))
        file.truncate(SIZE)
        pool = message(5, 0, 7, SIZE)
        fd = (socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [file.fileno()]))
        written = s.sendmsg([pool], [fd])
        assert written == len(pool)
        s.sendall(message(7, 0, 8, 0, WIDTH, HEIGHT, STRIDE, 1))
        times = []
        with mmap.mmap(file.fileno(), SIZE, access=mmap.ACCESS_WRITE) as buf:
            for index, (_, _, pixels, damage) in enumerate(images):
                buf[:] = pixels
                requests = (message(6, 1, 8, 0, 0)+message(6, 9, *damage)
                            +message(6, 3, 9)+message(6, 6))
                start = time.monotonic_ns()
                s.sendall(requests)
                ep.expect(8, 0)
                ep.expect(9, 0, index)
                ep.expect(1, 1, 9)
                times.append(time.monotonic_ns()-start)
        assert not ep.fds
        Path("times.json").write_text(json.dumps(times)+"\n")


def compositor(channel, images, counters):
    ep = Endpoint(channel)
    ep.expect(1, 1, 2)
    ep.expect(1, 0, 3)
    channel.sendall(b"".join(registry())+message(3, 0, 0)+message(1, 1, 3))
    ep.expect(2, 0, 1, "wl_compositor", 4, 4)
    ep.expect(2, 0, 2, "wl_shm", 1, 5)
    channel.sendall(message(5, 0, 0)+message(5, 0, 1))
    ep.expect(4, 0, 6)
    ep.expect(5, 0, 7, SIZE)
    assert len(ep.fds) == 1
    fd = ep.fds.pop()
    try:
        assert os.fstat(fd).st_size >= SIZE
        pixels = mmap.mmap(fd, SIZE, access=mmap.ACCESS_READ)
    finally:
        os.close(fd)
    results = []
    prior = (0, 0)
    with pixels:
        ep.expect(7, 0, 8, 0, WIDTH, HEIGHT, STRIDE, 1)
        for index, (scene, i, expected, damage) in enumerate(images):
            ep.expect(6, 1, 8, 0, 0)
            ep.expect(6, 9, *damage)
            ep.expect(6, 3, 9)
            ep.expect(6, 6)
            snapshot = tuple(counters)
            assert pixels[:] == expected, f"SHM mismatch at {scene} frame {i}"
            results.append((snapshot[0]-prior[0], snapshot[1]-prior[1]))
            prior = snapshot
            channel.sendall(message(8, 0)+message(9, 0, index)+message(1, 1, 9))
    assert not ep.fds
    return results


def listen(path):
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(path)
    sock.listen(1)
    sock.settimeout(30)
    return sock


def pump(src, dest, idx, counters, errors):
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            counters[idx] += len(data)
            dest.sendall(data)
        try:
            dest.shutdown(socket.SHUT_WR)
        except OSError as exc:
            if exc.errno != errno.ENOTCONN:
                raise
    except (BrokenPipeError, ConnectionResetError):
        pass  # final shutdown; all complete frames independently verified
    except Exception as exc:
        errors.append(repr(exc))


def loopback(program, method, images, samples):
    os.mkdir(method, 0o700)
    os.chdir(method)
    processes = []
    env = {"HOME": os.getcwd(), "PATH": os.environ["PATH"], "XDG_RUNTIME_DIR": ".",
           "WAYLAND_DISPLAY": "compositor", "TMPDIR": ".", "AETHER_WAYPIPE_FIXTURE": "1"}
    common = [program, "-o", "-n", "--threads", "1", "-c", method, "--socket"]

    def start(name, command):
        with open(name+".log", "wb") as log:
            p = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=subprocess.STDOUT, start_new_session=True)
        processes.append(p)
        return p

    try:
        with listen("./compositor") as display, listen("./in") as incoming:
            client = start("client", common+["./out", "client"])
            for _ in range(400):
                if Path("out").exists() or client.poll() is not None:
                    break
                time.sleep(.005)
            assert Path("out").is_socket(), "Waypipe client did not bind"
            server = start("server", common+["./in", "--display", "mock", "server",
                                              sys.executable, "-B", str(HERE), "--fixture", str(samples)])
            with incoming.accept()[0] as up, socket.socket(socket.AF_UNIX) as down:
                down.connect("./out")
                up.settimeout(50)
                down.settimeout(50)
                counters, errors = [0, 0], []
                threads = [threading.Thread(target=pump, args=(src, dst, i, counters, errors), daemon=True)
                           for i, (src, dst) in enumerate(((up, down), (down, up)))]
                for thread in threads:
                    thread.start()
                with display.accept()[0] as channel:
                    traffic = compositor(channel, images, counters)
                for thread in threads:
                    thread.join(timeout=5)
                assert not errors and all(not t.is_alive() for t in threads), errors
            status = server.wait(timeout=5), client.wait(timeout=5)
            assert status == (0, 0), status
        times = json.loads(Path("times.json").read_text())
        assert len(times) == len(images)
        return [(sent, received, timing) for (sent, received), timing in zip(traffic, times)]
    finally:
        for p in reversed(processes):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait(timeout=5)
        for path in ("in", "out", "compositor"):
            if Path(path).is_socket():
                Path(path).unlink()
        os.chdir("..")


def run(*args, data=None):
    p = subprocess.run(list(map(str, args)), input=data, capture_output=True, timeout=120)
    if p.returncode:
        raise SystemExit(f"{Path(args[0]).name} returned {p.returncode}\n{p.stderr.decode(errors='replace')[-1000:]}")
    return p.stdout.decode()


def build_delta(args):
    include = args.sdk / "include" if args.sdk else ROOT / "runtime/surface"
    flags = ["-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", include]
    libs = []
    if args.codec_prefix:
        flags += ["-I", args.codec_prefix / "include", "-DADELTA_WITH_ZSTD", "-DADELTA_WITH_LZ4"]
        libs += ["-L", args.codec_prefix / "lib", "-llz4", "-lzstd"]
    if args.sdk:
        objects = [args.sdk / "lib/libaether_delta.a"]
    else:
        run(args.compiler, "build", ROOT / "stdlib/gfx_delta.aeth", "--sysroot", ROOT,
            "--backend", "llvm", "-O2", "--emit-obj", "-o", "delta.o")
        objects = ["delta.o", include / "delta_codec.c"]
    run("cc", *flags, HERE.with_name("waypipe_delta.c"), *objects, *libs, "-o", "delta")
    return hashlib.sha256(Path("delta").read_bytes()).hexdigest()


def codec_run(images, method, samples):
    cap = {"none": 0, "lz4": 2, "zstd": 4}[method]
    output = []
    for name, scene in zip(SCENES, (0, 1, 3, 4)):
        payload = b"".join(struct.pack("<IIII", *rect)+pixels
                           for kind, _, pixels, rect in images if kind == name)
        rows = run("./delta", cap, scene, samples, data=payload).splitlines()
        assert len(rows) == samples+1
        for i, row in enumerate(rows):
            trial, size, mode, codec, copies, ns = map(int, row.split(","))
            assert trial == i
            output.append((size, mode, codec, copies, ns))
    return output


def bench(program):
    result = run(program, "--threads", "1", "bench")
    Path("bench.txt").write_text(result)
    # Keep the complete original output as well as machine-readable rows.
    rates = r"\(([\de.+-]+)±[\d.]+%,([\de.+-]+)±[\d.]+%\) bytes/sec, ratio ([\d.]+)"
    line = re.compile(r"^(\S+):\s+text-like "+rates+" image-like "+rates)
    rows = []
    for record in result.splitlines():
        match = line.match(record)
        if not match:
            continue
        for label, offset in (("text", 2), ("image", 5)):
            rows.append([match[1], label, float(match[offset]), float(match[offset+1]), float(match[offset+2])])
    if rows:
        with open("bench.csv", "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(("method", "pattern", "diff_compress_Bps", "decompress_apply_Bps", "ratio"))
            writer.writerows(rows)
    return {"measured_rows": len(rows), "output_sha256": hashlib.sha256(result.encode()).hexdigest(),
            "scope": "Waypipe own artificial single-thread bench; no ADL1 or socket timing"}


def distribution(values):
    ordered = sorted(values)
    return {f"p{p}": ordered[math.ceil(len(values)*p/100)-1] for p in (50, 95, 99)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--waypipe", type=Path, default=shutil.which("waypipe"))
    parser.add_argument("--work-dir", type=Path, required=True)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--compiler", type=Path)
    src.add_argument("--sdk", type=Path)
    parser.add_argument("--codec-prefix", type=Path, help="enable negotiated LZ4/Zstd in ADL1")
    parser.add_argument("--samples", type=int, default=11)
    parser.add_argument("--no-bench", action="store_true", help="omit Waypipe's separate synthetic benchmark")
    args = parser.parse_args()
    if not args.waypipe or not 1 <= args.samples <= 31:
        parser.error("requires installed Waypipe 0.11 and 1..31 samples")
    for key in ("compiler", "sdk", "waypipe", "codec_prefix", "work_dir"):
        if getattr(args, key):
            setattr(args, key, Path(getattr(args, key)).resolve())
    args.work_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    if any(args.work_dir.iterdir()):
        parser.error("use an empty work directory")
    os.chdir(args.work_dir)
    os.environ["TMPDIR"] = str(args.work_dir)
    version = run(args.waypipe, "--version").strip()
    if not version.startswith("waypipe 0.11."):
        parser.error("this fixture targets the Waypipe 0.11 command line")
    report = {
        "version": version, "host": platform.system(), "arch": platform.machine(),
        "waypipe_sha256": hashlib.sha256(args.waypipe.read_bytes()).hexdigest(),
        "delta_sha256": build_delta(args), "delta": "sdk" if args.sdk else "llvm",
        "samples_per_case": args.samples, "width": WIDTH, "height": HEIGHT,
        "format": "XRGB8888", "full_bytes": SIZE, "threads": 1,
        "scope": "two local Waypipe processes, private Unix sockets, synthetic shm endpoints, no network or display",
        "bytes": "Waypipe tunnel commit-to-commit deltas include protocol and control traffic. ADL1 forward packets include headers but no external ACK",
        "time": "Waypipe app request to release/done/delete with relay and compositor verification; ADL1 local encode+decode+finish without sockets or verification",
        "percentiles": "nearest rank, excluding one reset per scene per method. P99 equals maximum at these sample sizes",
        "delta_policy": "tile 16, 12 Mbit/s prior, full scan except trusted editor damage; optional codec may decline",
        "cases": [],
    }
    if not args.no_bench:
        report["bench"] = bench(args.waypipe)
    images = list(frames(args.samples))
    digest = hashlib.sha256()
    for _, _, pixels, rect in images:
        digest.update(struct.pack("<IIII", *rect))
        digest.update(pixels)
    report["input_sha256"] = digest.hexdigest()
    methods = ["none"]+[m for m in ("lz4", "zstd") if f"{m}: true" in version]
    header = ["method", "scene", "trial", "forward_bytes", "return_bytes", "app_roundtrip_ns",
              "delta_bytes", "delta_mode", "delta_codec", "delta_copied_bytes", "delta_local_ns"]
    with open("samples.csv", "x", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(header)
        for method in methods:
            traffic = loopback(args.waypipe, method, images, args.samples)
            comparable = method == "none" or args.codec_prefix is not None
            delta = codec_run(images, method, args.samples) if comparable else [("",)*5]*len(images)
            assert len(traffic) == len(delta) == len(images)
            for index, scene in enumerate(SCENES):
                block = []
                for trial in range(args.samples+1):
                    k = index*(args.samples+1)+trial
                    assert images[k][:2] == (scene, trial)
                    row = (method, scene, trial, *traffic[k], *delta[k])
                    writer.writerow(row)
                    if trial:
                        block.append(row)
                case = {"method": method, "scene": scene}
                for col in (3, 4, 5, 6, 9, 10):
                    if block[0][col] != "":
                        case[header[col]] = distribution([row[col] for row in block])
                if comparable:
                    case["delta_compressed"] = sum(bool(row[8]) for row in block)
                report["cases"].append(case)
            file.flush()
    report["verified_waypipe_frames"] = len(images)*len(methods)
    report["verified_delta_frames"] = len(images)*(len(methods) if args.codec_prefix else 1)
    report["samples_sha256"] = hashlib.sha256(Path("samples.csv").read_bytes()).hexdigest()
    Path("waypipe.json").write_text(json.dumps(report, indent=2, sort_keys=True)+"\n")
    print(args.work_dir / "waypipe.json")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--fixture":
        fixture(int(sys.argv[2]))
    else:
        main()
