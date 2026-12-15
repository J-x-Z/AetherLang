"""A private x86-64 initramfs for the offline Linux acceptance tests."""

import gzip
import hashlib
import stat


def guest(run, out, image, binaries, ram=384):
    # Build a private, in-memory root. No host shares, disks or network.
    archive = bytearray()

    def member(name, mode, data=b"", rdev=(0, 0)):
        fields = (len(archive) + 1, mode, 0, 0, 1, 0, len(data), 0, 0, *rdev, len(name) + 1, 0)
        archive.extend(("070701" + "".join(f"{k:08x}" for k in fields) + name + "\0").encode("ascii"))
        archive.extend(bytes((-len(archive)) % 4))
        archive.extend(data)
        archive.extend(bytes((-len(archive)) % 4))

    member("dev", stat.S_IFDIR | 0o755)
    member("dev/console", stat.S_IFCHR | 0o600, rdev=(5, 1))
    member("tmp", stat.S_IFDIR | 0o1777)
    for name in binaries:
        member(name, stat.S_IFREG | 0o755, (out / name).read_bytes())
    member("TRAILER!!!", 0)
    (out / "root.gz").write_bytes(gzip.compress(archive, mtime=0))
    image = image.resolve(strict=True)
    (out / "kernel.sha256").write_text(hashlib.sha256(image.read_bytes()).hexdigest() + "\n")
    serial = run(
        [
            "qemu-system-x86_64",
            "-machine",
            "pc,accel=tcg",
            "-cpu",
            "max",
            "-smp",
            "1",
            "-m",
            f"{ram}M",
            "-no-reboot",
            "-nodefaults",
            "-display",
            "none",
            "-nic",
            "none",
            "-serial",
            "stdio",
            "-kernel",
            image,
            "-initrd",
            out / "root.gz",
            "-append",
            "console=ttyS0 quiet rdinit=/init panic=1",
        ]
    )
    (out / "guest.log").write_text(serial)
    return serial
