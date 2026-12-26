#!/usr/bin/env python3
"""Resolve every public C function against native Systems or Surface archives."""
import json
import os
from pathlib import Path
import platform
import shutil
import sys

from support import Check, options

# Keep dependents before providers for single-pass Unix archive linkers.
LIBS = ("devices", "endpoint", "device", "region", "commands", "pool", "protocol_io",
        "protocol", "queue", "dx", "blocks", "profile", "vector", "ir")


def declarations(t, flags, header):
    # Parse each header as the main C translation unit. This also checks
    # standalone includes and avoids attributing libc or transitive prototypes
    # to the SDK. A typedef for a function pointer is never a FunctionDecl.
    output = t.run(*flags, "-x", "c", "-Wno-unused-function", "-fsyntax-only",
                   "-Xclang", "-ast-dump=json", header)
    ast = json.loads(output)
    t.logs[-1]["stdout"] = ""  # Preserve the public inventory, not the full system AST.
    public, local = {}, []
    for node in ast["inner"]:
        if node["kind"] != "FunctionDecl" or node.get("isImplicit"):
            continue
        loc = node.get("loc", {})
        loc = loc.get("expansionLoc", loc)
        if "includedFrom" in loc or "offset" not in loc:
            continue
        name = node["name"]
        if node.get("storageClass") == "static":
            local.append(name)
            continue
        public[name] = dict(line=loc.get("line"), type=node["type"]["qualType"])
    return dict(functions=public, excluded_static=sorted(local))


def symbols(t, nm, path, kinds):
    # POSIX nm -P prints "name kind ...". Object names and archive banners
    # are not symbols. Darwin prefixes external C symbols with one underscore.
    result = set()
    for row in t.run(nm, "-P", "-g", path).splitlines():
        parts = row.split()
        if len(parts) >= 2 and parts[1] in kinds:
            name = parts[0]
            if sys.platform == "darwin" and name.startswith("_"):
                name = name[1:]
            result.add(name)
    return result


def client(t, headers, names):
    # Volatile, correctly typed pointers force one relocation per declaration.
    # Reading the addresses requires no valid instances, threads, or devices.
    src = t.out / "public-api.c"
    with src.open("w") as f:
        for header in headers:
            f.write('#include "'+header.relative_to(t.sdk).as_posix()+'"\n')
        for i, name in enumerate(names):
            f.write(f"static __typeof__(&{name}) volatile fn_{i} = &{name};\n")
        f.write("int main(void) {\n")
        for i in range(len(names)):
            f.write(f"    if (!fn_{i}) return 1;\n")
        f.write("    return 0;\n}\n")
    return src


def main():
    p = options(__doc__)
    p.add_argument("--graphics-sdk", type=Path, help="include the optional Surface Metal bridge")
    p.add_argument("--codec-prefix", type=Path)
    p.add_argument("--clang", default=os.environ.get("CLANG", "clang"))
    p.add_argument("--nm", default=shutil.which("llvm-nm") or "nm")
    args = p.parse_args()
    if not args.sdk:
        p.error("supply the staged SDK with --sdk")
    t = Check(args)
    info = json.loads((t.sdk / "sdk.json").read_text())
    machine = platform.machine()
    host = {"arm64": "aarch64", "AMD64": "x86_64"}.get(machine, machine)
    if (info["system"], info["arch"]) != (platform.system(), host):
        p.error("this test builds and runs a native host client, select a matching SDK")
    surface = info.get("schema") == "aether.surface.sdk.v1"
    libs = LIBS
    if surface:
        libs = ("wayland_protocol","wayland","surface_plan","surface","transport","region","pool",
                "ir","transfer","protocol_io","protocol","commit","input","delta")
        if sys.platform == "darwin":
            libs = ("delta_video",*libs)
    if set(info["archives"]) != set(libs):
        p.error(f"expected all {len(libs)} SDK archives")
    if sys.platform == "darwin":
        t.env.setdefault("MACOSX_DEPLOYMENT_TARGET", info.get("deployment_target") or "12.0")

    flags = [args.clang, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", t.sdk / "include"]
    headers = sorted((t.sdk / "include").rglob("*.h"))
    expected = {name for name in info["files"] if name.startswith("include/") and name.endswith(".h")}
    if expected != {h.relative_to(t.sdk).as_posix() for h in headers}:
        p.error("installed C headers differ from the manifest")
    if surface:
        if args.graphics_sdk:
            flags.extend(["-I",args.graphics_sdk/"include"])
        else:
            headers.remove(t.sdk/"include/asurface_plan_graphics.h")
        headers.extend(t.sdk/name for name in ("protocols/commit/protocol.h","protocols/wayland/protocol.h",
                                               "protocols/routes/transport.h","protocols/input.generated.h"))
        flags.extend(["-Wno-pragma-once-outside-header"])
    else:
        headers.append(t.sdk / "examples/protocol/generated/protocol.h")
    inventory = {h.relative_to(t.sdk).as_posix(): declarations(t, flags, h) for h in headers}
    names = sorted({name for h in inventory.values() for name in h["functions"]})
    if not names:
        raise RuntimeError("Clang returned no public declarations")

    source = client(t, headers, names)
    obj = t.out / "public-api.o"
    t.run(*flags, "-I", t.sdk, "-O2", "-c", source, "-o", obj)
    unreferenced = sorted(set(names) - symbols(t, args.nm, obj, {"U"}))
    paths = {k: t.sdk / "lib" / f"libaether_{k}.a" for k in libs}
    providers = {k: sorted(set(names) & symbols(t, args.nm, path, {"T", "W"}))
                 for k, path in paths.items()}
    exported = {name for entries in providers.values() for name in entries}
    missing = sorted(set(names) - exported)
    unused = [k for k in libs if not providers[k]]
    details = dict(headers=inventory, providers=providers)
    (t.out / "public-api.json").write_text(json.dumps(details, indent=2) + "\n")

    exe = t.out / ("public-api.exe" if os.name == "nt" else "public-api")
    system_libs = [] if os.name == "nt" else ["-pthread", "-lm"]
    if surface and sys.platform == "darwin":
        for framework in ("IOSurface","CoreFoundation","VideoToolbox","CoreMedia","CoreVideo"):
            system_libs.extend(["-framework",framework])
    if surface and info["features"]["codecs"]:
        if args.codec_prefix:
            system_libs.extend(["-L",args.codec_prefix/"lib"])
        system_libs.extend(["-llz4","-lzstd"])
    failure = None
    try:
        t.run(args.clang, obj, *paths.values(), *system_libs, "-o", exe)
        t.run(exe)
    except RuntimeError as error:
        # Preserve both the symbol-level diagnosis and the real link failure.
        failure = error
    report = dict(headers=len(headers), declared=len(names),
                  excluded_static=sum(len(h["excluded_static"]) for h in inventory.values()),
                  archives={k: len(v) for k, v in providers.items()}, missing=missing,
                  unreferenced=unreferenced, unused_archives=unused, client_passed=failure is None)
    t.save("abi_inventory", report)
    if failure or missing or unreferenced or unused:
        raise SystemExit("SDK ABI inventory failed. See public-api.json and commands.json.\n"
                         + str(failure or report))


if __name__ == "__main__":
    main()
