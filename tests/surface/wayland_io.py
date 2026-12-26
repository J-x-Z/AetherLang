#!/usr/bin/env python3
"""Check bounded Wayland byte streams and actual descriptor ownership on POSIX."""
import hashlib
import json
import os
from pathlib import Path
import platform
import sys

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent / "systems"))
from support import Check, ROOT, options


def main():
    parser = options(__doc__)
    args = parser.parse_args()
    if os.name != "posix":
        parser.error("requires AF_UNIX streams and SCM_RIGHTS")
    t = Check(args)
    native = ROOT / "runtime/surface"
    t.cc += ["-UNDEBUG"]
    if not t.sdk:
        t.cc += ["-I", native]
        io = t.out / "wayland_io.o"
        t.run(*t.cc, "-c", native / "wayland_io.c", "-o", io)
    report = {"system": platform.system(), "architecture": platform.machine(), "backends": {}}
    for backend in t.backends:
        folder = t.out / backend
        folder.mkdir()
        if t.sdk:
            lib = t.sdk / "lib/libaether_wayland.a"
            separate = lib.with_name("libaether_wayland_io.a")
            libs = [separate, lib] if separate.is_file() else [lib]
        else:
            core = t.build(ROOT / "stdlib/sys_wayland.aeth", backend)
            lib = folder / "libaether_wayland.a"
            t.run(os.environ.get("AR", "ar"), "rcs", lib, core, io, env={"ZERO_AR_DATE": "1"})
            libs = [lib]
        binary = folder / "test-wayland-io"
        t.run(*t.cc, TESTS / "wayland_io.c", *libs, "-o", binary)
        check = json.loads(t.run(binary, timeout=30))
        assert check["fd_byte_positions"] == 36 and check["short_write_retries"] > 0
        assert check["fd_balance"] == 0
        check["archives"] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in libs}
        if not t.sdk:
            injected = folder / "test-wayland-io-injected"
            t.run(*t.cc, "-DAWS_INJECT", TESTS / "wayland_io.c",
                  TESTS / "wayland_io_fault.c", core, "-o", injected)
            assert json.loads(t.run(injected, timeout=30))["fd_balance"] == 0
            check["injected_interrupts_and_truncation"] = True
        report["backends"][backend] = check
    t.save("wayland_io", report)


if __name__ == "__main__":
    main()
