#!/usr/bin/env python3
"""Run the macOS graphics SDK as a native client, with no source-tree imports."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fields(line):
    pairs = (item.split("=", 1) for item in line.split())
    return {key: int(value) if value.isdigit() else value for key, value in pairs}


def verify_swift(report):
    require(report["rejected"] == ["short shared buffer", "input and output alias"], "missing Swift guards")
    rows = report["runs"]
    variants = {(row["external"], row["fused"]) for row in rows}
    require(len(rows) == len(variants) == 4, "expected four resource/fusion combinations")
    checksum = 0
    for i in range(67*35):
        b, g, r, a = ((i*0x8cc3117f + 0xa120f043) & 0xffffffff).to_bytes(4, "little")
        color = bytes([(channel*a+127)//255 for channel in (r, g, b)] + [a])
        checksum = (checksum*31 + int.from_bytes(color, "little")) & 0xffffffffffffffff
    for row in rows:
        external, fused = row["external"], row["fused"]
        expected = dict(groups=1 if fused else 2, dispatches=1 if fused else 2,
                        scratch_bytes=0 if fused else 67*35*4, pixels=67*35, checksum=checksum,
                        imports=2 if external else 0, allocations=0 if external else 2,
                        submissions=1, completions=1, copy_bytes=0)
        require(all(row[k] == v for k, v in expected.items()), f"Swift output mismatch {row}")


def verify_vk(output):
    name, *lines = output.splitlines()
    rows = [fields(line) for line in lines]
    require(len(rows) == 4 and {(r["variant"], r["phase"]) for r in rows} ==
            {(v, p) for v in ("raw", "optimized") for p in ("first", "warm")}, "incomplete Vulkan output")
    for row in rows:
        require(row["completed"] == row["submissions"] == (3 if row["variant"] == "raw" else 1)
                and row["dispatches"] == row["descriptors"] == 3, f"Vulkan submission mismatch {row}")
    return {"device": name, "runs": rows}


def declarations(text):
    text = re.sub(r"/\*.*?\*/|//[^\n]*", "", text, flags=re.S)
    return set(re.findall(r"\b(ag_[A-Za-z0-9_]+|aether_map_v1)\s*\(", text))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--vulkan-include", type=Path, help="optional headers for the native Vulkan example")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("this host test needs macOS, Swift, Rust and Metal")
    sdk = args.sdk.resolve(strict=True)
    out = args.work_dir.resolve()
    if sdk == out or sdk in out.parents:
        parser.error("choose a work directory outside the SDK")
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        parser.error("use a new or empty work directory")
    inc, lib, samples, kernels = (sdk / d for d in ("include", "lib", "examples/graphics", "kernels"))
    archive = lib / "libaether_graphics.a"
    image = lib / "libaether_graphics.dylib"
    molten = lib / "libMoltenVK.dylib"
    metadata = sdk / "sdk.json"
    manifest = json.loads(metadata.read_text(encoding="utf-8"))
    require(manifest["abi"] == 1 and "metal" in manifest["devices"], "expected a Metal SDK with ABI 1")
    vk = "vulkan" in manifest["devices"]
    for name, expected in manifest["files"].items():
        path = (sdk / name).resolve(strict=True)
        require(sdk in path.parents and digest(path) == expected, f"SDK manifest mismatch {name}")
    report = {"sdk_sha256": digest(metadata), "verified_files": len(manifest["files"]),
              "backend": manifest["backend"], "devices": manifest["devices"], "arch": platform.machine(),
              "samples": {}, "loaded": {}}

    # Isolate all clients from the Aether installation, repo-local header paths,
    # compiler caches, and any inherited DYLD_* fallback or injection settings.
    tmp = out / "tmp"
    tmp.mkdir()
    rust = shutil.which("rustc")
    require(rust, "rustc is required for the SDK example")
    env = {key: os.environ[key] for key in ("HOME", "USER", "LOGNAME", "LANG", "DEVELOPER_DIR",
           "CARGO_HOME", "RUSTUP_HOME", "RUSTUP_TOOLCHAIN") if key in os.environ}
    env.update(PATH="/usr/bin:/bin:/usr/sbin:/sbin", TMPDIR=str(tmp), MVK_CONFIG_LOG_LEVEL="1",
               CLANG_MODULE_CACHE_PATH=str(tmp / "clang"), SWIFT_MODULE_CACHE_PATH=str(tmp / "swift"))

    def run(*command, dynamic=False):
        argv = list(map(str, command))
        child = env.copy()
        # Some Swift drivers abort on non-ASCII characters in TMPDIR. The
        # working directory is fixed, so the relative path stays local.
        if argv[0] == "swiftc":
            child["TMPDIR"] = "./tmp"
        if dynamic:
            child["DYLD_PRINT_LIBRARIES"] = "1"
        result = subprocess.run(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=180, env=child, cwd=out)
        with (out / "commands.jsonl").open("a", encoding="utf-8") as log:
            normalized = [s.replace(str(sdk), "$SDK").replace(str(out), "$OUT") for s in argv]
            if normalized[0] == rust:
                normalized[0] = "rustc"
            print(json.dumps({"argv": normalized, "exit": result.returncode}), file=log)
        if result.returncode:
            raise RuntimeError(f"{argv[0]} returned {result.returncode}\n{result.stderr[-2500:]}\n"
                               f"{result.stdout[-1000:]}")
        if dynamic:
            verified = []
            for library in ([image, molten] if vk else [image]):
                matches = [line for line in result.stderr.splitlines() if line.endswith("/" + library.name)]
                require(len(matches) == 1 and matches[0].endswith(" " + str(library)),
                        f"wrong runtime path for {library.name}: {matches}")
                verified.append(str(library.relative_to(sdk)))
            report["loaded"][Path(argv[0]).name] = verified
        return result.stdout.strip()

    report["tools"] = {name: run(tool, "--version").splitlines()[0]
                       for name, tool in (("clang", "clang"), ("swift", "swiftc"), ("rust", rust))}
    if vk:
        deps = run("otool", "-L", image)
        require([line.split(" (compatibility")[0].strip() for line in deps.splitlines()
                 if "libMoltenVK.dylib" in line] == ["@loader_path/libMoltenVK.dylib"],
                "dynamic runtime must locate its bundled MoltenVK next to itself")
    cc = ["clang", "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2", "-I", inc]
    cpp = ["clang++", "-std=c++17", *cc[2:]]
    link = [image, "-Xlinker", "-rpath", "-Xlinker", lib]
    swift = ["swiftc", "-warnings-as-errors", "-module-cache-path", tmp / "swift", "-I", inc]
    # Check all exported function names, including the Swift import surface.
    umbrella = run(*cc, "-E", "-P", "-x", "c", "-include", "aether_graphics.h", "/dev/null")
    public = declarations(umbrella)
    inline = set(re.findall(r"static\s+inline\s+[^();]*?\b(ag_\w+)\s*\(", umbrella))
    require({"ag_graphics_abi", "ag_graph_compile", "ag_metal_open", "ag_renderer_encode",
             "ag_pace_new", "ag_cmd_replay", "ag_image_cpu"} <= public, "incomplete C umbrella header")
    headers = {p.name: declarations(p.read_text(encoding="utf-8")) for p in inc.glob("gfx_*.h")}
    expected = public | (headers["gfx_vulkan.h"] | headers["gfx_replay.h"] if vk else set())
    expected -= inline
    coverage = {"module_functions": len(public), "header_only": sorted(inline), "libraries": {},
                "outside_module": sorted(name for name, names in headers.items() if names-public)}
    for library in (archive, image):
        symbols = set(re.findall(r"^_(ag_[A-Za-z0-9_]+|aether_map_v1)$",
                                 run("nm", "-gUj", library), re.M))
        require(expected <= symbols, f"{library.name} missing {sorted(expected-symbols)}")
        coverage["libraries"][library.name] = {"checked": len(expected),
            "other_declarations_without_symbols": sorted(set().union(*headers.values())-symbols-inline)}
    report["coverage"] = coverage
    probe = out / "module.swift"
    probe.write_text("import AetherGraphics\nfunc checkImports() {\n" +
                     "".join(f"    _ = {name}\n" for name in sorted(public)) + "}\n", encoding="utf-8")
    run(*swift, "-typecheck", probe)

    run(*cc, samples / "pool_pacing.c", archive, "-o", out / "pace")
    pace = json.loads(run(out / "pace"))
    require(2 == len(pace["submissions"]) and min(pace["submissions"]) > 0 and pace["stats"][0] == 0
            and sum(pace["submissions"]) == pace["stats"][2] == pace["stats"][3], "C pacing mismatch")
    report["samples"]["c_static"] = pace

    run(*cpp, samples / "host.cpp", *link, "-o", out / "damage")
    damage = json.loads(run(out / "damage", dynamic=True))
    require(damage == dict(scale=2, damage_pixels=21, unchanged_words=59, idle_unchanged=True),
            "unexpected clip or padding change")
    report["samples"]["cpp_dynamic"] = damage
    report["cpp_in_manifest"] = "examples/graphics/host.cpp" in manifest["files"]
    require(report["cpp_in_manifest"] and "examples/graphics/adaptive.cpp" in manifest["files"],
            "C++ samples are missing from the SDK receipt")
    if vk:
        for name, entry in coverage["libraries"].items():
            require(not entry["other_declarations_without_symbols"], "undelivered exports in " + name)

    run(*cpp, "-DAG_WITH_METAL", samples/"adaptive.cpp", *link, "-o", out/"adaptive")
    cache = out/"profiles"
    cache.mkdir()
    calibrated = {}
    for scene in ("full", "damage"):
        def launch():
            return json.loads(run(out/"adaptive", sdk, cache, scene, dynamic=True))
        cold = launch()
        require(not cold["restored"] and cold["verified"] == 1920*1080 and cold["eligible"] == 8,
                "expected eight verified CPU and Metal configurations")
        require(launch() == dict(cold,restored=True), "a second process did not reuse the same recipe")
        calibrated[scene] = cold
        if scene == "full":
            profile, = cache.glob("*.agt")
            profile.write_bytes(profile.read_bytes()[:-1])
            require(not launch()["restored"] and launch()["restored"], "stale profile was not replaced")
    require(len(list(cache.glob("*.agt"))) == 2, "full and damage keys collided")
    report["samples"]["adaptive"] = calibrated
    report["cpp_sha256"] = digest(samples / "host.cpp")

    run(rust, "--edition=2021", "-D", "warnings", samples / "metal.rs", "-o", out / "rust-host",
        "-C", f"link-arg={archive}", "-l", "framework=Metal",
        "-l", "framework=Foundation", "-l", "framework=IOSurface", "-l", "objc")
    for static in ("rust-host", "pace"):
        deps = run("otool", "-L", out / static)
        require(image.name not in deps and molten.name not in deps, f"{static} resolved a dynamic SDK library")
    direct = fields(run(out / "rust-host", kernels / "example.metal"))
    require(direct["checked"] == 73 and direct["dispatches"] == 1 and direct["payload_copy_bytes"] == 0,
            "Rust Metal verification failed")
    report["samples"]["rust_static"] = direct

    run(*swift, "-O", samples / "host.swift", *link, "-framework", "Metal", "-framework", "Foundation",
        "-o", out / "swift-host")
    data = json.loads(run(out / "swift-host", kernels / "gfx_image.metal", dynamic=True))
    verify_swift(data)
    report["samples"]["swift_dynamic"] = data

    if vk:
        prefix = Path(os.environ.get("HOMEBREW_PREFIX", "/opt/homebrew" if platform.machine() == "arm64"
                                     else "/usr/local"))
        headers = args.vulkan_include.resolve() if args.vulkan_include else prefix / "include"
        if (headers / "vulkan/vulkan.h").is_file():
            run(*cc, "-I", headers, samples / "vulkan_replay.c", *link, "-o", out / "vk-host")
            output = run(out / "vk-host", kernels / "gfx_image.spv", dynamic=True)
            report["samples"]["vulkan_dynamic"] = verify_vk(output)
        elif args.vulkan_include:
            raise ValueError("specified include path lacks vulkan/vulkan.h")
        else:
            report["samples"]["vulkan_dynamic"] = {"skipped": "Vulkan development headers not found"}

    report["status"] = "passed"
    (out / "hosts.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
