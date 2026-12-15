#!/usr/bin/env python3
"""Compile the Vulkan 1.0 compute provider with a native or NDK C compiler."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--output', type=Path, required=True)
driver = parser.add_mutually_exclusive_group()
driver.add_argument('--cc', default=os.environ.get('CC', 'clang'))
driver.add_argument('--zig', help='use this Zig executable as the C driver')
parser.add_argument('--target', help='optional Clang target triple for cross-compilation')
parser.add_argument('--android', action='store_true', help='align NDK library segments for 4 and 16 KiB pages')
parser.add_argument('--glslc', default='glslc')
parser.add_argument('--include', type=Path, action='append', default=[])
parser.add_argument('--library', help='Vulkan linker flag or absolute import library file')
args = parser.parse_args()
source = Path(__file__).resolve().parents[1]/'runtime/vulkan'
out = args.output.resolve()
out.parent.mkdir(exist_ok=True, parents=True)
with tempfile.TemporaryDirectory(prefix='.vulkan-', dir=out.parent) as tmp:
    work = Path(tmp)
    subprocess.run([args.glslc, '--target-env=vulkan1.0', '-O', '-mfmt=c', source/'gemm.comp',
                    '-o', work/'gemm_spv.h'], check=True)
    link = '-dynamiclib' if out.suffix == '.dylib' else '-shared'
    windows = out.suffix.lower() == '.dll'
    library = args.library or ('-lvulkan-1' if windows else '-lvulkan')
    flags = ['--target=' + args.target] if args.target else []
    if args.android:
        flags.extend(['-Wl,-z,max-page-size=16384', '-Wl,-z,common-page-size=16384'])
    if not windows:
        flags.append('-fPIC')
    if sys.platform == 'darwin' and not args.target and not windows and not args.android:
        link = '-dynamiclib'
        flags.append('-Wl,-install_name,@rpath/' + out.name)
    includes = [flag for path in [work,*args.include] for flag in ['-I', str(path)]]
    cc = [args.zig, 'cc', '-s'] if args.zig else [args.cc]
    subprocess.run([*cc,'-std=c11','-O2',*flags,'-Wall','-Wextra','-Werror',*includes,
                    link,source/'provider.c',library,'-o',work/out.name], check=True)
    os.replace(work/out.name, out)
