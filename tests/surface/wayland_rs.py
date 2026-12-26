#!/usr/bin/env python3
"""Pure Rust wayland-rs interoperability with generated AW peers. Fully offline."""
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import shutil
import socket
import subprocess
import sys
import tomllib

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent / "systems"))
from support import Check, ROOT, options

CRATE = TESTS / "wayland_rs"
NATIVE = ROOT / "runtime/surface"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def copy_cache(home, dest):
    """Use only public sparse-index records and the archive versions in Cargo.lock."""
    registry = home / "registry"
    index = next((registry / "index").glob("index.crates.io-*/.cache"), None)
    if not index:
        raise SystemExit(f"No populated Cargo sparse index under {home}. Pass --cargo-home PATH.")
    key = index.parent.name

    def copy(src):
        dst = dest / "registry" / src.relative_to(registry)
        dst.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(src, dst)

    copy(index.parent / "config.json")
    packages = tomllib.loads((CRATE / "Cargo.lock").read_text())["package"]
    for pkg in packages:
        if "source" not in pkg:
            continue
        name = pkg["name"]
        part = str(len(name)) if len(name)<3 else "3/"+name[0] if len(name)==3 else name[:2]+"/"+name[2:4]
        copy(index / part / name)
        archive = registry / "cache" / key / f"{name}-{pkg['version']}.crate"
        if archive.exists():  # Target-specific archives may legitimately be absent.
            if sha(archive) != pkg["checksum"]:
                raise SystemExit(f"Cached package differs from lockfile: {name}")
            copy(archive)


def rust_peer(t, args):
    home = args.cargo_home
    if home is None:
        home = Path(os.environ.get("CARGO_HOME", Path.home()/".cargo"))
        if not (home / "registry/index").is_dir():
            home = Path.home()/".cargo"
    cache = t.out / "cargo-home"
    copy_cache(home, cache)
    env = {"CARGO_HOME": str(cache), "CARGO_NET_OFFLINE": "true", "CARGO_TARGET_DIR": str(t.out / "target")}
    flags = ["--manifest-path", CRATE / "Cargo.toml", "--offline", "--locked"]
    tree = t.run("cargo", "tree", *flags, "--format", "{p} [{f}]", env=env, timeout=300)
    if any(feature in tree for feature in ("client_system", "server_system", "dlopen")):
        raise RuntimeError("Expected a pure Rust wayland-backend")
    t.run("cargo", "build", *flags, "--release", "--jobs", "2", env=env, timeout=300)
    rust = t.out / "target/release/aw-rs-reference"
    if platform.system() == "Darwin":
        assert "libwayland" not in t.run("otool", "-L", rust)
    versions = {p["name"]: p["version"] for p in tomllib.loads((CRATE/"Cargo.lock").read_text())["package"]
                if p["name"].startswith("wayland-")}
    return rust, versions


def aw_peers(t, tool):
    peers = {}
    if t.sdk:
        gen = t.sdk / "protocols/wayland"
        libs = [t.sdk / "lib/libaether_wayland_protocol.a"]
        io = t.sdk / "lib/libaether_wayland_io.a"
        if io.exists():
            libs.append(io)
    else:
        gen = t.out / "wayland"
        manifest = json.loads(t.run(tool.resolve(), "wayland", "generate",
                                    ROOT / "examples/surface/xml/wayland.xml", "--out", gen))
        assert manifest["unresolved_references"] == 0
        libs = [gen / "protocol.c", NATIVE / "wayland_io.c"]
        t.cc += ["-I", NATIVE]
    for backend in t.backends:
        peer = t.out / ("aw-" + backend)
        t.run(*t.cc, "-UNDEBUG", "-I", gen, TESTS/"wayland_rs.c", *libs,
              t.library("wayland", "sys_wayland", backend), "-o", peer)
        peers[backend] = peer
    return peers, sha(gen / "protocol.h")


def exchange(t, client, server, args):
    env = dict(t.env)
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "WAYLAND_SOCKET", "WAYLAND_DEBUG", "XDG_RUNTIME_DIR"):
        env.pop(name, None)
    running = []
    try:
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        with left, right:
            for role, sock, exe in (("server", left, server), ("client", right, client)):
                fd = sock.fileno()
                cmd = [str(exe), role, str(fd), str(args.frames), str(args.syncs)]
                running.append(subprocess.Popen(cmd, pass_fds=(fd,), cwd=t.out, env=env, text=True,
                                                stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        outputs = [proc.communicate(timeout=30) for proc in reversed(running)]
        if any(p.returncode for p in running):
            raise RuntimeError(f"{client.name} to {server.name} failed: " +
                               "\n".join(err[-1200:] for _, err in outputs))
        sender, receiver = (json.loads(out) for out, _ in outputs)
        assert sender["frames"] == receiver["frames"] == receiver["fds"] == args.frames
        return sender, receiver
    finally:
        for proc in running:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def distribution(values):
    ordered = sorted(values)
    return {"samples": len(values), **{f"p{p}": ordered[math.ceil(len(values)*p/100)-1] for p in (50, 95, 99)}}


def main():
    parser = options(__doc__)
    parser.add_argument("--tool", type=Path, help="aether-protocol, required only for source builds")
    parser.add_argument("--cargo-home", type=Path, help="read-only local crates.io sparse cache")
    parser.add_argument("--rounds", type=int, default=6)
    parser.add_argument("--frames", type=int, default=16)
    parser.add_argument("--syncs", type=int, default=128)
    args = parser.parse_args()
    if not args.sdk and not args.tool:
        parser.error("--tool PATH required without --sdk")
    if not (1 <= args.rounds <= 30 and 2 <= args.frames <= 255 and 1 <= args.syncs <= 4096):
        parser.error("expected 1..30 rounds, 2..255 frames, 1..4096 syncs")
    t = Check(args)
    peers, header = aw_peers(t, args.tool)
    rust, versions = rust_peer(t, args)
    report = {
        "host": platform.system(), "arch": platform.machine(), "rust": t.run("rustc", "--version").strip(),
        "crates": versions, "lock_sha256": sha(CRATE/"Cargo.lock"), "header_sha256": header,
        "rust_peer_sha256": sha(rust), "aw_peer_sha256": {k: sha(v) for k, v in peers.items()},
        "scope": "local AF_UNIX socketpairs, two processes, pure Rust wayland-backend, no display",
        "workload": "wl_compositor 5 bound at 4; wl_shm 1; fresh 64x32 XRGB fd per frame; pool destroyed before commit",
        "timing": "same Rust client, one sync roundtrip or roundtrip after queuing frame requests. Includes peer processing, excludes startup and data creation",
        "sampling": "nearest rank, 16 pure sync warmups, rotate server order, reverse on alternate cycles",
        "rounds": args.rounds, "frames_per_round": args.frames, "syncs_per_round": args.syncs,
        "reverse": {}, "servers": {},
    }
    for backend, peer in peers.items():
        sender, _ = exchange(t, peer, rust, args)
        assert sender["fds"] == args.frames and sender["reused"] == args.frames-1
        report["reverse"][backend] = sender
    peers["rust"] = rust
    groups = {key: {"sync_ns": [], "frame_flush_ns": []} for key in peers}
    csv_path = t.out / "samples.csv"
    with csv_path.open("x", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(("round", "position", "server", "kind", "trial", "ns"))
        names = list(peers)
        for i in range(args.rounds):
            n = i % len(names)
            order = names[n:]+names[:n]
            if i // len(names) % 2:
                order.reverse()
            for pos, name in enumerate(order):
                sender, receiver = exchange(t, rust, peers[name], args)
                assert sender["released"] == args.frames and sender["pool_ids"] == 1
                if name != "rust":
                    assert receiver["reused"] == args.frames-1
                assert report["servers"].setdefault(name, {"per_connection": receiver})["per_connection"] == receiver
                for kind, count in (("sync_ns", args.syncs), ("frame_flush_ns", args.frames)):
                    assert len(sender[kind]) == count
                    groups[name][kind].extend(sender[kind])
                    writer.writerows((i+1,pos+1,name,kind,j+1,ns) for j,ns in enumerate(sender[kind]))
    for name, group in groups.items():
        report["servers"][name].update({k: distribution(v) for k,v in group.items()})
    report["samples_sha256"] = sha(csv_path)
    (t.out / "wayland_rs.json").write_text(json.dumps(report, indent=2, sort_keys=True)+"\n")
    print(t.out / "wayland_rs.json")


if __name__ == "__main__":
    main()
