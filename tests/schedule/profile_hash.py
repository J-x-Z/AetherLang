#!/usr/bin/env python3
"""Check the private schedule profiler's streaming adapter on POSIX hosts."""
import argparse
import ctypes as ct
import errno
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
Digest = ct.c_ubyte * 32


def provider(cc, dest, force_portable):
    path = dest / ("portable.so" if force_portable else "default.so")
    flags = ["-DAETHER_PORTABLE_PROFILE_HASH"] if force_portable else []
    link = ["-dynamiclib"] if sys.platform == "darwin" else ["-fPIC", "-shared"]
    subprocess.run([cc, "-O2", "-std=c11", *flags, *link, ROOT / "runtime/compute/metrics.c",
                    "-o", path], check=True)
    lib = ct.CDLL(str(path))
    lib.aether_profile_hash_available.argtypes = []
    lib.aether_profile_hash_available.restype = ct.c_int
    fn = lib.aether_profile_hash
    fn.argtypes = [ct.c_int, ct.c_uint64, ct.POINTER(ct.c_ubyte)]
    fn.restype = ct.c_int
    enabled = sys.platform == "darwin" and not force_portable
    assert lib.aether_profile_hash_available() == int(enabled)
    if not enabled:
        assert fn(-1, 0, Digest()) != 0
        return None
    return fn


def check(fn, path):
    sentinel = bytes([0xa5]) * 32
    for length in (0, 1, 55, 56, 63, 64, 65, 16383, 16384, 16385, 32768, 65539):
        msg = (bytes(range(256)) * (length // 256 + 1))[:length]
        path.write_bytes(b"skip" + msg)
        for limit in (length, length + 1, 2**64 - 1, max(0, length - 1)):
            out = Digest.from_buffer_copy(sentinel)
            with path.open("rb", buffering=0) as stream:
                stream.seek(4)
                rc = fn(stream.fileno(), limit, out)
                assert stream.tell() == 4 + min(length, limit + 1)
            if limit < length:
                assert rc == errno.EFBIG and bytes(out) == sentinel
            else:
                assert rc == 0 and bytes(out) == hashlib.sha256(msg).digest()
    out = Digest.from_buffer_copy(sentinel)
    assert fn(-1, 1024, out) == errno.EBADF and bytes(out) == sentinel
    # Deliver less than a block on a still-open pipe. EAGAIN on the next read
    # must abort without publishing the digest of a valid-looking prefix.
    fd, writer = os.pipe()
    try:
        os.set_blocking(fd, False)
        assert os.write(writer, b"short") == 5
        assert fn(fd, 100, out) == errno.EAGAIN and bytes(out) == sentinel
    finally:
        os.close(fd)
        os.close(writer)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--cc", default=os.environ.get("CC", "cc"))
    args = parser.parse_args()
    dest = Path(tempfile.mkdtemp(dir=args.work_dir, prefix="profile-hash-"))
    provider(args.cc, dest, True)
    fn = provider(args.cc, dest, False)
    if fn is not None:
        check(fn, dest / "test.bin")
        print("native digest, limit, position, interrupted stream and error checks passed")
    else:
        print("portable selection checked, no native profile hash on this host")


if __name__ == "__main__":
    main()
