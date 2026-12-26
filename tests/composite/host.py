#!/usr/bin/env python3
"""Check the public C host ABI, optional translated x86 and cross objects."""
import argparse
import json
import os
from pathlib import Path
import platform
import subprocess

HERE = Path(__file__).resolve().parent
SRC = HERE.parents[1]/"runtime/composite"
NAMES = "asimd sse2 avx2 avx512f fma fp16 sve sve2 dotprod bf16 lse bmi bmi2 f16c avx sse4.1".split()
FLAGS = ["-std=c11", "-O2", "-UNDEBUG", "-Wall", "-Wextra", "-Werror", "-I", SRC]


def check(binary):
    raw = subprocess.check_output([binary], timeout=30).splitlines()
    info, sample = map(json.loads, raw)
    mask = info["feature_bits"]
    assert mask == sample["mask"] and len(raw[0]) == sample["bytes"]
    assert info["features"] == [name for i, name in enumerate(NAMES) if mask & (1 << i)]
    assert info["cpu_model"] and sample["ns"] > 0
    for key in ("simd_bits", "sve_bits", "logical_cpus", "physical_cpus", "cache_line_bytes",
                "l1i_bytes", "l1d_bytes", "l2_bytes", "l3_bytes"):
        assert info[key] == "unavailable" or info[key] > 0
    if info["architecture"] == "x86_64":
        assert mask & 2 and not mask & 1
    if platform.system() == "Darwin" and info["architecture"] == "arm64":
        def sysctl(key):
            return subprocess.check_output(["/usr/sbin/sysctl", "-n", key], text=True).strip()
        assert info["cpu_model"] == sysctl("machdep.cpu.brand_string")
        assert info["cache_line_bytes"] == int(sysctl("hw.cachelinesize"))
        assert bool(mask & 1) == bool(int(sysctl("hw.optional.neon")))
        assert not mask & 2
    return {"info": info, "timing": sample}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--cc", default=os.environ.get("CC", "cc"))
    parser.add_argument("--rosetta", action="store_true")
    parser.add_argument("--zig", help="also generate Linux and Windows objects")
    args = parser.parse_args()
    out = args.work_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if args.rosetta and (platform.system(), platform.machine()) != ("Darwin", "arm64"):
        parser.error("--rosetta requires macOS arm64 with Rosetta")
    report = {}
    for name in (["native", "rosetta"] if args.rosetta else ["native"]):
        env = os.environ.copy()
        cmd = [args.cc, *FLAGS]
        if name == "rosetta":
            cmd.extend(["-arch", "x86_64"])
            env.pop("AETHER_LLVM_CPU", None)
        binary = out/("host-"+name)
        subprocess.run([*cmd, SRC/"ac_host.c", HERE/"host.c", "-o", binary], env=env, check=True)
        result = report[name] = check(binary)
        arch = result["info"]["architecture"]
        expected = {"aarch64": "arm64", "amd64": "x86_64"}.get(platform.machine().lower(),
                                                               platform.machine().lower())
        assert arch == ("x86_64" if name == "rosetta" else expected)
        if arch == "x86_64":
            test = out/"host-x86-bits"
            subprocess.run([*cmd, HERE/"host_x86.c", "-o", test], env=env, check=True)
            subprocess.run([test], check=True, timeout=30)
            result["xcr0_masks"] = "pass"
    if args.zig:
        objects = report["objects"] = {}
        for arch, elf, coff in (("aarch64", 183, 0xaa64), ("x86_64", 62, 0x8664)):
            for suffix in ("linux-musl", "windows-gnu"):
                target = arch+"-"+suffix
                obj = out/(target+".o")
                subprocess.run([args.zig, "cc", "-target", target, *FLAGS, "-c",
                                SRC/"ac_host.c", "-o", obj], check=True)
                data = obj.read_bytes()
                if suffix == "linux-musl":
                    assert data[:6] == b"\x7fELF\x02\x01" and int.from_bytes(data[18:20], "little") == elf
                else:
                    assert int.from_bytes(data[:2], "little") == coff
                assert all(b"ac_host_"+s in data for s in (b"features", b"info", b"invoke", b"time"))
                objects[target] = len(data)
    (out/"host.json").write_text(json.dumps(report, indent=2)+"\n")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
