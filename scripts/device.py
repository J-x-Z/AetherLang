#!/usr/bin/env python3
"""Compatibility for old source scripts. Current SDKs call aether-device directly."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[1]
driver = shutil.which(os.environ.get("AETHER_DEVICE_BUILD", "aether-device"))
if driver:
    with open(driver, "rb") as file:
        native = file.read(2) != b"#!"
    if native:
        os.execv(driver, [driver, *sys.argv[1:]])

with tempfile.TemporaryDirectory(prefix="adk-") as tmp:
    pack = Path(tmp) / "aether-device"
    subprocess.run([os.environ.get("AETHC", "aethc"), "build", root/"tools/device/pack.aeth",
                    "--sysroot", root, "--backend", "llvm", "-O2", "-o", pack], check=True)
    shutil.copyfile(root/"runtime/compute/device_cpu.h", pack.parent/"device_cpu.h")
    shutil.copyfile(root/"runtime/compute/device_cuda.h", pack.parent/"device_cuda.h")
    sys.exit(subprocess.call([pack, *sys.argv[1:]]))
