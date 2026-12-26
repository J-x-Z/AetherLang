"""Assemble both AVD1 arm64 targets and run side effects and failure prefixes natively."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"systems"))
from support import Check, EXAMPLES, ROOT, TESTS

TARGETS = {"darwin": ("arm64-apple-darwin", "__TEXT,__text", "ARM64_RELOC_BRANCH26", "_"),
           "linux": ("aarch64-unknown-linux-gnu", ".text", "R_AARCH64_JUMP26", "")}


def schema(template, base, wire):
    regs = [dict(name=f"r{i}", offset=4*i, width=4, access="rw", role="storage",
                 reset=0x12345678 ^ (i*7919)) for i in range(64)]
    return dict(template, name="bank", span=256, base=base, features=0, required=0,
                endian=wire, registers=regs)


def reject(t, tool, model, work):
    rejected = []
    path, output = work/"reject.json", work/"reject"
    for label, patch in (("partial", {"mask": 255}), ("read_clear", {"access": "rc"}),
                         ("read_only", {"access": "ro"}), ("short", {}), ("width", {}),
                         ("gap", {}), ("fifo", {"role": "tx", "access": "wo", "reset": 0})):
        regs = [dict(r) for r in model["registers"]]
        regs[-1].update(patch)
        if label=="short":
            regs.pop()
        if label=="width":
            for i, reg in enumerate(regs):
                reg.update(width=8, offset=8*i)
        if label=="gap":
            regs[-1]["offset"] += 4
        path.write_text(json.dumps(dict(model, registers=regs, span=512)))
        t.run(tool, "check", path)
        text = t.run(tool, "generate", path, "--out", output, "--direct-arm64", "linux", expect=1)
        assert "64 contiguous" in text and not output.exists()
        rejected.append(label)
    path.write_text(json.dumps(model))
    for extra in ([], ["windows"], ["linux","--direct-arm64","linux"], ["darwin","--unknown"]):
        t.run(tool, "generate", path, "--out", output, "--direct-arm64", *extra, expect=2)
        assert not output.exists()
    for opt, n in (([],5), (["--direct-ir"],6)):
        dest = work/f"original-{n}"
        t.run(tool, "generate", path, "--out", dest, *opt)
        assert len(list(dest.iterdir()))==n and "arm64" not in (dest/"device.h").read_text()
    return rejected


def assemble(t, tools, path, target, model, token):
    triple, text_section, branch, prefix = TARGETS[target]
    manifest = json.loads((path/"device.arm64.json").read_bytes())
    symbol = "avd_bank_mmio_arm64"
    assert manifest["abi"]==1 and manifest["target"]==triple and manifest["symbol"]==symbol
    assert manifest["wire"]==model["endian"] and manifest["layout"]==token
    assert manifest["base"]==f'{model["base"]:016x}' and manifest["signature"]=="AVDispatch"
    assert manifest["tag"]==(0x4054 if model["endian"]=="be" else 0x4044)
    for file in ("device.h", "device.rs"):
        assert symbol in (path/file).read_text()
    obj, raw = path/"arm64.o", path/"arm64.bin"
    t.run(tools/"llvm-mc", "-triple="+triple, "-filetype=obj", path/"device.s", "-o", obj)
    t.run(tools/"llvm-objcopy", "--dump-section="+text_section+"="+str(raw), obj)
    dis = t.run(tools/"llvm-objdump", "-dr", obj)
    (path/"arm64.dis").write_text(dis)
    assert dis.count(branch)==1 and prefix+"asdev_selected" in dis
    assert not re.search(r"\b(?:bl|blr|sp|[xw](?:1[5-9]|2[0-9]|30))\b", dis)
    assert len(re.findall(r"\brev\b", dis))==2*int(model["endian"]=="be")
    symbols = t.run(tools/"llvm-nm", "-g", obj)
    assert " T "+prefix+symbol in symbols and " U "+prefix+"asdev_selected" in symbols
    assert raw.stat().st_size==4*manifest["instructions"]
    return hashlib.sha256(raw.read_bytes()).hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler", default=os.environ.get("AETHC", "aethc-native"))
    p.add_argument("--work-dir", required=True, type=Path)
    p.add_argument("--sdk", type=Path, help="use SDK generator and library, compile generated models with --compiler")
    p.add_argument("--llvm-bin", required=True, type=Path)
    a = p.parse_args()
    if sys.platform not in TARGETS or platform.machine().lower() not in ("aarch64","arm64") or sys.byteorder!="little":
        p.error("native testing requires a little-endian arm64 Darwin or Linux host")
    t = Check(a)
    tools = a.llvm_bin.resolve(strict=True)
    # The optional SDK supplies the generator and runtime. A matching compiler
    # is still required to build each newly generated model.
    compiler = Path(shutil.which(a.compiler) or a.compiler).resolve(strict=True)
    schema_dir = (t.sdk/"examples" if t.sdk else EXAMPLES)/"devices"
    template = json.loads((schema_dir/"console.json").read_bytes())
    cc = [tools/"clang", "--no-default-config", *t.cc[1:]]
    if sys.platform=="darwin":
        cc += ["-isysroot", t.run("xcrun", "--sdk", "macosx", "--show-sdk-path").strip()]
    report = dict(native=sys.platform, compiler=t.run(compiler,"--version").strip(),
                  mc=t.run(tools/"llvm-mc","--version").splitlines()[0],
                  objects={}, rejected={}, executions=[])
    matched = {}
    for backend in t.backends:
        work = t.out/backend
        work.mkdir()
        tool = t.sdk/"bin/aether-vdevice" if t.sdk else t.build(ROOT/"tools/systems/main.aeth", backend, "generator", False)
        lib = t.library("device", "sys_device", backend)
        report["rejected"][backend] = reject(t, tool, schema(template, 0, "le"), work)
        for label, base, wire in (("zero",0,"le"), ("wide",0x123456789abcde00,"le"),
                                  ("top",(1<<64)-256,"be")):
            model = schema(template, base, wire)
            path = work/(label+".json")
            path.write_text(json.dumps(model))
            for target in TARGETS:
                dest = work/(label+"-"+target)
                opts = ["--direct-arm64", target]
                if label=="wide":
                    opts.append("--direct-ir")
                text = t.run(tool, "generate", path, "--out", dest, *opts)
                assert len(list(dest.iterdir()))==7+int(label=="wide")
                for file in ("device.s", "device.arm64.json"):
                    contents = (dest/file).read_bytes()
                    assert matched.setdefault((label,target,file),contents)==contents
                digest = assemble(t, tools, dest, target, model, json.loads(text)["layout"])
                assert report["objects"].setdefault(label,digest)==digest
            dest = work/(label+"-"+sys.platform)
            obj = dest/"model.o"
            t.run(compiler, "build", dest/"device.aeth", "--sysroot", t.sdk or ROOT, "--backend",
                  "llvm" if t.sdk else backend, "-O2", "--emit-obj", "-o", obj)
            for case in (TESTS/"mmio_cases.c", Path(__file__).resolve().with_suffix(".c")):
                binary = dest/case.stem
                t.run(*cc, "-DAETHER_DIRECT_ARM64", "-I", dest, case, obj, dest/"arm64.o", lib, "-o", binary)
                t.run(binary)
                report["executions"].append(str(binary.relative_to(t.out)))
    t.save("mmio_arm64", report)


if __name__=="__main__":
    main()
