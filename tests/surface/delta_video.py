#!/usr/bin/env python3
"""Optional macOS VideoToolbox, ATransport and ag_present integration.

Build the standalone adapter only with
    cc -O2 -std=c11 -I runtime/surface -c runtime/surface/delta_video.c -o delta_video.o
    ar rcs libaether_delta_video.a delta_video.o
Link clients with -framework VideoToolbox -framework CoreMedia -framework
CoreVideo -framework CoreFoundation. The integration test additionally uses
the Graphics SDK's Metal adapter and the portable delta/transport libraries.
"""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import platform
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[2]
NATIVE = ROOT / "runtime/surface"


def run(*command):
    p = subprocess.run(list(map(str, command)), capture_output=True, text=True, timeout=120)
    if p.returncode:
        raise SystemExit(f"{Path(command[0]).name} returned {p.returncode}\n{p.stderr[-3000:]}")
    return p.stdout


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def describe(rows, report):
    assert len(rows) == report["render_verified"]
    assert sum(r["wire_bytes"] for r in rows) == report["wire_bytes"]
    assert sum(r["video"] for r in rows) == report["video"]
    assert report["peak_rss"] < 512*1024**2
    for r in rows:
        assert r["send_ns"] >= r["decode_ns"]
        assert r["total_ns"] == sum(r[k] for k in ("encode_ns", "send_ns", "ack_ns", "present_ns"))
        assert r["video"] or not r["rgb_sse"]
    samples = [r for r in rows if r["video"]] if report["video"] else rows
    pixels = len(samples)*report["width"]*report["height"]
    sse = sum(r["rgb_sse"] for r in samples)
    if report["video"]:
        assert report["lossless"] == 2 and report["alpha_fallback"] == 1 and report["lost"] == 1
        report["rgb_psnr_db"] = round(10*math.log10(255**2*3*pixels/sse), 3)
        assert report["rgb_psnr_db"] > 20
    else:
        report["hardware_encoder"] = report["hardware_decoder"] = None
        assert not sse
    report["measured_packets"] = len(samples)
    report["measured_wire_bytes"] = sum(r["wire_bytes"] for r in samples)
    for k in ("wire_bytes", "codec_copy_bytes", "render_copy_bytes", "encode_ns", "decode_ns",
              "send_ns", "ack_ns", "present_ns", "total_ns"):
        vals = sorted(r[k] for r in samples)
        report[k+"_distribution"] = {f"p{p}": vals[math.ceil(p*len(vals)/100)-1] for p in (50, 95, 99)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--compiler", type=Path)
    source.add_argument("--sdk", type=Path)
    parser.add_argument("--graphics-sdk", type=Path, required=True)
    parser.add_argument("--codec-prefix", type=Path, help="link an SDK built with LZ4 and Zstd")
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--frames", type=int, default=121)
    parser.add_argument("--backend", choices=("llvm", "c"), default="llvm")
    args = parser.parse_args()
    if platform.system() != "Darwin":
        parser.error("VideoToolbox and ag_present require macOS")
    if not 26 <= args.frames <= 600:
        parser.error("choose 26..600 frames")
    out = args.work_dir.resolve()
    out.mkdir(exist_ok=True, parents=True)
    if any(out.iterdir()):
        parser.error("use an empty --work-dir")
    gfx = args.graphics_sdk.resolve()
    inc = args.sdk.resolve() / "include" if args.sdk else NATIVE
    flags = ["-O2", "-Wall", "-Wextra", "-Werror", "-I", inc, "-I", out]
    libs = []
    if args.sdk:
        directory = args.sdk.resolve() / "lib"
        libs += [directory / f"libaether_{name}.a" for name in ("delta", "transport")]
    else:
        for name in ("gfx_delta", "sys_transport"):
            obj = out / (name+".o")
            run(args.compiler.resolve(), "build", ROOT / f"stdlib/{name}.aeth", "--sysroot", ROOT,
                "--backend", args.backend, "-O2", "--emit-obj", "-o", obj)
            libs.append(obj)
        for name in ("delta_codec", "transport"):
            obj = out / (name+".o")
            run("clang", "-std=c11", *flags, "-c", NATIVE / (name+".c"), "-o", obj)
            libs.append(obj)
    if args.sdk and (directory / "libaether_delta_video.a").is_file():
        adapter = directory / "libaether_delta_video.a"
        packaged = True
    else:
        adapter = out / "libaether_delta_video.a"
        packaged = False
        if args.sdk:
            shutil.copyfile(NATIVE / "adelta_video.h", out / "adelta_video.h")
        run("clang", "-std=c11", *flags, "-c", NATIVE / "delta_video.c", "-o", out / "video.o")
        run("ar", "rcs", adapter, out / "video.o")
    shader = gfx / "kernels/gfx_present.metal"
    frameworks = ("VideoToolbox", "CoreMedia", "CoreVideo", "CoreFoundation",
                  "Metal", "Foundation", "IOSurface")
    binary = out / "check-video"
    if args.codec_prefix:
        libs.extend(["-L",args.codec_prefix/"lib","-llz4","-lzstd"])
    run("clang", "-fobjc-arc", *flags, "-I", gfx / "include", Path(__file__).with_suffix(".m"),
        *libs, adapter, gfx / "lib/libaether_graphics.a",
        *(arg for f in frameworks for arg in ("-framework", f)), "-o", binary)
    report = {"abi": 1, "os": platform.mac_ver()[0], "arch": platform.machine(),
              "source": "sdk" if args.sdk else args.backend,
              "adapter": "sdk" if packaged else "source",
              "adapter_sha256": sha(adapter), "shader_sha256": sha(shader),
              "frames_per_run": args.frames, "fps_hint": 30, "bitrate_hint": 4000000,
              "codec": "lossy H.264 with opaque BGRA input, ADV1 and AVCC",
              "channel": "synchronous in-process ATR_STREAM callback, no network",
              "present": "mapped staging copy, offscreen Metal draw and wait; full readback compared outside timing",
              "method": "nearest rank over accepted video only or all ADL1 keys in the lossless run, including first frame",
              "timing": "encode + select/send including decode + ADL1 ACK + present. Excludes synthetic generation and verification",
              "copy_scope": "explicit pixel/slice copies plus staging; no VideoToolbox or driver internal metrics",
              "hardware": "VT session property, 1 yes, 0 no, 2 unknown; unavailable includes failure to confirm the requested mode",
              "runs": {}}
    for name, mode in (("hardware", 1), ("software", 2), ("lossless", 3)):
        csv_path = out / f"{name}.csv"
        result = json.loads(run(binary, shader, csv_path, mode, args.frames))
        if result["available"]:
            if mode != 3:
                assert result["hardware_encoder"] == result["hardware_decoder"] == int(mode == 1)
            with csv_path.open() as f:
                rows = [{k:int(v) for k, v in row.items()} for row in csv.DictReader(f)]
            describe(rows, result)
            result["csv_sha256"] = sha(csv_path)
        report["runs"][name] = result
    dest = out / "video.json"
    dest.write_text(json.dumps(report, indent=2, sort_keys=True)+"\n", encoding="utf-8")
    print(dest)


if __name__ == "__main__":
    main()
