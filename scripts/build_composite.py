#!/usr/bin/env python3
"""Build a relocatable native Composite CPU SDK for macOS or Linux."""
from copy import copy
import re
import shutil
import sys

from sdk_build import ArchiveBuild, ROOT, copy_tree, sdk_main
from verify_composite import HEADERS, SCRIPTS, VERIFIERS, verify_sdk

NATIVE = ROOT/"runtime/composite"

README = """# Aether Composite SDK

Run these commands from the SDK root on the build platform. Use Python 3 and
an installed LLVM 21, 22 or 23 toolchain with Clang and opt. Set
AETHER_LLVM_PREFIX to its installation root if needed. The CPU path uses
the included native Aether compiler and standard library. GPU tuning needs
a separate device kit selected with --bin-dir.

~~~sh
set -e
python3 -I -B verify.py --native
bin/aether-opt hardware-info --json
work=$(mktemp -d)
bin/aether-opt tune examples/composite/pixels.aeth --functions swizzle,blend \\
  --sizes 17,4097 --backends llvm,c,direct-llvm,isa --symbol demo \\
  --rounds 7 --warmup 2 --output "$work/model" --json > "$work/tuning.json"
extra=
if [ "$(uname -s)" = Linux ]; then extra=-ldl; fi
bin/aether-cc -std=c11 -O2 -I include -I "$work/model" examples/composite/client.c \\
  "$work/model/libdemo.a" lib/libaether_composite.a -lm $extra -o "$work/client"
"$work/client"
~~~

Add --sha256 with a separately trusted sdk.json digest to verify.py to check
the manifest identity. Use cmake/AetherComposite.cmake for the imported
targets AetherComposite::composite and AetherComposite::shared. Swift can
import CAetherComposite with the include directory on its module path.

## Guides

"""


def compile_runtime(b):
    # --emit-obj has no relocation-mode switch. Route only Aether object
    # builds through this private driver. ArchiveBuild handles C PIC.
    driver = b.tmp/"pic-cc"
    driver.write_text('#!/bin/sh\nexec "$AC_COMPILE_CC" -fPIC "$@"\n')
    driver.chmod(0o700)
    b.env["AC_COMPILE_CC"] = str(b.opts.cc)
    original = b.opts
    b.opts = copy(original)
    b.opts.cc = driver
    objects = [b.obj(ROOT/"stdlib"/(name+".aeth")) for name in ("comp_plan","comp_device","comp_bundle")]
    b.opts = original
    objects += [b.obj(NATIVE/"ac_host.c"), b.obj(ROOT/"runtime/compute/loader.c")]
    b.pack("composite", objects)
    if b.system == "Darwin":
        shared = "libaether_composite.dylib"
        flags = ["-dynamiclib", "-Wl,-install_name,@rpath/"+shared]
    else:
        shared = "libaether_composite.so"
        flags = ["-shared", "-Wl,-z,defs", "-Wl,-soname,"+shared, "-ldl"]
    b.run(*b.cc, *objects, *flags, "-lm", "-o", b.lib/shared)
    return shared


def compile_tools(b):
    dest = b.stage/"bin"
    dest.mkdir()
    generator = dest/"aether-codegen"
    b.run(*b.compiler, ROOT/"tools/composite/main.aeth", *b.common,
          "-I", ROOT/"tools/composite", "--cc", b.opts.cc, "-o", generator)
    version = b.run(generator, "--version")
    if version != "aether-codegen 1 (AC1)":
        raise ValueError("unexpected generator version: "+version)
    shutil.copyfile(b.opts.compiler, dest/"aethc-native")
    for name in SCRIPTS:
        shutil.copyfile(ROOT/"scripts"/name, dest/name)
    for path in dest.iterdir():
        path.chmod(0o755)
    tools = {name: "POSIX shell" for name in SCRIPTS}
    tools.update({"aethc-native": b.run(dest/"aethc-native", "--version"), "aether-codegen": version})
    b.env["AETHER_PYTHON"] = sys.executable
    tools["aether-opt"] = b.run(dest/"aether-opt", "--version")
    return tools


def install_sources(stage):
    def install(src, path):
        if src.is_symlink() or not src.is_file() or not src.stat().st_size:
            raise ValueError(f"missing, linked or empty SDK input: {src}")
        target = stage/path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target)

    for name in HEADERS:
        install(NATIVE/name, "include/"+name)
    install(NATIVE/"module.modulemap", "include/module.modulemap")
    install(NATIVE/"AetherComposite.cmake", "cmake/AetherComposite.cmake")
    for src in sorted((ROOT/"stdlib").rglob("*.aeth")):
        if not any(p.startswith(".") for p in src.relative_to(ROOT).parts):
            install(src, src.relative_to(ROOT))
    install(ROOT/"stdlib/native_cc.flags", "stdlib/native_cc.flags")
    for src in sorted((ROOT/"tools/composite").glob("ac_*.py")):
        install(src, src.relative_to(ROOT))
    for name in VERIFIERS:
        install(ROOT/"tools/verify"/name, "tools/verify/"+name)
    install(ROOT/"scripts/verify_composite.py", "verify.py")
    install(ROOT/"LICENSE", "LICENSE")
    copy_tree(ROOT/"examples/composite", stage/"examples/composite")
    guides = sorted((ROOT/"docs").glob("COMPOSITE*.md"))
    for src in guides:
        install(src, src.relative_to(ROOT))
    # Preserve repository references as plain text if the target (typically
    # a source regression test) is intentionally outside this SDK.
    def local_link(match):
        title, url = match.groups()
        if url.startswith(("#", "https://", "http://")):
            return match.group()
        url = url.replace("../runtime/composite/", "../include/")
        if (stage/"docs"/url.split("#", 1)[0]).is_file():
            return f"[{title}]({url})"
        return title
    for src in guides:
        dest = stage/"docs"/src.name
        dest.write_text(re.sub(r"\[([^\]\n]+)\]\(([^)\n]+)\)", local_link, dest.read_text()))
    links = "".join(f"- [{p.stem}](docs/{p.name})\n" for p in guides)
    (stage/"README.md").write_text(README+links)


def build(a, stage, tmp):
    b = ArchiveBuild(a, stage, tmp)
    if b.cross or b.system not in ("Darwin", "Linux"):
        raise ValueError("Composite SDK requires a native macOS or Linux build")
    b.env["CC"] = b.env["AETHER_IR_CC"] = str(a.cc)
    install_sources(stage)
    shared = compile_runtime(b)
    tools = compile_tools(b)
    result = b.manifest(tools, schema="aether.composite.sdk.v1", shared="lib/"+shared,
                        features={"cpu": True, "gpu": "external", "pic": True})
    verify_sdk(stage, native=True)
    return result


if __name__ == "__main__":
    sdk_main(__doc__, "composite", build)
