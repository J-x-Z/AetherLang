#!/usr/bin/env python3
"""Exercise a standalone host kit, optional real graphics devices and the four MCP queries."""
import argparse
import os
from pathlib import Path
import sys

from support import ROOT, TESTS, sdk_session
sys.path.insert(0, str(ROOT / "scripts"))
from verify_systems import sha, verify_sdk


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler", default=os.environ.get("AETHC", "aethc-native"))
    p.add_argument("--sdk", type=Path, help="existing host Systems SDK, otherwise build one")
    p.add_argument("--sha256", help="expected Systems sdk.json digest")
    p.add_argument("--graphics-sdk", type=Path)
    p.add_argument("--hardware", choices=("none", "metal", "vulkan", "both"), default="none")
    p.add_argument("--vulkan-include", type=Path)
    p.add_argument("--work-dir", type=Path, required=True)
    a = p.parse_args()
    if not __debug__:
        p.error("run tests without -O")
    if a.hardware != "none" and not a.graphics_sdk:
        p.error("hardware checks require --graphics-sdk")
    compiler, graphics, work, sdk, report, run, save = sdk_session(p,a)
    if not a.sdk:
        run("build", ROOT/"scripts/build_systems.py", "--compiler", compiler, "--out", sdk)
    meta = verify_sdk(sdk, a.sha256, native=True)
    report.update(sdk=sha(sdk/"sdk.json"), platform=[meta["system"],meta["arch"]])
    gfx = ["--graphics-sdk",graphics] if graphics else []
    if graphics:
        sys.path.insert(0,str(TESTS.parent/"graphics"))
        from sdk_manifest import verify_sdk as verify_graphics
        verify_graphics(graphics, a.hardware)
        report["graphics"] = sha(graphics/"sdk.json")
    include = a.vulkan_include
    if not include and sys.platform == "darwin" and Path("/opt/homebrew/include/vulkan/vulkan.h").is_file():
        include = Path("/opt/homebrew/include")
    devices = [*gfx, "--hardware",a.hardware]
    if include:
        devices.extend(["--vulkan-include", include.resolve(strict=True)])
    for name in ("abi_inventory", "standalone", "ir", "queue", "vector", "device", "protocol", "blocks", "profile", "endpoint", "hosts"):
        flags = ["--quick"] if name in ("queue","vector") else []
        if name == "standalone":
            flags = ["--compiler", compiler]
        elif name == "endpoint":
            flags = devices
        elif name == "hosts":
            flags = gfx
        run(name, TESTS/(name+".py"), "--sdk",sdk, "--work-dir",work/name, *flags)
    run("dx", TESTS/"dx.py", "--compiler",compiler, "--systems-sdk",sdk, "--work-dir",work/"dx",
        "--quick", *devices)
    run("mcp", TESTS.parent/"mcp_systems.py", "--compiler",compiler, "--sdk",sdk,
        "--work-dir", work/"mcp", "--server", ROOT/"tools/mcp/aether_mcp.py")
    run("results",TESTS/"results.py")
    verify_sdk(sdk, report["sdk"], native=True)
    report["status"] = "passed"
    save()
    print("Verified",work/"checks.json")


if __name__ == "__main__":
    main()
