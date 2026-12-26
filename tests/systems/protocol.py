"""Compile the guest schema, check wire compatibility and exercise local transports."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct

from support import Check, options, ROOT, TESTS, NATIVE, EXAMPLES


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def legacy_schema(text):
    lines, keep = [], True
    for line in text.splitlines():
        words = line.split()
        if not words:
            continue
        if words[0] == "protocol":
            line = " ".join(words[:4] + ["1"])
        if words[0] == "message":
            keep = int(words[4]) == 1
        if keep and (words[0] != "field" or words[-1] == "1"):
            lines.append(line)
    return "\n".join(lines) + "\n"


def check_schema(t, tool, schema, package, lib, folder):
    t.run(tool, "compat", schema, package / "schema.ap")
    layout = json.loads((package / "layout.json").read_text())
    assert len(layout["messages"]) == 10 and layout["header_bytes"] == 56
    ir = json.loads((package / "protocol.ir.json").read_text())
    assert ir["schema"] == "aether.protocol.ir.v1" and ir["wire"] == "APR1"
    assert ir["features"] == 31 and ir["header"] == 56
    assert ir["messages"][0]["flags"] == 40  # handle and versioned layout
    assert ir["messages"][0]["min_body"] == 32 and ir["messages"][0]["max_body"] == 48
    assert ir["messages"][2]["args"][-1]["type"] == "bytes"
    assert ir["messages"][4]["reply_to"] == 4
    for lowered, msg in zip(ir["messages"], layout["messages"], strict=True):
        assert (lowered["opcode"], lowered["kind"]) == (msg["id"], msg["kind"])
        assert lowered["max_body"] == msg["fixed_bytes"] + msg["max_tail"]
        assert all(a["offset"] == b["offset"] for a,b in zip(lowered["args"],msg["fields"]))
    assert [x["offset"] for x in layout["messages"][-1]["fields"]] == [0, 8, 16, 20, 22, 24]
    old = folder / "v1.ap"
    old.write_text(legacy_schema((package / "schema.ap").read_text()))
    t.run(tool, "compat", old, schema)
    t.run(tool, "compat", schema, old, expect=1)
    incompatible = folder / "changed.ap"
    for a, b in [("field x i32", "field x u32"), ("error busy 2", "error busy 10"),
                 ("field time_ns u64 2", "field time_ns u64 1"), ("bytes content 65536", "bytes content 32")]:
        incompatible.write_text(schema.read_text().replace(a, b, 1))
        t.run(tool, "check", incompatible)
        t.run(tool, "compat", old, incompatible, expect=1)
    previous = digest(package / "schema.ap")
    t.run(tool, "generate", schema, "--out", package, expect=1)
    assert digest(package / "schema.ap") == previous
    invalid = folder / "invalid.ap"
    for a, b in [("window_event", "../window"), ("feature gpu 8", "feature gpu 3"),
                 ("input_event 2", "input_event 1"), ("field width", "field x"),
                 ("field window handle", "field window float"), ("window_event 1 event 1 0", "window_event 1 event 1 32"),
                 ("bytes samples 262144", "bytes samples 4294967295"), ("response 1 2 4", "response 1 2 999"),
                 ("1196773458", "18446744073709551616"), ("protocol guest", "protocol guest\0")]:
        invalid.write_bytes(schema.read_text().replace(a, b, 1).encode())
        t.run(tool, "generate", invalid, "--out", folder / "invalid", expect=1)
        assert not (folder / "invalid").exists()
    old_pkg = folder / "v1"
    t.run(tool, "generate", old, "--out", old_pkg)
    old_app = folder / "legacy.c"
    old_app.write_text('''#include "protocol.h"
#include <stdio.h>
int main(int argc,char **argv) {
    if(argc!=2) return 1;
    APProfile p=ap_guest_profile();
    APMeta m={0};
    ap_guest_msg_window_event value={ap_handle(2,3),11,-71,901,2160,1080};
    uint32_t n=0;
    uint8_t bytes[128];
    if(ap_guest_encode_window_event(&p,&m,&value,NULL,0,bytes,sizeof bytes,&n)) return 2;
    FILE *f=fopen(argv[1],"wb");
    if(!f) return 3;
    size_t used=fwrite(bytes,1,n,f);
    return fclose(f)!=0 || used!=n;
}
''')
    binary = folder / "old"
    t.run(*t.cc, "-I", old_pkg, old_app, lib, "-o", binary)
    frame = folder / "old.apr"
    t.run(binary, frame)
    info = json.loads(t.run(tool, "inspect", schema, frame))
    assert info["bytes"] == 88 and info["fields"]["x"] == -71 and info["fields"]["time_ns"] is None
    frame.write_bytes(frame.read_bytes()[:-1])
    t.run(tool, "inspect", schema, frame, expect=1)
    return dict(previous_version=1, incompatible_changes=4, invalid_schemas=10)


def relay(t, examples, package, lib, backend, folder, tool, schema):
    paths = {}
    inc = t.sdk / "include" if t.sdk else NATIVE
    paths["cpp"] = folder / "cpp"
    t.run(os.environ.get("CXX", "clang++"), "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror",
          "-I", package, "-I", inc, examples / "relay.cpp", lib, "-o", paths["cpp"])
    if shutil.which("rustc"):
        crate = folder / "libap_guest.rlib"
        paths["rust"] = folder / "rust"
        t.run("rustc", "--edition=2021", "-D", "warnings", "-O", "--crate-type", "rlib",
              "--crate-name", "ap_guest", "-L", "native=" + str(lib.parent),
              package / "protocol.rs", "-o", crate)
        t.run("rustc", "--edition=2021", "-D", "warnings", "-O", "--extern", "ap_guest=" + str(crate),
              examples / "relay.rs", "-o", paths["rust"])
    if shutil.which("swiftc"):
        paths["swift"] = folder / "swift"
        t.run("swiftc", "-O", "-warnings-as-errors", "-I", package, "-I", inc, "-module-cache-path",
              t.out / "tmp/swift", package / "Protocol.swift", examples / "relay.swift", lib, "-o", paths["swift"])
    if t.compiler:
        shutil.copyfile(package / "protocol.aeth", folder / "protocol.aeth")
        shutil.copyfile(examples / "relay.aeth", folder / "relay.aeth")
        paths["aether"] = t.build(folder / "relay.aeth", backend, "relay", obj=False)
    paths["c"] = folder / "c-relay"
    t.run(*t.cc, "-I", package, examples / "relay.c", lib, "-o", paths["c"])
    seed = folder / "seed.apr"
    t.run(paths["c"], seed)
    frame = seed
    names = ["c-seed"]
    for i, (name, binary) in enumerate([("seed", None), *paths.items()]):
        if binary:
            previous, frame = frame, folder / (name + ".apr")
            t.run(binary, previous, frame)
            names.append(name)
        expected = struct.pack("<4sIIHBBIIQQQIIQQIHBxI4x8B", b"APR1", 96, 1196773458, 3, 4, 1, 10, 32, 16,
                               0x1122334455667788, 0, 0, 0, (9 << 32) | 7, (1 << 32) + i, 48000, 2, 1, 2,
                               0, 127, 128, 255, 19, 0, 74, 204)
        assert frame.read_bytes() == expected, f"{name} emitted noncanonical bytes"
    info = json.loads(t.run(tool, "inspect", schema, frame))
    assert info["fields"]["time_ns"] == (1 << 32) + len(paths) and info["tail_bytes"] == 8
    return dict(chain=names, omitted=sorted({"rust", "swift", "aether"} - paths.keys()),
                bytes=96, sha256=digest(frame))


def main():
    t = Check(options(__doc__).parse_args())
    examples = t.sdk / "examples/protocol" if t.sdk else EXAMPLES / "protocol"
    schema = examples / "guest.ap"
    report, hashes = {}, {}
    for backend in t.backends:
        folder = t.out / backend
        folder.mkdir()
        if t.sdk:
            tool = t.sdk / "bin/aether-protocol"
            lib, io = (t.sdk / "lib" / ("libaether_protocol" + s + ".a") for s in ("", "_io"))
        else:
            tool = t.build(ROOT / "tools/protocol/main.aeth", backend, "aether-protocol", obj=False)
            lib, io = (folder / name for name in ("libaether_protocol.a", "libaether_protocol_io.a"))
            obj = t.library("protocol", "sys_protocol", backend)
            t.run("ar", "rcs", lib, obj)
            t.run(*t.cc, "-c", NATIVE / "protocol_io.c", "-o", folder / "io.o")
            t.run("ar", "rcs", io, folder / "io.o")
        assert "APR1" in t.run(tool, "--version")
        assert json.loads(t.run(tool, "check", schema))["messages"] == 10
        package = folder / "generated guest"
        t.run(tool, "generate", schema, "--out", package)
        current = {p.name: digest(p) for p in package.iterdir()}
        assert set(current) == {"schema.ap", "PROTOCOL.md", "layout.json", "protocol.ir.json",
                                "protocol.h", "protocol.hpp", "protocol.rs", "module.modulemap",
                                "Cargo.toml", "Protocol.swift", "protocol.aeth"}
        assert not hashes or hashes == current
        hashes = current
        checks = check_schema(t, tool, schema, package, lib, folder)
        binary = folder / "protocol-test"
        t.run(*t.cc, "-I", package, TESTS / "protocol.c", io, lib, "-o", binary)
        native = json.loads(t.run(binary, timeout=20))
        assert native["message_roundtrips"] == 28 and native["frames"] == 20000
        chain = relay(t, examples, package, lib, backend, folder, tool, schema)
        report[backend] = dict(schema=checks, runtime=native, relay=chain)
    if not t.sdk:
        assert report["c"]["relay"] == report["llvm"]["relay"]
    (t.out / "files.json").write_text(json.dumps(hashes, sort_keys=True, indent=2) + "\n")
    t.save("protocol", report)


if __name__ == "__main__":
    main()
