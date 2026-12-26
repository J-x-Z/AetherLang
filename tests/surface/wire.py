"""Match the independent LE vectors, APR1 and compact native codecs."""
import json
from pathlib import Path
import shutil
import struct
import sys

from wire_vectors import write, cases
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "systems"))
from support import Check, options, ROOT, NATIVE

TESTS = Path(__file__).resolve().parent


def main():
    parser = options(__doc__)
    parser.add_argument("--peer", type=Path, help="independently produced *.apr and *.bin pairs")
    args = parser.parse_args()
    t = Check(args)
    examples = (t.sdk / "examples" if t.sdk else ROOT / "examples/surface")
    includes = [t.sdk / "include"] if t.sdk else [NATIVE, ROOT / "runtime/surface"]
    inc = [item for p in includes for item in ("-I", p)]
    vectors = t.out / "vectors"
    write(vectors)
    peer = []
    if args.peer:
        for frame in sorted(args.peer.glob("*.apr")):
            data = frame.read_bytes()
            raw = frame.with_suffix(".bin").read_bytes()
            assert data[56:] == raw
            name = f"peer{len(peer)}"
            (vectors / f"valid-{name}.bin").write_bytes(raw)
            (vectors / f"{name}.apr").write_bytes(data)
            peer.append(frame.name)
        assert peer
    inputs = sorted(vectors.glob("*.bin"))
    frames = sorted(vectors.glob("*.apr"))
    good, bad = cases()
    report = {}
    for backend in t.backends:
        folder = t.out / backend
        folder.mkdir()
        if t.sdk:
            tool = t.sdk / "bin/aether-protocol"
            lib = t.sdk / "lib/libaether_protocol.a"
        else:
            tool = t.build(ROOT/"tools/protocol/main.aeth", backend, "protocol", obj=False)
            lib = folder/"libaether_protocol.a"
            t.run("ar", "rcs", lib, t.library("protocol", "sys_protocol", backend))
        compact = t.library("commit", "sys_surface_wire", backend)
        pkg = folder / "generated"
        t.run(tool, "generate", examples / "commit.ap", "--out", pkg)
        layout = json.loads((pkg / "layout.json").read_text())
        commit = layout["messages"][0]
        assert layout["header_bytes"] == 56 and commit["fixed_bytes"] == 72
        assert [f["offset"] for f in commit["fields"]] == [0,8,16,24,*range(32,72,4)]
        for frame in frames:
            info = json.loads(t.run(tool, "inspect", examples / "commit.ap", frame))
            assert info["bytes"] == frame.stat().st_size
            assert info["fields"]["damage_count"] * 16 == info["tail_bytes"]
            raw = frame.read_bytes()
            assert info["sequence"] == struct.unpack_from("<Q", raw, 40)[0]
            assert (info["fields"]["session"], info["fields"]["serial"]) == struct.unpack_from("<QQ",raw,56)
        languages = []
        for name, cc in [("c", t.cc), ("cpp", ["clang++", "-Wall", "-Wextra", "-Werror",
                                                "-std=c++17", "-O2", "-x", "c++"])]:
            binary = folder/name
            t.run(*cc, *inc, "-I", pkg, TESTS/"wire.c", "-x", "none", compact, lib, "-o", binary)
            t.run(binary, *inputs)
            languages.append(name)
        if not t.sdk:
            shutil.copy(examples/"commit.aeth", pkg)
            binary = t.build(pkg/"commit.aeth", backend, "commit-client", obj=False)
            t.run(binary, *frames)
            languages.append("aether")
        if shutil.which("rustc"):
            rust = ["rustc", "--edition=2021", "-O", "-D", "warnings", "-L", lib.parent]
            crate = folder / "libap_surface.rlib"
            t.run(*rust, "--crate-name", "ap_surface", "--crate-type", "rlib",
                  pkg/"protocol.rs", "-o", crate)
            t.run(*rust, "--extern", f"ap_surface={crate}", examples/"commit.rs", "-o", folder/"rs")
            t.run(folder/"rs", *frames)
            languages.append("rust")
        if shutil.which("swiftc"):
            t.run("swiftc", "-O", "-parse-as-library", *inc, "-I", pkg, pkg/"Protocol.swift",
                  examples/"commit.swift", lib, "-o", folder/"swift")
            t.run(folder/"swift", *frames)
            languages.append("swift")
        report[backend] = dict(languages=languages, valid=len(good), invalid=len(bad), peer=peer,
                               rejected_prefixes=sum(p.stat().st_size for p in vectors.glob("valid-*.bin")))
    t.save("wire", report)


if __name__ == "__main__":
    main()
