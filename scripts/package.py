#!/usr/bin/env python3
"""Build a local POSIX release and verify both Core bootstrap seeds."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

from build_selfhost import build as build_selfhost
from linux_runtime import bundle_linux_llvm
from package_web import WEB_INPUTS, stage_web
from package_engineering import INPUTS, POSIX_CHECKS, stage_engineering

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--output', type=Path, required=True, help='new local release directory')
p.add_argument('--work-dir', type=Path, required=True, help='persistent bootstrap evidence')
p.add_argument('--bundle-vulkan', action='store_true',
               help='include a native Vulkan provider and quantum kernels (requires Vulkan headers and glslc)')
p.add_argument('--bundle-graphics', action='store_true',
               help='include the independent graphics SDK, native CLI and MCP frame planning tool')
p.add_argument('--bundle-systems', action='store_true',
               help='include the native Systems SDK, model and protocol compilers, examples and tests')
p.add_argument('--bundle-surface', action='store_true',
               help='include the native Surface SDK, Wayland, transport and input compilers')
p.add_argument('--bundle-composite', action='store_true',
               help='include the Composite SDK, native generator, offline tuner and examples')
p.add_argument('--bundle-cuda', action='store_true',
               help='include the Linux CUDA driver provider and compiled PTX workgroups')
p.add_argument('--bundle-macos-runtime', action='store_true',
               help='copy and relocate the seed and optional Vulkan runtime dependencies')
p.add_argument('--bundle-clang', action='store_true',
               help='stage matching Clang, compiler-rt, verifier and analysis tools with the macOS runtime')
p.add_argument('--lld-prefix', type=Path, help='also stage matched LLD drivers with --bundle-clang')
p.add_argument('--vulkan-include', type=Path, help='optional Vulkan include directory')
p.add_argument('--vulkan-library', type=Path, help='optional path to a host Vulkan library, e.g. MoltenVK')
p.add_argument('--llvm-feature', choices=('auto', 'llvm', 'llvm21', 'llvm22', 'llvm23'), default='auto',
               help='select the SDK and host driver together (auto prefers LLVM 23.1, llvm retains 21.1)')
p.add_argument('--bundle-linux-llvm', action='store_true',
               help='include the Linux seed’s LLVM runtime dependencies with private relative search paths')
p.add_argument('--debian-runtime-notices', action='store_true',
               help='stage Debian package notices for the bundled Linux runtime')
args = p.parse_args()
if (args.vulkan_include or args.vulkan_library) and not args.bundle_vulkan:
    p.error('--vulkan-include and --vulkan-library require --bundle-vulkan')
if args.bundle_cuda and sys.platform != 'linux':
    p.error('--bundle-cuda requires a native Linux host')
if args.bundle_macos_runtime and sys.platform != 'darwin':
    p.error('--bundle-macos-runtime requires macOS')
if args.bundle_clang and not args.bundle_macos_runtime:
    p.error('--bundle-clang requires --bundle-macos-runtime')
if args.lld_prefix and not args.bundle_clang:
    p.error('--lld-prefix requires --bundle-clang')
if args.bundle_linux_llvm and sys.platform != 'linux':
    p.error('--bundle-linux-llvm requires a native Linux host')
if args.debian_runtime_notices and not args.bundle_linux_llvm:
    p.error('--debian-runtime-notices requires --bundle-linux-llvm')
root = Path(__file__).resolve().parents[1]
graphics_inputs = ('tools/graphics', 'runtime/graphics', 'examples/graphics', 'docs/GFX*.md',
                   'docs/COCOA_WAY_3.md', 'docs/DEVICE_KERNEL.md', 'docs/MCP.md', 'docs/results/graphics04',
                   'tests/graphics', 'tests/device_support.py', 'scripts/build_graphics.py',
                   'scripts/macos_runtime.py', 'scripts/windows_support.py', 'stdlib/native_cc.flags',
                   'tests/engineering04/linux_guest.py', 'tests/engineering04/cross_hosted.py', 'LICENSE')
systems_inputs = ('tools/systems', 'tools/dx', 'tools/protocol', 'tools/profile', 'tools/blocks',
                  'runtime/systems', 'runtime/graphics/gfx_pool.h', 'runtime/graphics/gfx_commands.h',
                  'examples/systems', 'docs/SYS*.md', 'docs/COCOA_WAY_SYSTEMS.md', 'docs/MCP.md',
                  'docs/results/systems04', 'scripts/build_systems.py', 'scripts/verify_systems.py', 'scripts/sdk_build.py',
                  'scripts/systems_lto*.py', 'docs/LLVM_LTO.md', 'docs/MMIO_DISPATCH.md',
                  'tests/systems', 'tests/mcp_systems.py', 'tests/mcp_protocol.py',
                  'tests/graphics/sdk_manifest.py', 'tests/graphics/metal_barrier.m',
                  'tests/engineering04/linux_guest.py', 'tests/engineering04/cross_hosted.py',
                  'tests/regressions/bootstrap/native_abi/values.aeth', 'stdlib/native_cc.flags',
                  'src_aether/core', 'LICENSE')
surface_inputs = ('tools/input', 'tools/protocol', 'tools/transport', 'runtime/surface',
                  'runtime/systems/asys_protocol.h', 'runtime/systems/asys_region.h',
                  'runtime/systems/asys_ir.h', 'runtime/systems/protocol_io.c',
                  'runtime/graphics/gfx_pool.h', 'runtime/graphics/gfx_transfer.h',
                  'examples/surface', 'examples/systems/protocol', 'docs/COCOA_WAY_SURFACE.md',
                  'docs/SURFACE*.md', 'docs/TRANSPORT*.md', 'docs/WAY*.md', 'docs/SYS_PROTOCOL.md',
                  'docs/SYS_INPUT.md', 'docs/GFX_DELTA.md', 'docs/GFX_TRANSFER.md', 'docs/results/surface04',
                  'tests/surface', 'tests/systems/support.py', 'tests/systems/abi_inventory.py',
                  'tests/mcp_protocol.py', 'tests/mcp_systems.py', 'tests/mcp_surface.py', 'docs/MCP.md',
                  'tests/graphics/sdk_manifest.py', 'tests/engineering04/linux_guest.py',
                  'tests/engineering04/cross_hosted.py', 'scripts/sdk_build.py', 'scripts/build_surface.py',
                  'scripts/verify_surface.py', 'scripts/windows_support.py', 'stdlib/native_cc.flags', 'LICENSE')
composite_inputs = ('tools/composite', 'runtime/composite', 'examples/composite', 'docs/COMPOSITE*.md',
                    'docs/LLVM_*.md', 'docs/LEXER_PERFORMANCE.md', 'docs/MCP.md', 'tests/composite',
                    'tests/mcp_composite.py', 'scripts/build_composite.py', 'scripts/verify_composite.py',
                    'scripts/sdk_build.py', 'scripts/aether-opt', 'scripts/aether-cc',
                    'scripts/aether-ir', 'scripts/llvm-select.sh', 'stdlib/native_cc.flags', 'LICENSE')
work, out = args.work_dir.resolve(), args.output.resolve()
out.parent.mkdir(parents=True, exist_ok=True)
work.mkdir(parents=True, exist_ok=True)
if out.exists():
    p.error('output already exists; choose a new release directory')

def command(*args, env=None):
    subprocess.run(list(map(str, args)), cwd=root, env=env, check=True)

def output(*args):
    return subprocess.check_output(list(map(str, args)), cwd=root, text=True).strip()

def digest(path):
    sha = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            sha.update(chunk)
    return sha.hexdigest()

def source_commit():
    changes = output('git', 'status', '--porcelain', '--', 'Cargo.toml', 'Cargo.lock', 'rust-toolchain.toml',
                     'src', 'stdlib', 'runtime', 'jxz', 'tests', 'scripts', 'install.sh', 'src_aether',
                     'tools/mcp', 'tools/quantum', 'tools/device', 'examples/vqpu', 'examples/math', 'examples/web',
                     *graphics_inputs, *systems_inputs, *surface_inputs, *composite_inputs,
                     'examples/security', 'docs/SECURITY.md', *INPUTS, *POSIX_CHECKS)
    if changes:
        sys.exit('Commit release inputs before packaging:\n' + changes)
    return output('git', 'rev-parse', 'HEAD')

# Resolve rustc with the same selection rule as scripts/build.sh. An outer
# shell can have a different system rustc ahead of the pinned toolchain.
rust_version = output('sh', '-ec', '. ./scripts/toolchain.sh >/dev/null; rustc --version')
# Select once for both compilers, bootstrap subprocesses, SDK generators and
# metadata. Setting a cargo feature alone does not select the Clang used by JXZ.
selection = output('sh', '-ec', '. ./scripts/toolchain.sh >/dev/null; aether_select_llvm "$1"; '
                   'printf "%s\\n%s\\n%s\\n" "$aether_feature" "$AETHER_LLVM_VERSION" "$AETHER_LLVM_PREFIX"',
                   'select', args.llvm_feature)
args.llvm_feature, llvm_version, prefix = selection.splitlines()
prefix = Path(prefix)
os.environ.update(AETHER_LLVM_PREFIX=str(prefix), AETHER_LLVM_VERSION=llvm_version,
                  AETHER_IR_CC=str(root/'scripts/aether-cc'), CC=str(root/'scripts/aether-cc'),
                  PATH=str(prefix/'bin')+os.pathsep+os.environ['PATH'])
if sys.platform == 'darwin' and not os.environ.get('SDKROOT'):
    os.environ['SDKROOT'] = output('xcrun', '--sdk', 'macosx', '--show-sdk-path')
commit = source_commit()
target = Path(os.environ.get('CARGO_TARGET_DIR', root/'target')).resolve()
env = dict(os.environ, CARGO_TARGET_DIR=str(target))
with tempfile.TemporaryDirectory(prefix='.aether-package-', dir=out.parent) as scratch:
    stage = Path(scratch)
    (stage/'stdlib').mkdir()
    for path in sorted((root/'stdlib').glob('*.aeth')):
        shutil.copy2(path, stage/'stdlib'/path.name)
    (stage/'stdlib/windows').mkdir()
    for path in sorted((root/'stdlib/windows').glob('*.aeth')):
        shutil.copy2(path, stage/'stdlib/windows'/path.name)
    stage_web(root, stage, output("git", "ls-files", "--", *WEB_INPUTS).splitlines())
    stage_engineering(root, stage, output("git","ls-files","--",*INPUTS,*POSIX_CHECKS).splitlines())
    shutil.copy2(root/'install.sh', stage/'install.sh')
    for tool in ('aether04', 'aether-cc', 'llvm-select.sh', 'aether-ir'):
        shutil.copy2(root/'scripts'/tool, stage/tool)
    shutil.copy2(root/'tools/mcp/aether-mcp', stage/'aether-mcp')
    for path in ('tests/security_assets.py', 'tests/security_asset_contract.aeth',
                 'docs/SECURITY.md', 'examples/math/fit.aeth', 'examples/math/phase.aeth', 'examples/math/phase.json', 'examples/math/network.aeth',
                 'examples/math/native.json', 'tools/quantum/qplugins.aeth',
                 'examples/vqpu/grover.aeth', 'examples/vqpu/four_banks.aeth', 'examples/vqpu/two_spin.aeth', 'examples/vqpu/two_spin.json',
                 'examples/vqpu/shot_parity.ath', 'examples/vqpu/bell_service.aeth',
                 'examples/vqpu/feedback.aeth', 'examples/vqpu/noisy_clifford.aeth',
                 'examples/vqpu/teleport.aeth', 'examples/vqpu/router.aeth', 'examples/vqpu/scale_feedback.aeth',
                 'runtime/llvm/target_init.c', 'runtime/metal/bridge.m', 'runtime/metal/bridge.h',
                 'runtime/metal/provider.m', 'runtime/compute/provider.h', 'runtime/compute/loader.c', 'runtime/compute/metrics.c',
                 'runtime/vulkan/provider.c', 'runtime/vulkan/gemm.comp', 'scripts/build_vulkan.py',
                 'runtime/cudaq/bridge.cpp', 'runtime/cudaq/quake.py', 'runtime/cudaq/provider.h',
                 'runtime/cudaq/broker.c', 'scripts/build_cudaq.py', 'scripts/build_qhost.sh', 'tools/quantum/aqprobe.aeth',
                 'tools/mcp/aether_mcp.py', 'tools/mcp/queries.py'):
        dest = stage / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root/path, dest)
    # Optional local workers are source and lock files only. Never discover,
    # import or install a vendor SDK when building a default package.
    plugins = output('git', 'ls-files', '--', 'runtime/quantum', 'runtime/device').splitlines()
    for name in plugins:
        path = Path(name)
        if path.suffix in {'.py', '.aeth', '.lock', '.json'}:
            dest = stage / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root/path, dest)
    shutil.copy2(root/'scripts/qplugins.py', stage/'aether-qplugins-sdk')
    (stage/'aether-qplugins-sdk').chmod(0o755)
    assets = stage/'runtime/device'
    if args.bundle_vulkan:
        options = []
        if args.vulkan_include:
            options += ['--include', args.vulkan_include.resolve()]
        if args.vulkan_library:
            options += ['--library', args.vulkan_library.resolve()]
        command(sys.executable, '-B', stage/'scripts/build_vulkan.py', '--output', assets/'vulkan.so', *options)
    checks, generated = {}, []
    relocated_deps = None
    for backend in ('c', 'llvm'):
        build_env = env
        if backend == 'llvm' and args.bundle_linux_llvm:
            build_env = dict(env)
            flag = '-Clink-arg=-Wl,-rpath,$ORIGIN/lib'
            if 'CARGO_ENCODED_RUSTFLAGS' in build_env:
                build_env['CARGO_ENCODED_RUSTFLAGS'] = '\x1f'.join(filter(None, [build_env['CARGO_ENCODED_RUSTFLAGS'], flag]))
            else:
                build_env['RUSTFLAGS'] = ' '.join(filter(None, [build_env.get('RUSTFLAGS'), flag]))
        command('sh', 'scripts/build.sh', args.llvm_feature if backend == 'llvm' else backend, env=build_env)
        seed = stage / ('aethc' if backend == 'llvm' else 'aethc-c')
        shutil.copy2(target/'release/aethc', seed)
        if backend == 'llvm' and args.bundle_macos_runtime:
            # Exercise and hash exactly the executable that will be installed.
            from macos_runtime import bundle_macos_runtime
            bundle_macos_runtime(stage, args.bundle_vulkan, prefix=prefix,
                                 lld=args.lld_prefix.resolve() if args.lld_prefix else None,
                                 version=llvm_version, driver=args.bundle_clang)
        if backend == 'llvm' and output(seed, '--llvm-version') != llvm_version:
            sys.exit('seed loaded an unexpected LLVM runtime')
        if backend == 'llvm' and args.bundle_linux_llvm:
            relocated_deps, sources = bundle_linux_llvm(seed)
            provenance = work/'linux-runtime-sources.json'
            provenance.write_text(json.dumps(sources, indent=2)+'\n')
            if args.debian_runtime_notices:
                from package_notices import stage_debian_runtime_notices
                stage_debian_runtime_notices(stage, provenance)
        jxz = stage / ('jxz' if backend == 'llvm' else 'jxz-c')
        command('sh', 'jxz/build.sh', jxz, env={**env, 'AETHC': str(seed), 'AETHER_BACKEND': backend})
        command(jxz, '--version')
        boot = work / ('bootstrap-' + backend)
        command(sys.executable, 'tests/bootstrap_core.py', '--backend', backend, '--compiler', seed, '--work-dir', boot, env=env)
        meta = json.loads((boot/'results.json').read_text())
        if not meta['metadata']['complete'] or meta['metadata']['seed_sha256'] != digest(seed):
            sys.exit('bootstrap receipt does not match release compiler')
        checks[backend] = dict(seed=digest(seed), checks=len(meta['checks']), stage4=digest(boot/'stage4'), results=(boot/'results.json').relative_to(work).as_posix())
        generated.append(digest(boot/'stage4.c'))
    if generated[0] != generated[1] or source_commit() != commit:
        sys.exit('bootstrap fixed point or source identity changed')
    shutil.copy2(work/'bootstrap-llvm/stage4', stage/'aethc-core')
    native = stage / 'aethc-native'
    regular = build_selfhost(stage / 'aethc-core', work/'regular', native, 'llvm')
    version = output(stage/'aethc', '--version').split()[1]
    if (output(stage/'aethc-c', '--version') != f'aethc {version}'
            or output(native, '--version') != f'aethc {version} (self-hosted)'):
        sys.exit('packaged compiler versions disagree')
    for backend in ('c', 'llvm'):
        jxz_native = stage / ('jxz-native-c' if backend == 'c' else 'jxz-native')
        command('sh', 'jxz/build.sh', jxz_native,
                env={**env, 'AETHC': str(native), 'AETHER_BACKEND': backend})
        command(jxz_native, '--version')
    for tool in ('jxz', 'jxz-c', 'jxz-native', 'jxz-native-c'):
        if output(stage/tool, '--version') != f'jxz {version}':
            sys.exit(f'{tool} and compiler versions disagree')
    for tool in ('qisa', 'device', 'qhost'):
        command('sh', f'scripts/build_{tool}.sh', stage,
                env={**env, 'AETHC': str(native), 'AETHER_BACKEND': 'llvm'})
    # Build relocatable, digest-covered observation assets. Compilation
    # doesn't need to enumerate devices. Keep build caches out of the package.
    devices = []
    if sys.platform == 'darwin':
        command(env.get('CC', 'clang'), '-O2', '-fobjc-arc', '-dynamiclib',
                stage/'runtime/metal/provider.m', stage/'runtime/metal/bridge.m',
                '-framework', 'Foundation', '-framework', 'Metal', '-Wl,-install_name,@rpath/metal.dylib',
                '-o', assets/'metal.dylib')
        devices.append('metal')
    if args.bundle_vulkan:
        devices.append('vulkan')
    for device in devices:
        for kernel in ('vqpu', 'pauli', 'sample', 'parity', 'born', 'branch', 'statevector', 'qlayer'):
            command(stage/'aether-device', assets/f'{kernel}.aeth',
                    '--devicec', stage/'devicec', '--target', device, '--cache', work/'device-cache',
                    '-o', assets/f'{kernel}-{device}.adk')
    if args.bundle_cuda:
        command('sh', 'scripts/build_device_provider.sh', 'cuda', stage, work/'cuda', env=env)
    if args.bundle_graphics:
        graphics = stage/'graphics'
        opts = ['--compiler', native, '--devicec', stage/'devicec', '--out', graphics,
                '--hardware', 'both' if len(devices) == 2 else (devices or ['none'])[0]]
        if args.vulkan_include:
            opts += ['--vulkan-include', args.vulkan_include.resolve()]
        if args.vulkan_library:
            opts += ['--vulkan-library', args.vulkan_library.resolve()]
        command(sys.executable, '-B', root/'scripts/build_graphics.py', *opts)
        shutil.copy2(graphics/'bin/aether-graphics', stage/'aether-graphics')
    extras = ((graphics_inputs if args.bundle_graphics else ()) +
              (systems_inputs if args.bundle_systems else ()) +
              (surface_inputs if args.bundle_surface else ()) +
              (composite_inputs if args.bundle_composite else ()))
    if extras:
        for name in output('git', 'ls-files', '--', *extras).splitlines():
            src = root/name
            if src.is_symlink() or not src.is_file():
                raise ValueError('invalid SDK input ' + name)
            (stage/name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, stage/name)
    # Build only from the staged, tracked tree. A local Cargo target or a
    # generated customer model must never be picked up by copy_tree.
    sdk_names = [name for name in ('systems', 'surface', 'composite') if getattr(args, 'bundle_' + name)]
    for name in sdk_names:
        command(sys.executable, '-B', stage/'scripts'/f'build_{name}.py', '--compiler', native,
                '--out', stage/name)
    if source_commit() != commit:
        sys.exit('source identity changed during the regular compiler build')
    (work/'regular-bootstrap.json').write_text(json.dumps(regular, indent=2)+'\n')
    libs = {str(f.relative_to(stage)): digest(f) for f in sorted((stage/'stdlib').rglob('*')) if f.is_file()}
    files = [dict(name=str(f.relative_to(stage)), bytes=f.stat().st_size, sha256=digest(f))
             for f in sorted(stage.rglob('*')) if f.is_file() and stage/'stdlib' not in f.parents]
    deps = ['otool', '-L'] if sys.platform == 'darwin' else ['ldd']
    deps = relocated_deps or output(*deps, stage/'aethc').splitlines()
    manifest = dict(release_id=out.name, version=version, source_commit=commit, platform=dict(system=platform.system(), machine=platform.machine()),
                    compiler_features=['llvm', 'c'], llvm_feature=args.llvm_feature, observation_devices=['cpu', *devices],
                    statevector_devices=['cpu', *devices] + (['cuda'] if args.bundle_cuda else []),
                    artifacts=files, stdlib=dict(files=libs),
                    bootstrap=checks, regular_compiler={key: value for key, value in regular.items() if key != 'commands'}, core_generated_c_sha256=generated[0], rust=rust_version,
                    clang=output(env['CC'], '--version').splitlines()[0],
                    toolchain=dict(llvm=llvm_version, clang=output(env['CC'], '-dumpversion'),
                                   target=output(env['CC'], '-dumpmachine'), cpu=env.get('AETHER_LLVM_CPU') or 'default',
                                   bundled=args.bundle_clang, lld=bool(args.lld_prefix)),
                    dynamic_dependencies=deps[1:] if sys.platform == 'darwin' else deps)
    if args.bundle_graphics:
        manifest['graphics'] = dict(abi=1, devices=['cpu', *devices], sdk='graphics/sdk.json')
    for name in sdk_names:
        sdk = json.loads((stage/name/'sdk.json').read_bytes())
        manifest[name] = dict(abi=sdk['abi'], sdk=f'{name}/sdk.json',
                              tools=sdk['tools'], archives=sorted(sdk['archives']))
    receipt = stage/'manifest.json'
    receipt.write_text(json.dumps(manifest, ensure_ascii=False, indent=2)+'\n')
    checksum = digest(receipt)
    stage.rename(out)
print(f'{checksum}  {out}/manifest.json')
