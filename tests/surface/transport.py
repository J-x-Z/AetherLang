#!/usr/bin/env python3
"""Build/check the transport adapters and actual POSIX process transfers."""
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import sys

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent / "systems"))
from support import Check, ROOT, options
sys.path.insert(0, str(ROOT / "scripts"))
from sdk_build import tool_argv

RUNTIME = ROOT / "runtime"
HEADERS = {
    "surface": ["atransport", "atransport_apr", "atransport_pixels", "atransport_region"],
    "graphics": ["gfx_transfer", "gfx_pool"],
    "systems": ["asys_ir", "asys_region", "asys_protocol"],
}


def main():
    p = options(__doc__)
    p.add_argument("--rounds", type=int, default=64)
    p.add_argument("--quick", action="store_true", help="use 8 rounds")
    args = p.parse_args()
    if args.quick:
        args.rounds = 8
    if not 1 <= args.rounds <= 256:
        p.error("--rounds must be in [1,256]")
    if os.name != "posix":
        p.error("these integration tests require POSIX sockets and process APIs")
    cc = tool_argv(os.environ.get("CC") or "cc")
    ar = tool_argv(os.environ.get("AR") or "ar")
    flags = ["-std=c11", "-O2", "-UNDEBUG", "-Wall", "-Wextra", "-Werror"]
    t = Check(args)
    mac = sys.platform == "darwin"
    posix = ["-lrt"] if sys.platform.startswith("linux") else []

    def build(folder, backend):
        inc, lib = folder / "include", folder / "lib"
        inc.mkdir()
        lib.mkdir()
        for subdir, names in HEADERS.items():
            for name in names:
                shutil.copy2(RUNTIME / subdir / (name + ".h"), inc)
        (folder / "examples").mkdir()
        shutil.copy2(ROOT / "examples/surface/transport.c", folder / "examples")

        def native(subdir, name):
            target = folder / (name + ".o")
            t.run(*cc, *flags, "-I", inc, "-c", RUNTIME / subdir / (name + ".c"), "-o", target)
            return target

        def aether(name):
            return t.build(ROOT / "stdlib" / (name + ".aeth"), backend)

        def archive(name, *objects):
            t.run(*ar, "rcs", lib / f"libaether_{name}.a", *objects, env={"ZERO_AR_DATE":"1"})

        units = ["transport", "transport_posix", "transport_apr", "transport_region", "transport_pixels"]
        if mac:
            units.append("transport_mach")
        archive("transport", aether("sys_transport"), *(native("surface", u) for u in units))
        archive("protocol_io", native("systems", "protocol_io"))
        for library, unit in (("protocol", "sys_protocol"), ("region", "sys_region"),
                              ("pool", "gfx_pool"), ("transfer", "gfx_transfer")):
            archive(library, aether(unit))

    def check(folder, sdk):
        inc, lib = sdk / "include", sdk / "lib"

        def archive(name):
            path = lib / f"libaether_{name}.a"
            if not path.is_file():
                raise SystemExit(f"missing SDK library {path}")
            return path

        def execute(name, *libs, options=(), src=None):
            target = folder / name
            t.run(*cc, *flags, "-I", inc, src or TESTS / f"{name}.c",
                  archive("transport"), *libs, *posix, "-o", target)
            return t.run(target, *options).strip()

        core = execute("transport")
        apr = execute("transport_apr", archive("protocol_io"), archive("protocol"))
        extra = [archive("region"), archive("pool")]
        for library in ("transfer", "graphics"):
            if (lib / f"libaether_{library}.a").is_file():
                extra.append(archive(library))
                break
        adapters = execute("transport_adapters", *extra)
        sample = sdk / "examples/transport.c"
        if not sample.is_file():
            sample = sdk / "examples/surface/transport.c"
        fd = json.loads(execute("transport_fd", src=sample, options=[args.rounds]))
        if (fd["rounds"] != args.rounds or fd["consumer_copy_bytes"] or fd["maps"] != 2 * args.rounds
                or fd["producer_copy_bytes"] != fd["payload_bytes"] * args.rounds
                or fd["receive_waits"] != args.rounds or fd["elapsed_ns"] <= 0):
            raise SystemExit("unexpected POSIX accounting")
        fd["verified_MiB_per_s"] = round(fd["producer_copy_bytes"] * 1e9 / 2**20 / fd["elapsed_ns"], 2)
        mach = None
        if mac:
            mach = json.loads(execute("transport_mach", "-framework", "IOSurface",
                                      "-framework", "CoreFoundation"))
        return dict(core=core, apr=apr, adapters=adapters, shared_fd=fd, iosurface=mach,
                    library_sha256=hashlib.sha256(archive("transport").read_bytes()).hexdigest())

    results = {"system": platform.system(), "arch": platform.machine(), "backends": {}}
    for name in t.backends:
        folder = t.out / name
        folder.mkdir()
        if not t.sdk:
            build(folder, name)
        results["backends"][name] = check(folder, t.sdk or folder)
    t.save("transport", results)


if __name__ == "__main__":
    main()
