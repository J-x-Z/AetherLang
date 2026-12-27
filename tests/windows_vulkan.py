#!/usr/bin/env python3
"""Build Windows x64 GPU fixtures using Aether and a MinGW Clang driver, or run them on Windows."""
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
import tempfile

repo = Path(__file__).resolve().parents[1]
fixtures = ('provider_abi', 'runtime', 'statevector16')
parser = argparse.ArgumentParser(description=__doc__)
sub = parser.add_subparsers(dest='action', required=True)
build = sub.add_parser('build', help='compile the provider, reusable loader object and Aether programs')
build.add_argument('--compiler', type=Path, required=True, help='Aether stage-0 compiler with target-aware code generation')
build.add_argument('--cc', default='clang', help='MinGW Clang or Zig cc wrapper')
build.add_argument('--glslc', default='glslc')
build.add_argument('--include', type=Path, help='Vulkan-Headers include directory')
build.add_argument('--library', type=Path, help='Vulkan loader import library for Windows x64')
native = sub.add_parser('native', help='build fixtures on Windows with a verified SDK and its Vulkan provider')
native.add_argument('--kit', type=Path, required=True, help='extracted SDK validated by scripts/validate_windows.py')
native.add_argument('--cc', type=Path, required=True, help='native x64 Clang with its Windows SDK')
native.add_argument('--scale', action='store_true', help='also prepare the quantum_scale.py --prebuilt suite')
test = sub.add_parser('run', help='require actual GPU dispatch and record the results')
test.add_argument('--report', type=Path, help='separate report path when reusing binaries across GPUs')
test.add_argument('--vendor', default='0', help='expected PCI vendor in hexadecimal, or 0 for any')
for cmd in (native, test):
    cmd.add_argument('--states', action='store_true',
                     help='select the budget and full 22-qubit FP64 reference suite instead of the smoke suite')
for cmd in (build, native, test):
    cmd.add_argument('--dir', type=Path, required=True, help='Windows executable and provider directory')
    cmd.add_argument('--backends', nargs='+', choices=['c','llvm'], default=['c','llvm'])
args = parser.parse_args()
if getattr(args, 'states', False):
    fixtures = ('sv_budget', 'sv_cases')
out = args.dir.resolve()
dll = out/'aether_vulkan.dll'
loader = out/'loader.obj'
if args.action == 'native':
    if os.name != 'nt' or not __debug__:
        parser.error('native requires Windows with Python assertions enabled')
    from device_support import Runner
    kit = args.kit.resolve(strict=True)
    cc = args.cc.resolve(strict=True)
    assets = kit/'runtime/device'
    src = repo/'tests/regressions'
    out.mkdir(parents=True, exist_ok=False)
    t = Runner(argparse.Namespace(work_dir=out, device='vulkan'))
    t.sysroot = kit
    t.env.pop('AETHER_PATH', None)
    shutil.copyfile(assets/'vulkan.dll', dll)
    t.run([cc, '-std=c11', '-O2', '-c', kit/'runtime/compute/loader.c', '-o', loader])
    if args.states:
        image = 'statevector-vulkan.adk'
        shutil.copyfile(assets/image, out/image)
        programs = [('sv_budget', src/'math/sv_budget.aeth', []),
                    ('sv_cases', src/'math/sv_cases.aeth', ['--link-object', loader])]
    else:
        programs = [(f, src/'compute'/f'{f}.aeth', ['--link-object', loader]) for f in fixtures]
    if args.scale:
        from quantum_scale import cases, feedback
        timing = out/'timing.obj'
        # The timing harness already includes loader.c.
        t.run([cc, '-std=c11', '-O2', '-DAETHER_INSTALLED_LOADER', '-I', kit,
               '-c', src/'compute/device_timing.c', '-o', timing])
        programs.append(('scale', src/'compute/grid_scale.aeth', ['--link-object', timing, '-l', 'psapi']))
        programs.extend((f, src/'vqpu'/f'{f}.aeth', []) for f in ('joint22', 'scale_compact'))
        shutil.copyfile(assets/'vqpu-vulkan.adk', out/'vqpu-vulkan.adk')
        tasks = argparse.Namespace(only=['tasks'], device='vulkan', mode='acceptance')
        for q in sorted({q for _, q, _ in cases(tasks)}):
            feedback(t, kit/'qisac.exe', q)
    for backend in args.backends:
        for name, source, link in programs:
            t.run([kit/'aethc.exe', 'build', source, '--sysroot', kit, '--cc', cc, '--backend',
                   backend, '-O2', *link, '-o', out/f'{name}-{backend}.exe'])
    print(out/'results.json')
elif args.action == 'build':
    out.mkdir(exist_ok=True, parents=True)
    target = 'x86_64-windows-gnu'
    cc = [args.cc, '--target=' + target, '-O2']
    provider = [sys.executable, repo/'scripts/build_vulkan.py', '--cc', args.cc, '--target', target,
                '--glslc', args.glslc, '--output', dll]
    if args.include:
        provider.extend(['--include', args.include])
    if args.library:
        provider.extend(['--library', args.library.resolve()])
    subprocess.run(provider, check=True)
    subprocess.run([*cc, '-Wall','-Wextra','-Werror','-std=c11','-c',repo/'runtime/compute/loader.c','-o',loader], check=True)
    with tempfile.TemporaryDirectory(prefix='aether-gpu-', dir=out) as temp:
        for name in fixtures:
            source = repo/'tests/regressions/compute'/f'{name}.aeth'
            for backend in args.backends:
                emitted = Path(temp)/(name + ('.c' if backend=='c' else '.obj'))
                emit = '--emit-c' if backend=='c' else '--emit-obj'
                subprocess.run([args.compiler,source,'--sysroot',repo,'--backend',backend,'--target',
                                'x86_64-pc-windows-gnu','-O2',emit,'-o',emitted],check=True)
                subprocess.run([*cc,'-s',emitted,loader,'-o',out/f'{name}-{backend}.exe'],check=True)
else:
    if os.name != 'nt':
        parser.error('run requires native Windows')
    try:
        vendor = int(args.vendor, 16)
    except ValueError:
        parser.error('--vendor requires a hexadecimal PCI vendor ID')
    if not 0 <= vendor <= 0xffff:
        parser.error('--vendor must fit a PCI vendor ID')
    env = os.environ.copy()
    if vendor:
        args.vendor = format(vendor, 'x')
        env['AETHER_VK_VENDOR'] = args.vendor
        env.pop('AETHER_VK_DEVICE', None)
        env.pop('AETHER_VK_INDEX', None)
    files = [dll, loader, *(out/f'{f}-{b}.exe' for f in fixtures for b in args.backends)]
    if args.states:
        from quantum_scale import MIB, allowance, headroom
        image = out/'statevector-vulkan.adk'
        files.append(image)
    output = args.report.resolve() if args.report else out/'windows-vulkan-results.json'
    if args.report:
        output.parent.mkdir(parents=True, exist_ok=True)
        if output.exists():
            parser.error('choose a fresh --report path')
    report = dict(host=platform.node(), platform=platform.platform(), expected_vendor=args.vendor,
                  heap=env.get('AETHER_VK_HEAP') or 'default',
                  hashes={f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in files}, runs=[])
    def run(name, backend, argv, expected, matches):
        binary = out/f'{name}-{backend}.exe'
        result = subprocess.run([binary,*argv],cwd=out,env=env,capture_output=True,text=True,timeout=120)
        report['runs'].append(dict(binary=binary.name,args=list(map(str,argv)),exit=result.returncode,
                                   stdout=result.stdout,stderr=result.stderr))
        output.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
        if result.returncode!=expected or any(value not in result.stdout for value in matches):
            raise SystemExit(f'{binary.name} {argv}: {result.returncode}\n{result.stdout}{result.stderr}')
        return result.stdout
    for backend in args.backends:
        if args.states:
            run('sv_budget', backend, [], 0, ['preflight q=22 batch=1 ', 'preflight q=28 batch=1 '])
            # 64 MiB FP64 reference, 32 MiB host and 32 MiB device FP32,
            # 32 MiB for staging, control and reductions, 320 MiB for driver/process.
            total, available = headroom()
            if allowance(total, available, 512*MIB) < 480*MIB:
                raise SystemExit('insufficient memory for full-state validation')
            text = run('sv_cases', backend, ['vulkan', str(dll), str(image), 'large'], 0,
                       ['q=6 batch=64 ', 'q=17 batch=1 ', 'failed=0\n'])
            device = re.search(r'^device=.+ id=(\d+)$', text, re.MULTILINE)
            if not device or (vendor and int(device[1]) >> 32 != vendor):
                raise SystemExit('selected device mismatch')
            rows = [json.loads(s) for s in text.splitlines() if s.startswith('{"engine":')]
            expected = [(g, e, r) for g in (10, 22, 48) for e, r in ((1, 0), (3, 0), (3, 1))]
            if ([(x['gates'], x['engine'], x['repeat']) for x in rows] != expected or
                    any(x['amplitudes'] != 4194304 or (x['gates'] >= 22 and x['nonzero'] != 4194304)
                        for x in rows)):
                raise SystemExit('incomplete 22-qubit reference comparison')
            continue
        run('provider_abi',backend,[r'.\aether_vulkan.dll',args.vendor],0,['gpu=','checked=99'])
        run('provider_abi',backend,[dll.name,args.vendor],3,['open error 1 native 0'])
        run('provider_abi',backend,[r'.\missing-aether-provider.dll',args.vendor],3,['open error 10 native 126'])
        for mode, path, ident in [('cpu',[],1),('vulkan',[str(dll)],3)]:
            run('runtime',backend,[mode,*path],0,[f'compute backend={ident} ','error=0.00000000'])
            run('statevector16',backend,[mode,*path],0,[f'quantum backend={ident} qubits=16 amplitudes=65536',
                                                        'submissions=42 ','remaining=0\n'])
    print(output)
