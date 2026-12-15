#!/usr/bin/env python3
"""Compile a checked Core workgroup with devicec. No driver or SDK probes."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
HEADER = struct.Struct("<8IQQ")
MAGIC = 0x314B4441  # ADK1
TARGETS = {"cpu": 1, "metal": 2, "vulkan": 3}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def tool(name):
    path = shutil.which(name)
    if not path:
        raise SystemExit(f"device build needs {name}")
    return str(Path(path).resolve())


def atomic(path, data):
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            f.write(data)
        tmp.replace(path)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--target", choices=TARGETS, required=True)
    parser.add_argument("-o", "--output", type=Path, required=True)
    parser.add_argument("--devicec", default=os.environ.get("AETHER_DEVICEC", "devicec"))
    parser.add_argument("--device-id", type=lambda n: int(n, 0), default=0)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--emit-source", type=Path)
    a = parser.parse_args()
    if not 0 <= a.device_id < 2**64:
        parser.error("invalid device ID")
    if a.target == "cpu" and a.device_id:
        parser.error("CPU reference does not bind a GPU ID")
    output = a.output.resolve()
    source = a.source.resolve()
    destinations = [source, output, output.with_suffix(output.suffix + ".json")]
    if a.emit_source:
        destinations.append(a.emit_source.resolve())
    if len(set(destinations)) != len(destinations):
        parser.error("source and output paths must differ")
    if source.stat().st_size > 1048576:
        parser.error("source exceeds 1 MiB")
    compiler = tool(a.devicec)
    output.parent.mkdir(parents=True, exist_ok=True)
    cache = (a.cache or output.parent / ".aether-device").resolve()
    cache.mkdir(parents=True, exist_ok=True)
    api = ROOT / "runtime/compute"
    if not (api / "device_cpu.h").exists():
        api = Path(__file__).resolve().parent
    flags = []
    linker = None
    if a.target == "vulkan":
        linker = tool(os.environ.get("GLSLC", "glslc"))
        flags = ["--target-env=vulkan1.0", "-O"]
    elif a.target == "cpu":
        linker = tool(os.environ.get("CC", "cc"))
        flags = ["-std=c11", "-O2", "-ffp-contract=off", "-fPIC", "-pthread",
                 "-dynamiclib" if sys.platform == "darwin" else "-shared"]
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        source_file = Path(tmp) / {"cpu": "kernel.c", "metal": "kernel.metal", "vulkan": "kernel.comp"}[a.target]
        source_hash = digest(source.read_bytes())
        result = subprocess.run([compiler, a.target, source, source_file], text=True, stdout=subprocess.PIPE)
        if result.returncode:
            print(result.stdout, file=sys.stderr, end="")
            return result.returncode
        if source_hash != digest(source.read_bytes()):
            parser.error("source changed while compiling")
        meta = json.loads(result.stdout)
        if meta["abi"] != 1 or meta["target"] != TARGETS[a.target] or meta["lanes"] != 64:
            parser.error("incompatible device compiler")
        emitted = source_file.read_bytes()
        extra = dict(source=source_hash, emitted=digest(emitted), compiler=digest(Path(compiler).read_bytes()),
                     driver=digest(Path(__file__).read_bytes()), device=a.device_id,
                     host=[platform.system(), platform.machine()], flags=flags, **meta)
        if linker:
            extra["tool"] = subprocess.check_output([linker, "--version"], text=True).strip()
        if a.target == "cpu":
            extra["cpu_header"] = digest((api / "device_cpu.h").read_bytes())
        key = digest(json.dumps(extra, sort_keys=True).encode())
        path = cache / (key + ".bin")
        stamp = cache / (key + ".sha256")
        hit = path.is_file() and stamp.is_file() and digest(path.read_bytes()) == stamp.read_text().strip()
        if not hit:
            payload = emitted
            binary = Path(tmp) / "kernel.bin"
            if linker:
                cmd = [linker, *flags, source_file, "-o", binary]
                if a.target == "cpu":
                    cmd.extend(["-I", api, "-lm"])
                subprocess.run(cmd, check=True)
                payload = binary.read_bytes()
            if a.target == "cpu":
                artifact = payload
            else:
                header = HEADER.pack(MAGIC, 1, meta["target"], 64, meta["buffers"], meta["layout"],
                                     len(payload), meta["shared"], a.device_id, 0)
                artifact = header + payload + hashlib.sha256(header + payload).digest()
            atomic(path, artifact)
            atomic(stamp, digest(artifact).encode())
        else:
            artifact = path.read_bytes()
        if a.emit_source:
            a.emit_source.parent.mkdir(parents=True, exist_ok=True)
            atomic(a.emit_source, emitted)
        atomic(output, artifact)
        info = dict(cache_key=key, cache_hit=hit, sha256=digest(artifact), **extra)
        atomic(destinations[2], (json.dumps(info, indent=2) + "\n").encode())
        print(json.dumps(info, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
