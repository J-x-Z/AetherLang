"""Scope source-path remapping and developer lookups to distribution seeds."""
import json
import os
import sys
from pathlib import Path


def seed_roots(base, checkout, target, vendor=None):
    cargo = Path(base.get("CARGO_HOME") or Path.home() / ".cargo").resolve()
    roots = {checkout.resolve(): "/aether", target.resolve(): "/build",
             cargo / "registry/src": "/rust-registry", cargo / "git/checkouts": "/rust-git"}
    if vendor is not None:
        if not vendor.is_dir():
            raise ValueError("Rust vendor root must be a directory")
        roots[vendor.resolve()] = "/rust-deps"
    if any(src == src.parent or any(ch in str(src) for ch in "\x1f\r\n") for src in roots):
        raise ValueError("invalid source prefix for distribution seed")
    return roots


def seed_environment(base, roots, *, linux_llvm=False):
    env = dict(base, AETHER_PACKAGED_SEED="1")
    env.pop("AETHER_SEED_CARGO_CONFIG", None)
    # rustc applies the last matching prefix. Remap the most specific last.
    args = [f"--remap-path-prefix={src}={dst}"
            for src, dst in sorted(roots.items(), key=lambda pair: len(pair[0].parts))]
    # Apple ld hashes its debug map into LC_UUID before Rust strips the
    # finished LTO image. Omit the map at link time for distribution seeds.
    # Keep the UUID, symbols and code signature on the shipped executable.
    if sys.platform == "darwin" and not linux_llvm:
        args.append("-Clink-arg=-Wl,-S")
    if linux_llvm:
        args.append("-Clink-arg=-Wl,-rpath,$ORIGIN/lib")
    if "CARGO_ENCODED_RUSTFLAGS" in env or "RUSTFLAGS" in env:
        previous = env.get("CARGO_ENCODED_RUSTFLAGS")
        if previous is None:
            previous = "\x1f".join(env["RUSTFLAGS"].split())
        env["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join(([previous] if previous else []) + args)
    else:
        # Append to existing Cargo config arrays. Do not shadow workspace
        # configuration by unconditionally exporting process-wide RUSTFLAGS.
        env["AETHER_SEED_CARGO_CONFIG"] = "build.rustflags=" + json.dumps(args, ensure_ascii=False)
    return env


def check_seed(seed, roots):
    # Linker strings and compile-time env! are outside rustc's path mapper.
    # Refuse a seed that still contains a known local source prefix.
    raw = seed.read_bytes()
    for src, label in roots.items():
        if os.fsencode(src) in raw:
            raise ValueError(f"unmapped {label} source path in {seed.name}, check effective Cargo flags")
