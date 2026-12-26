"""Cross-link a Systems SDK client and inspect the PE. Never start the client."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct

from support import Check, TESTS


MACHINES = {"aarch64": 0xaa64, "x86_64": 0x8664}
ARCHIVES = set("blocks commands device devices dx endpoint ir pool profile protocol "
               "protocol_io queue region vector".split())
EVENTS = {"CreateEventW", "SetEvent", "WaitForSingleObject", "CloseHandle"}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_sdk(c, reader):
    m = json.loads((c.sdk / "sdk.json").read_text())
    arch = m["arch"]
    assert m["system"] == "Windows" and m["abi"] == 1 and arch in MACHINES
    assert m["target"] == arch + "-pc-windows-gnu"
    assert m["features"]["windows_events"] is True and m["features"]["posix_sockets"] is False
    assert ARCHIVES <= m["archives"].keys(), "incomplete SDK archive set"
    libs = sorted((c.sdk / "lib").glob("*.a"))
    assert {p.name for p in libs} == {"libaether_" + k + ".a" for k in m["archives"]}
    inputs = libs + list((c.sdk / "include").rglob("*.h"))
    for path in inputs:
        assert m["files"][path.relative_to(c.sdk).as_posix()] == digest(path), path
    headers = c.run(reader, "--file-headers", *libs)
    expected = Counter((lib, obj) for lib, items in m["archives"].items() for obj in items)
    actual = Counter(re.findall(r"^File: .*libaether_(\w+)\.a\(([^)]+)\)$", headers, re.M))
    assert actual == expected, (expected - actual, actual - expected)
    machines = re.findall(r"Machine: \S+ \((0x\w+)\)", headers)
    assert len(machines) == len(actual) and all(int(v, 16) == MACHINES[arch] for v in machines)
    return m, libs, len(actual)


def verify_calls(c, reader, objects):
    # Require actual code/data relocations from the client, including all of
    # the installed queue API. Archive symbol presence alone is insufficient.
    relocations = c.run(reader, "--relocations", *objects)
    calls = set(re.findall(r"IMAGE_REL_\w+ (\w+) \(", relocations))
    queue = (c.sdk / "include/asys_queue.h").read_text()
    required = set(re.findall(r"\b(aq_\w+)\s*\(", queue))
    assert {"aq_write_u64", "aq_signal_wait", "aq_complete", "aq_poll"} <= required
    required.update("windows_devices windows_queue asdev_mmio asdev_restore asdev_take "
                    "asdev_finish asdev_read_view asys_execute asys_region_open asys_release "
                    "ag_pool_alloc ag_cmd_replay ag_cmd_expand adx_abi asys_blocks_abi "
                    "asys_vector_abi avp_count ap_abi ap_socket_transport".split())
    for name in ("console", "timer", "input", "sensor", "shared_mem", "gpu"):
        required.update(("avd_" + name + "_new", "avd_" + name + "_mmio"))
    assert required <= calls, sorted(required - calls)
    return sorted(required)


def verify_pe(c, reader, exe, arch):
    data = exe.read_bytes()
    assert data[:2] == b"MZ"
    off, = struct.unpack_from("<I", data, 60)
    assert data[off:off+4] == b"PE\0\0"
    machine, sections = struct.unpack_from("<HH", data, off+4)
    assert machine == MACHINES[arch] and sections > 0
    report = c.run(reader, "--file-headers", "--coff-imports", exe)
    assert "Magic: 0x20B" in report and "IMAGE_SUBSYSTEM_WINDOWS_CUI" in report
    assert "IMAGE_FILE_EXECUTABLE_IMAGE" in report and "IMAGE_FILE_DLL " not in report
    assert int(re.search(r"AddressOfEntryPoint: (0x\w+)", report)[1], 16)
    dlls = {}
    for block in re.findall(r"Import \{([^}]+)\}", report):
        dll = re.search(r"Name: (\S+)", block)[1].lower()
        dlls[dll] = re.findall(r"Symbol: (\S+)", block)
    assert EVENTS <= set(dlls.get("kernel32.dll", [])), dlls
    crt = {symbol for dll, symbols in dlls.items() for symbol in symbols
           if dll.startswith("api-ms-win-crt-") or dll in ("msvcrt.dll", "ucrtbase.dll")}
    assert {"malloc", "free"} <= crt and {"_assert", "_wassert"} & crt, crt
    return dict(machine=hex(machine), sections=sections, sha256=digest(exe), bytes=len(data),
                imports=dlls)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sdk", required=True, type=Path)
    p.add_argument("--work-dir", required=True, type=Path)
    p.add_argument("--zig", default="zig")
    p.add_argument("--readobj", default="llvm-readobj")
    args = p.parse_args()
    c = Check(args)
    manifest, libs, members = verify_sdk(c, args.readobj)
    arch = manifest["arch"]
    cc = [args.zig, "cc", "-target", arch + "-windows-gnu", "-O2", "-UNDEBUG"]
    sources = c.out / "source"
    sources.mkdir()
    shutil.copyfile(TESTS / "queue_fixture.h", sources / "queue_fixture.h")
    objects = []
    for name, entry in [("device", "windows_devices"), ("queue", "windows_queue"),
                        ("windows_client", None)]:
        src = sources / (name + ".c")
        shutil.copyfile(TESTS / src.name, src)
        obj = c.out / (name + ".obj")
        rename = ["-Dmain=" + entry] if entry else []
        c.run(*cc, "-std=c11", "-I", c.sdk / "include", *rename, "-c", src, "-o", obj)
        objects.append(obj)
    calls = verify_calls(c, args.readobj, objects)
    exe = c.out / "windows_client.exe"
    c.run(*cc, "-s", *objects, "-Wl,--whole-archive", *libs, "-Wl,--no-whole-archive",
          "-o", exe, timeout=300)
    pe = verify_pe(c, args.readobj, exe, arch)
    report = dict(target=manifest["target"], sdk_sha256=digest(c.sdk / "sdk.json"),
                  archives=len(libs), members=members, client_relocations=calls, pe=pe,
                  expected_posix_socket_result="AP_UNSUPPORTED", target_execution=False)
    (c.out / "windows_link.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(dict(target=manifest["target"], archives=len(libs), members=members,
                          checked_calls=len(calls), exe=str(exe), sha256=pe["sha256"],
                          target_execution=False)))


if __name__ == "__main__":
    main()
