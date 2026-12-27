"""Read the actual disk through LSP without editor notifications or clock sleeps.

Every scenario starts with a successful analysis of a single dirty overlay.
We compare replies with the previous compiler in the same per-case directory.
"""
import argparse
import json
import os
from pathlib import Path
import tempfile

from cpu import checksum
from editor import Server, pos

BASE = "pub struct Packet {size:i32,capacity:i32}\n"
NEXT = BASE.replace("capacity","strength")
TEXT = "use lib::Packet;\nfn read(p:&Packet)->i32{return p.size+1;}\nfn main()->i32{return 0;}\n"


def exercise(work, case, tools):
    work.mkdir()
    root = work / "main.aeth"
    lib = work / "lib.aeth"
    nested = work / "lib" / "mod.aeth"
    nested.parent.mkdir()
    dependency = lib
    text = TEXT
    if case == "transitive":
        lib.write_text("pub use child::Packet;\n")
        dependency = work / "child.aeth"
    if case == "shadow":
        dependency = nested
    if case == "symlink":
        a, b = work / "first.aeth", work / "second.aeth"
        a.write_text(BASE)
        b.write_text(NEXT)
    if case in ("at_limit","over_limit"):
        count = 128 if case == "at_limit" else 129
        for i in range(1, count):
            (work / f"data{i}.aeth").write_text(f"pub fn n{i}()->i32{{return {i};}}\n")
        text = "".join(f"use data{i};\n" for i in range(1,count)) + text
    # Analysis must keep the unsaved main buffer, even after disk changes.
    root.write_text("fn main(  /* incomplete disk copy */\n")
    replies = {}
    for name,tool in tools.items():
        if case == "symlink":
            lib.unlink(missing_ok=True)
            lib.symlink_to(a.name)
        else:
            dependency.write_text(BASE)
        before = dependency.stat()
        with Server(tool,work) as s:
            s.start(root,text)
            s.complete("before",root,text,"size")
            if case == "shadow":
                lib.write_text(NEXT)
            elif case == "removed":
                dependency.unlink()
            elif case == "symlink":
                lib.unlink()
                lib.symlink_to(b.name)
            else:
                dependency.write_text(NEXT)
                os.utime(dependency,ns=(before.st_atime_ns,before.st_mtime_ns))
                changed = dependency.stat()
                assert changed.st_size == before.st_size and changed.st_mtime_ns == before.st_mtime_ns
            if case == "removed":
                result = s.query("missing","completion",root,pos(text,"size+"))["result"]
                items = result.get("items") if isinstance(result,dict) else result
                assert all(v["label"]!="capacity" for v in items or [])
            else:
                s.complete("changed",root,text,"size","strength")
            if case == "shadow":
                lib.unlink()
            elif case == "symlink":
                lib.unlink()
                lib.symlink_to(a.name)
            else:
                dependency.write_text(BASE)
            s.complete("restored",root,text,"size")
        replies[name] = s.result()["response_sha256"]
    assert len(set(replies.values())) == 1, (case,replies)
    return replies


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler", type=Path, required=True)
    p.add_argument("--reference", type=Path)
    p.add_argument("--work-dir", type=Path, required=True)
    args = p.parse_args()
    if not __debug__:
        p.error("enable assertions")
    args.work_dir.mkdir(exist_ok=True, parents=True)
    out = Path(tempfile.mkdtemp(prefix="import-check-",dir=args.work_dir.resolve()))
    print(out, flush=True)
    tools = {"compiler":args.compiler.resolve(strict=True)}
    if args.reference:
        tools["reference"] = args.reference.resolve(strict=True)
    cases = ["same_timestamp","shadow","transitive","removed","at_limit","over_limit"]
    if os.name == "posix":
        cases.append("symlink")
    report = {"compilers":{k:checksum(v) for k,v in tools.items()},"cases":{}}
    for name in cases:
        report["cases"][name] = exercise(out/name,name,tools)
        print(name,"passed",flush=True)
    (out/"report.json").write_text(json.dumps(report, indent=2)+"\n")
