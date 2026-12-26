#!/usr/bin/env python3
"""Private rustc linker driver. Translate LLVM plugin options to Mach-O LLD."""
import os
import re
import sys


def main():
    cc = os.environ["AETHER_LTO_CC"]
    linker = os.environ["AETHER_LTO_LINKER"]
    args = [cc, "-fuse-ld=" + linker, "-Wl,--threads=1"]
    if os.environ.get("SDKROOT"):
        args.extend(["-isysroot", os.environ["SDKROOT"]])
    for arg in sys.argv[1:]:
        if not arg.startswith("-Wl,-plugin-opt="):
            args.append(arg)
            continue
        for flag in arg.split(",")[1:]:
            if re.fullmatch(r"-plugin-opt=O[0-3]", flag):
                args.append("-Wl,--lto-" + flag[-2:])
            elif re.fullmatch(r"-plugin-opt=mcpu=[\w.+-]+", flag):
                args += ["-Xlinker", "-mcpu", "-Xlinker", flag.split("=")[-1]]
            elif flag.startswith("-plugin-opt=sample-profile=") and os.path.isfile(flag.split("=", 2)[2]):
                # Match Clang's Darwin translation for -fprofile-sample-use.
                args += ["-Xlinker", "-mllvm", "-Xlinker", "-sample-profile-file="+flag.split("=", 2)[2]]
            else:
                sys.exit("unsupported Apple LTO linker argument: " + flag)
    os.execv(cc, args)


if __name__ == "__main__":
    main()
