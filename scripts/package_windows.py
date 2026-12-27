#!/usr/bin/env python3
"""Freeze one Git revision and cross-build a portable Windows acceptance bundle.

No Windows image is executed. Existing native seeds and Zig caches are reused.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib

from windows_support import inspect_pe
from package_web import WEB_INPUTS, stage_web
from package_engineering import INPUTS, stage_engineering

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--compiler', required=True, type=Path, help='existing native Aether-built seed')
p.add_argument('--output', required=True, type=Path, help='new bundle directory; never overwritten')
p.add_argument('--work-dir', required=True, type=Path, help='cross-build logs and intermediates')
p.add_argument('--revision', default='HEAD', help='committed source revision, resolved once')
p.add_argument('--zig', default='zig')
p.add_argument('--zig-cache', type=Path, help='reuse an existing Zig global cache')
p.add_argument('--quantum-seed', type=Path, help='Override the Aether-built compiler for optional QISA/Vulkan tools')
p.add_argument('--vulkan-include', type=Path, help='directory containing vulkan/vulkan.h')
p.add_argument('--vulkan-library', type=Path, help='Windows x64 Vulkan import library')
a = p.parse_args()
if a.vulkan_include and a.vulkan_library:
    a.quantum_seed = a.quantum_seed or a.compiler
elif a.quantum_seed or a.vulkan_include or a.vulkan_library:
    p.error('supply --vulkan-include and --vulkan-library together for the quantum kit')
repo = Path(__file__).resolve().parents[1]
out, base, seed = a.output.resolve(), a.work_dir.resolve(), a.compiler.resolve(strict=True)
if out.exists():
    p.error('output already exists; choose a new bundle directory')
out.parent.mkdir(parents=True, exist_ok=True)
base.mkdir(parents=True, exist_ok=True)
work = Path(tempfile.mkdtemp(prefix='windows-package-', dir=base))
commit = subprocess.check_output(['git', 'rev-parse', '--verify', a.revision+'^{commit}'], cwd=repo, text=True).strip()
# The package can target a revision other than the working tree or build seed.
cargo_manifest = subprocess.check_output(['git', 'show', commit + ':Cargo.toml'], cwd=repo, text=True)
version = tomllib.loads(cargo_manifest)['package']['version']
source = work/'source'
source.mkdir()
suite_files = ['scripts/bootstrap_windows.py', 'scripts/bootstrap_jxz_windows.py',
               'scripts/windows_support.py', 'tests/bootstrap_windows_native.py',
               'tests/bootstrap_lsp.py', 'jxz/tests/windows_native.py']
# Rebuilding a historical revision retains that revision's test payload.
csv_files = ['tests/windows_csv.py', 'tests/regressions/platform/windows_stdio_binary.aeth',
             'examples/analysis/regress.aeth']
has_csv_suite = subprocess.check_output(
    ['git', 'ls-tree', '--name-only', commit, '--', csv_files[0]], cwd=repo, text=True
).strip() == csv_files[0]
if has_csv_suite:
    suite_files.extend(csv_files)
process_suite = ['tests/process_lifecycle.py', 'tests/regressions/process/lifecycle.aeth',
                 'tests/regressions/process/lifecycle_windows.aeth']
if subprocess.check_output(['git', 'ls-tree', '--name-only', commit, '--', process_suite[0]], cwd=repo):
    suite_files.extend(process_suite)
snapshot_fixture = 'tests/regressions/large_value_snapshot.aeth'
has_snapshot_fixture = bool(subprocess.check_output(
    ['git', 'ls-tree', '--name-only', commit, '--', snapshot_fixture], cwd=repo))
if has_snapshot_fixture:
    suite_files.append(snapshot_fixture)
# Pack only the adapter from the requested revision. Old releases predate MCP.
mcp_files = ['tools/mcp/aether_mcp.py', 'tools/mcp/queries.py']
frozen_mcp = subprocess.check_output(
    ['git', 'ls-tree', '--name-only', commit, '--', *mcp_files], cwd=repo, text=True
).splitlines()
if frozen_mcp and set(frozen_mcp) != set(mcp_files):
    sys.exit('Incomplete MCP adapter in the requested revision')
if frozen_mcp:
    suite_files.extend(subprocess.check_output(
        ['git', 'ls-tree', '--name-only', commit, '--', 'tests/mcp_queries.py', 'tests/mcp_protocol.py'],
        cwd=repo, text=True).splitlines())
launcher = 'tools/mcp/aether-mcp.cmd'
has_launcher = bool(subprocess.check_output(['git', 'ls-tree', '--name-only', commit, '--', launcher], cwd=repo))
abi_fixture = 'tests/regressions/aggregates/win64'
suite_files.extend(subprocess.check_output(
    ['git', 'ls-tree', '--name-only', commit, '--', abi_fixture+'.aeth', abi_fixture+'.c'],
    cwd=repo, text=True).splitlines())
security = ['examples/security/protected_aqi.aeth', 'tests/security_assets.py',
            'tests/security_asset_contract.aeth', 'docs/SECURITY.md']
if a.quantum_seed and subprocess.check_output(
        ['git', 'ls-tree', '--name-only', commit, '--', 'stdlib/secure_asset.aeth'], cwd=repo):
    suite_files.extend(security)
paths = ['src_aether/core', 'jxz/src', 'stdlib', *suite_files, *frozen_mcp]
kit_files = subprocess.check_output(['git','ls-tree','-r','--name-only',commit,'--',*INPUTS],
                                    cwd=repo,text=True).splitlines()
if "tools/verify/aether-verify" in kit_files:
    paths.extend(path for path in kit_files if path not in paths)
web_launcher = 'scripts/aether-web.cmd'
has_web = bool(subprocess.check_output(['git', 'ls-tree', '--name-only', commit, '--', web_launcher], cwd=repo))
if has_web:
    web_suite = "tests/web/released.py"
    suite_files.append(web_suite)
    paths.extend(p for p in (*WEB_INPUTS, web_launcher, web_suite) if p not in paths)
if a.quantum_seed:
    paths.extend(['tools/quantum', 'runtime/compute', 'runtime/vulkan', 'runtime/device',
                  'examples/vqpu', 'examples/math', 'scripts/device.py', 'scripts/build_vulkan.py', 'tests/package_quantum.py'])
    if subprocess.check_output(['git', 'ls-tree', '--name-only', commit, '--', 'tools/device'], cwd=repo):
        paths.append('tools/device')
    suite_files.append('tests/package_quantum.py')
    client = 'tests/regressions/compute/runtime.aeth'
    if subprocess.check_output(['git', 'ls-tree', '--name-only', commit, '--', client], cwd=repo):
        paths.append(client)
        suite_files.append(client)
if has_launcher:
    paths.append(launcher)
archive = subprocess.check_output(['git', 'archive', '--format=tar', commit, *paths], cwd=repo)
with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
    for item in tar:
        path = Path(item.name)
        if path.is_absolute() or '..' in path.parts or not (item.isdir() or item.isfile()):
            raise RuntimeError('unexpected source archive entry: '+item.name)
        dest = source/path
        if item.isdir():
            dest.mkdir(parents=True, exist_ok=True)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(tar.extractfile(item).read())

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

report = dict(source_commit=commit, native_windows_executed=False, status='in-progress',
              seed=dict(path=str(seed), sha256=sha(seed)), jobs=[])
def save():
    (work/'results.json').write_text(json.dumps(report, indent=2)+'\n')
    (base/'latest.json').write_text(json.dumps(dict(run_dir=str(work), results=str(work/'results.json')), indent=2)+'\n')
save()
env = {**os.environ, 'TMPDIR':str(work)}
# Debug-mode COFF links otherwise use the wall clock, including O0 fixtures
# whose hashes are recorded in the portable evidence.
env.setdefault('SOURCE_DATE_EPOCH', subprocess.check_output(
    ['git', 'show', '-s', '--format=%ct', commit], cwd=repo, text=True).strip())
zig = shutil.which(a.zig)
if not zig:
    p.error('Zig was not found; supply --zig with the existing executable')
report['zig'] = subprocess.check_output([zig, 'version'], text=True).strip()
cache = (a.zig_cache or base/'zig-cache').resolve()
cache.mkdir(parents=True, exist_ok=True)
env.update(ZIG_GLOBAL_CACHE_DIR=str(cache), ZIG_LOCAL_CACHE_DIR=str(work/'zig-local'))

def run(name, command):
    start = time.monotonic()
    with (work/(name+'.stdout.log')).open('wb') as stdout, (work/(name+'.stderr.log')).open('wb') as stderr:
        result = subprocess.run(list(map(str, command)), env=env, cwd=source, stdout=stdout, stderr=stderr, timeout=1200)
    report['jobs'].append(dict(name=name, command=list(map(str,command)), status=result.returncode,
                               seconds=time.monotonic()-start))
    save()
    if result.returncode:
        report['status']='failed: '+name
        save()
        raise SystemExit(f'{name} failed; see {work}/{name}.stderr.log and .stdout.log')

def build_quantum(stage):
    """Compile the frozen sources. Only the separately loaded provider imports Vulkan."""
    compiler = a.quantum_seed.resolve(strict=True)
    # The host compiler builds SPIR-V via devicec. The QISA compiler itself
    # uses the same Win32 host modules as the selected self-hosted compiler.
    devicec = work/'devicec'
    run('devicec', [seed, 'build', 'src_aether/core/devicec.aeth', '--sysroot', source,
                    '--backend', 'llvm', '-O2', '-o', devicec])
    pack = [work/'aether-device']
    if (source/'tools/device/pack.aeth').exists():
        run('device-pack', [seed, 'build', 'tools/device/pack.aeth', '--sysroot', source,
                            '--backend', 'llvm', '-O2', '-o', pack[0]])
    else:  # Packaging an older, explicitly pinned revision.
        pack = [sys.executable, '-B', 'scripts/device.py']
    products = []
    entries = {name: source/f'tools/quantum/{name}.aeth' for name in ('vqrun', 'vqsample', 'vqobserve')}
    entries['qisac'] = stage/'source/core/qisac.aeth'
    if (source/'tools/quantum/equiv.aeth').is_file():
        entries['aether-equiv'] = source/'tools/quantum/equiv.aeth'
    if (source/'tools/quantum/schedule.aeth').is_file():
        entries['aether-schedule'] = source/'tools/quantum/schedule.aeth'
        entries['aether-qplugins'] = source/'tools/quantum/qplugins.aeth'
        (stage/'examples/math').mkdir(parents=True)
        for name in ('native.json', 'phase.aeth', 'phase.json', 'fit.aeth', 'network.aeth'):
            shutil.copy2(source/'examples/math'/name, stage/'examples/math'/name)
    for name, entry in entries.items():
        obj, exe = work/(name+'.o'), stage/(name+'.exe')
        run(name+'-emit', [compiler, entry, '--sysroot', source, '--target', 'x86_64-pc-windows-gnu',
                           '--backend', 'llvm', '-O2', '--emit-obj', '-o', obj])
        loader = ['runtime/compute/loader.c'] if name in (
            'vqsample', 'vqobserve', 'aether-schedule', 'aether-qplugins') else []
        if name == 'aether-schedule':
            loader.append('runtime/compute/metrics.c')
        run(name+'-link', [zig, 'cc', '-target', 'x86_64-windows-gnu', '-O2', '-s', obj,
                           *loader, '-lshell32', '-lbcrypt', '-lm', '-o', exe])
        products.append(inspect_pe(exe, {'_wopen', '_read'} if loader else ()))
    assets = stage/'runtime/device'
    assets.mkdir(parents=True)
    # User-built device clients need the same public loader ABI as vqsample.
    # Keep it tied to the archived SDK revision, including the header it uses.
    glue = stage/'runtime/compute'
    glue.mkdir(parents=True, exist_ok=True)
    for name in ('loader.c', 'provider.h', 'metrics.c'):
        src = source/'runtime/compute'/name
        if name != 'metrics.c' or src.is_file():
            shutil.copy2(src, glue/name)
    run('provider', [sys.executable, '-B', 'scripts/build_vulkan.py', '--zig', zig,
                     '--target', 'x86_64-windows-gnu', '--include', a.vulkan_include.resolve(strict=True),
                     '--library', a.vulkan_library.resolve(strict=True), '--output', assets/'vulkan.dll'])
    products.append(inspect_pe(assets/'vulkan.dll', {'vkCmdCopyBuffer'}, library=True))
    kernels = ['vqpu', 'pauli', 'sample', 'parity', 'born', 'branch']
    if 'aether-schedule' in entries:
        kernels.append('statevector')
    if (source/'runtime/device/qlayer.aeth').exists():
        kernels.append('qlayer')
    for kernel in kernels:
        run(kernel+'-vulkan', [*pack, f'runtime/device/{kernel}.aeth',
                              '--devicec', devicec, '--target', 'vulkan', '--cache', work/'adk',
                              '-o', assets/f'{kernel}-vulkan.adk'])
    shutil.copytree(source/'examples/vqpu', stage/'examples/vqpu')
    return products

cross = {}
for name, script in [('compiler','bootstrap_windows.py'),('jxz','bootstrap_jxz_windows.py')]:
    folder = work/name
    folder.mkdir()
    (folder/'zig-cache').symlink_to(cache, target_is_directory=True)
    # Older archived bootstraps lack the packaging option. Preserve their
    # original contract rather than changing the archived source.
    bootstrap = source/'scripts'/script
    usage = subprocess.check_output([sys.executable, '-B', bootstrap, '--help'], cwd=source, env=env)
    options = ['--strip'] if b'--strip' in usage.split() else []
    run(name, [sys.executable, bootstrap, '--compiler',seed,'--work-dir',folder,'--zig',zig,*options])
    selected = Path(json.loads((folder/'latest.json').read_text())['run_dir'])
    receipt = json.loads((selected/'results.json').read_text())
    if receipt['native_windows_executed'] or any(x['status'] for x in receipt['checks']):
        raise RuntimeError('invalid cross-build receipt')
    cross[name] = (selected,receipt)

# Publish only after both independent cross-link matrices and PE audits pass.
stage = Path(tempfile.mkdtemp(prefix='.'+out.name+'-', dir=out.parent))
try:
    for name, exe in [('compiler','aethc.exe'),('jxz','jxz.exe')]:
        shutil.copy2(cross[name][0]/exe, stage/exe)
    shutil.copytree(source/'stdlib',stage/'stdlib')
    # Current compilers resolve adapters by target. Keep POSIX originals for
    # Linux cross builds. Frozen older revisions still need root overlays.
    target_aware = b'BT_WINDOWS_GNU' in (source/'src_aether/core/model.aeth').read_bytes()
    platform_modules = {}
    for adapter in sorted((source/'stdlib/windows').glob('*.aeth')):
        if not target_aware:
            shutil.copy2(adapter, stage/'stdlib'/adapter.name)
        platform_modules['stdlib/'+adapter.name] = 'stdlib/windows/'+adapter.name
    shutil.copytree(cross['compiler'][0]/'source',stage/'source/core')
    shutil.copytree(cross['jxz'][0]/'source',stage/'source/jxz')
    for path in [*suite_files, *frozen_mcp]:
        dest=stage/path;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source/path,dest)
    stage_engineering(source,stage,kit_files,windows=True)
    if has_web:
        stage_web(source, stage, (p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file()), windows=True)
    if has_launcher:
        (stage/'aether-mcp.cmd').write_bytes((source/launcher).read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n'))
    # These packaging/acceptance wrappers are hashed independently of the frozen
    # language source, so a later packaging fix never mislabels its source commit.
    for name in ['package_windows.py','package_web.py','validate_windows.py']:
        shutil.copy2(repo/'scripts'/name,stage/'scripts'/name)
    shutil.copy2(repo/'scripts/windows_native.ps1',stage/'Test-Native.ps1')
    (stage/'evidence').mkdir()
    for name,(selected,receipt) in cross.items():
        # Keep absolute build paths and raw user/tool output in the local work directory.
        portable = {key:receipt[key] for key in
                    ('status','native_windows_executed','seed_sha256','source_hashes')}
        portable['target'] = 'x86_64-windows-gnu'
        portable['checks'] = [{'label':step['label'], 'status':step['status']}
                              for step in receipt['checks']]
        portable['products'] = [dict(product, file=Path(product['file']).name)
                                for product in receipt['products']]
        portable['artifact'] = Path(receipt['artifact']).name
        (stage/'evidence'/f'{name}-cross.json').write_text(json.dumps(portable,indent=2)+'\n')
    products=[inspect_pe(stage/'aethc.exe',{'CreateProcessW','GetCommandLineW','_errno'}),
              inspect_pe(stage/'jxz.exe',{'CreateProcessW','FindFirstFileW','CreateHardLinkW','_errno'})]
    if a.quantum_seed:
        products.extend(build_quantum(stage))
    for product in products:
        product['file']=Path(product['file']).relative_to(stage).as_posix()
    # Only Windows-provided DLLs are allowed; reject unbundled support runtimes.
    allowed={'kernel32.dll','advapi32.dll','bcrypt.dll','shell32.dll','msvcrt.dll','ucrtbase.dll','ntdll.dll','user32.dll'}
    for product in products:
        permitted = allowed | {'vulkan-1.dll'} if product['file'] == 'runtime/device/vulkan.dll' else allowed
        unexpected=[x['dll'] for x in product['imports'] if x['dll'].lower() not in permitted and not x['dll'].lower().startswith(('api-ms-win-','ext-ms-win-'))]
        if unexpected:
            raise RuntimeError('unbundled runtime DLL dependencies: '+repr(unexpected))
    (stage/'README-WINDOWS.md').write_text('''# Windows x64 native acceptance bundle

This x86-64 bundle contains a self-hosted Aether compiler and JXZ. Run the
entry below on Windows to verify this copy with your native toolchain.
Copy the whole directory to a writable local Windows x64 path (NTFS recommended).
Do not copy just the EXEs: the adjacent stdlib and frozen test sources are required.

Prerequisites, installed separately (this bundle downloads nothing):
- 64-bit Windows 10/11, PowerShell 5.1 or newer.
- Python 3.10+ (`python.exe`, no third-party Python packages).
- A native x64 clang executable with its linker, C runtime headers/libraries and
  Windows import libraries already configured. A complete llvm-mingw UCRT x86_64
  toolchain is suitable; bare LLVM without its runtime/SDK is insufficient.
  Use its x86_64-w64-mingw32-clang.exe GNU-style driver, not clang-cl.exe.
  Both C and LLVM IR inputs must link successfully; clang 17+ is recommended.
  The chosen executable must work without extra command-line target flags.
- A writable work drive with at least 1 GiB free. Tests use only their new work
  directory; no administrator privileges, registry services or network are needed.

From PowerShell, substitute your actual installed executable paths:

```powershell
.\\Test-Native.ps1 -Clang 'D:\\Tools\\llvm-mingw\\bin\\x86_64-w64-mingw32-clang.exe' -Python 'C:\\Python312\\python.exe' -WorkDir 'D:\\Aether-native-results'
```

If local execution policy blocks scripts, use a process-scoped invocation after
reviewing the script: `powershell -NoProfile -ExecutionPolicy Bypass -File .\\Test-Native.ps1 ...`.
The entry point verifies every SHA-256, probes the actual compiler/runtime by
building and running an x64 C program, then runs the existing compiler and JXZ
Windows suites serially. It stops at the first failure and preserves logs and
`results.json`. Compiler tests include C/LLVM O0/O2, COFF, source diagnostics,
output preservation, two native self-hosted stages, same-source LLVM fixed point
and LSP. JXZ tests include local dependencies, build/run/test/clean, exit codes,
locking, offline cache integrity and project LSP. Bundles with the CSV suite also
verify streaming statistics through files and redirected standard input. `native_windows_executed` is
recorded only by this Windows-native entry point; a cross-build is not acceptance.

`manifest.json` records the source commit, selected-platform source hashes and PE
imports. `SHA256SUMS` also covers the manifest. These detect accidental corruption,
not authenticity against a party able to replace the whole bundle. Read the
per-module documentation before using platform-specific standard-library APIs;
bundling a module does not establish that its POSIX or GPU APIs run on Windows.

To rebuild on a development host with the repository and existing Aether seed:
`python3 scripts/package_windows.py --revision COMMIT --compiler SEED --zig ZIG --zig-cache CACHE --work-dir WORK --output NEW_PACKAGE`.
The output must be new, and the source snapshot comes only from that committed
revision. No Cargo, downloads, Windows execution or Wine are used by packaging.
''',encoding='utf-8')
    if has_launcher:
        with (stage/'README-WINDOWS.md').open('a', encoding='utf-8') as readme:
            readme.write(r'''
## MCP server

Start `.\aether-mcp.cmd --root "D:\My Project"` from the bundle directory.
Place Python 3.10+ on PATH or set `AETHER_MCP_PYTHON` to your python.exe.
For clients that launch executables directly, choose that python.exe as the
command and pass `-B`, the absolute path to `tools\mcp\aether_mcp.py`,
`--root`, and the project path as separate arguments. The server uses stdio.
''')
    if a.quantum_seed:
        with (stage/'README-WINDOWS.md').open('a', encoding='utf-8') as readme:
            readme.write(r'''
## Quantum simulation

In PowerShell, add the extracted directory to PATH for this session.

```powershell
$env:PATH = "$PWD;$env:PATH"
jxz qisa build .\examples\vqpu\bell_service.aeth bell.aqi
jxz qisa sample --json blocks bell.aqi 4096 731 6 7 1
```

The CPU path needs no GPU driver. On compatible hardware with a Vulkan driver,
run `python tests/package_quantum.py . --device vulkan` for the GPU comparison.

For an Aether program that opens a compute queue, link the bundled loader.
Run these commands from the kit directory with the native Clang path in $Clang.

```powershell
& $Clang -std=c11 -O2 -c .\runtime\compute\loader.c -o loader.obj
.\aethc.exe build .\tests\regressions\compute\runtime.aeth --cc $Clang --backend llvm -O2 --link-object loader.obj -o app.exe
.\app.exe cpu
.\app.exe vulkan (Resolve-Path .\runtime\device\vulkan.dll).Path
```

Pass the absolute path of runtime\device\vulkan.dll to the program. The loader
requires an explicit path. Keep the matching ADK images from this SDK.
''')
            if b'--vulkan-vendor' in (stage/'tests/package_quantum.py').read_bytes():
                readme.write('''
On multi-GPU hosts add `--vulkan-vendor 10de` (NVIDIA) or `--vulkan-vendor 1002`
(AMD) to the comparison command. Use `--vulkan-heap shared` only on supported
integrated devices. Check the returned device name and ID.
''')
    files=[dict(name=f.relative_to(stage).as_posix(), bytes=f.stat().st_size, sha256=sha(f))
           for f in sorted(stage.rglob('*')) if f.is_file()]
    manifest=dict(format='aether-windows-native-bundle-1', version=version, source_commit=commit,
                  target='x86_64-windows-gnu', native_windows_executed=False,
                  status='cross-linked; Windows-native acceptance pending', seed={'sha256':report['seed']['sha256']}, zig=report['zig'],
                  platform_selection={'source/core/host_platform.aeth':'platform_windows.aeth',
                                      'source/jxz/host.aeth':'host_windows.aeth'},
                  products=products, files=files)
    if target_aware:
        manifest['target_adapters']=platform_modules
    else:
        manifest['platform_selection'].update(platform_modules)
    if a.quantum_seed:
        manifest.update(quantum_seed_sha256=sha(a.quantum_seed), observation_devices=['cpu', 'vulkan'])
    (stage/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n')
    checksums=[f"{x['sha256']}  {x['name']}" for x in files]
    checksums.append(sha(stage/'manifest.json')+'  manifest.json')
    (stage/'SHA256SUMS').write_text('\n'.join(checksums)+'\n')
    stage.rename(out)
except BaseException:
    report['status']='package publication failed; unpublished staging retained at '+str(stage)
    save()
    raise
report.update(status='cross-built and packaged; native Windows acceptance pending', output=str(out),
              manifest_sha256=sha(out/'manifest.json'), files=len(files), bytes=sum(x['bytes'] for x in files))
save()
print(json.dumps(dict(output=str(out),source_commit=commit,manifest_sha256=report['manifest_sha256'],results=str(work/'results.json')),indent=2))
