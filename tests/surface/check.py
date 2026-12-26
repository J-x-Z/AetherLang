#!/usr/bin/env python3
"""Validate an independent Surface kit, with optional graphics and peer fixtures."""
import os
from pathlib import Path
import sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/"systems"))
from support import ROOT, options, sdk_session
sys.path.insert(0,str(ROOT/"scripts"))
from verify_surface import digest, verify_sdk


def main():
    p=options(__doc__)
    p.add_argument("--sha256")
    p.add_argument("--graphics-sdk",type=Path)
    p.add_argument("--hardware",choices=["none","metal"],default="none")
    p.add_argument("--quick",action="store_true",help="shorten stress tests and omit the resolution matrix")
    p.add_argument("--peer",type=Path,help="optional independent SurfaceCommitV1 vector directory")
    p.add_argument("--xml-root",type=Path,help="optional independent Wayland extension directory")
    p.add_argument("--require-hosts",action="store_true",help="require Rust, Swift and CMake consumers")
    p.add_argument("--legacy-lib",type=Path,help="optional legacy ADL1 archive for bit comparison")
    p.add_argument("--codec-prefix",type=Path,help="native LZ4 and Zstd prefix when testing optional codecs")
    a=p.parse_args()
    if not __debug__ or os.name!="posix":
        p.error("run on a POSIX host without Python -O")
    metal=a.hardware=="metal"
    if metal and (sys.platform!="darwin" or not a.graphics_sdk):
        p.error("metal requires a macOS host and --graphics-sdk")
    compiler,graphics,work,sdk,report,run,save=sdk_session(p,a)
    codecs=["--codec-prefix",a.codec_prefix.resolve(strict=True)] if a.codec_prefix else []
    if not a.sdk:
        run("build",ROOT/"scripts/build_surface.py","--compiler",compiler,"--out",sdk,*codecs)
    meta=verify_sdk(sdk,a.sha256,native=True)
    if bool(meta["features"]["codecs"])!=bool(codecs):
        p.error("pass --codec-prefix exactly when both optional codecs have been enabled")
    report.update(sdk=digest(sdk/"sdk.json"),platform=[meta["system"],meta["arch"]],quick=a.quick)
    gfx=["--graphics-sdk",graphics] if graphics else []
    if graphics:
        sys.path.insert(0,str(HERE.parent/"graphics"))
        from sdk_manifest import verify_sdk as verify_graphics
        verify_graphics(graphics,a.hardware)
        report["graphics"]=digest(graphics/"sdk.json")
    hosts=["--require-hosts"] if a.require_hosts else []
    quick=["--quick"] if a.quick else []
    peer=["--peer",a.peer.resolve(strict=True)] if a.peer else []
    xml=["--xml-root",a.xml_root.resolve(strict=True)] if a.xml_root else []
    legacy=["--legacy-lib",a.legacy_lib.resolve(strict=True)] if a.legacy_lib else []
    delta=["--metal-sdk",graphics] if metal else []
    if codecs:
        delta.extend(["--codecs","both","--codec-lib",codecs[1]/"lib"])
    def test(name,*flags):
        suite=HERE.parent/"systems" if name=="abi_inventory" else HERE
        run(name,suite/(name+".py"),"--sdk",sdk,"--work-dir",work/name,*flags,
            timeout=1800 if name=="delta" else 480)
    test("abi_inventory",*gfx,*codecs)
    test("standalone","--compiler",compiler,*hosts,*codecs)
    test("wire",*peer)
    test("wayland",*hosts,*xml)
    test("wayland_io")
    test("words")
    test("routes")
    test("transport",*quick)
    test("surface",*quick)
    test("input",*quick)
    test("plan",*(gfx if metal else []))
    test("delta",*quick,*delta)
    test("delta_rows",*codecs,*legacy)
    if metal:
        test("delta_video",*gfx,*codecs)
    run("mcp",HERE.parent/"mcp_surface.py","--sdk",sdk,"--compiler",compiler,"--work-dir",work/"mcp")
    verify_sdk(sdk,report["sdk"],native=True)
    report["status"]="passed"
    save()
    print("Verified",work/"checks.json")


if __name__=="__main__":
    main()
