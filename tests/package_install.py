#!/usr/bin/env python3
"""Exercise verified, interruptible side-by-side package installation."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import signal
import subprocess
import sys
import tempfile

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--work-dir', type=Path, required=True)
args = p.parse_args()
root = Path(__file__).resolve().parents[1]
args.work_dir.mkdir(parents=True, exist_ok=True)
work = Path(tempfile.mkdtemp(dir=args.work_dir.resolve()))
prefix = work / 'prefix Ω'
records = []
optional_tools = ('aethc-c', 'aethc-core', 'aethc-native', 'jxz-c', 'jxz-native', 'jxz-native-c',
                  'devicec', 'aether-device', 'qisac', 'vqrun', 'vqsample', 'vqobserve', 'qresume',
                  'aq-broker', 'aqprobe', 'aether-qplugins', 'aether-qplugins-sdk', 'aether-equiv',
                  'aether-schedule', 'aether-verify', 'aether04', 'aether-cc', 'aether-ir', 'aether-graphics',
                  'llvm/bin/opt', 'llvm/bin/clang', 'llvm/bin/llvm-dis',
                  'graphics/bin/aether-graphics', 'graphics/bin/devicec',
                  'systems/bin/aether-vdevice', 'systems/bin/aether-protocol', 'systems/bin/aether-profile',
                  'systems/bin/aether-blocks', 'systems/bin/aether-dx', 'surface/bin/aether-protocol',
                  'surface/bin/aether-input', 'surface/bin/aether-transport', 'composite/bin/aether-codegen',
                  'composite/bin/aether-opt', 'composite/bin/aethc-native', 'composite/bin/aether-ir',
                  'composite/bin/aether-cc', 'composite/bin/llvm-select.sh')

def package(version, tools=None):
    base = work / version
    (base / 'stdlib').mkdir(parents=True)
    artifacts = []
    for name in tools or ('aethc', 'jxz', *optional_tools):
        path = base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if name == 'aether04':
            shutil.copy2(root/'scripts/aether04', path)
        elif name == 'jxz-native':
            path.write_text('#!/bin/sh\n'
                'if [ "${1-}" = probe ]; then\n'
                '  printf "%s\\n" "${AETHC-unset}" "${AETHER_PATH-unset}" "${AETHER_DEVICEC-unset}" '
                '"${WEB_COMPILER-unset}" "${AETHER_BACKEND-unset}" "$(command -v aethc-native)" "$(command -v aether-dx)"\n'
                f'else echo {version}\nfi\n')
        elif name == 'systems/bin/aether-protocol':
            path.write_text(f'#!/bin/sh\necho systems-{version}\n')
        else:
            path.write_text(f'#!/bin/sh\necho {version}\n')
        path.chmod(0o755)
        artifacts.append(dict(name=name, sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    if tools is None:
        for sdk in ('systems', 'graphics', 'surface', 'composite'):
            name = sdk + '/sdk.json'
            (base/name).write_text('{}')
            artifacts.append(dict(name=name, sha256=hashlib.sha256(b'{}').hexdigest()))
        for name in ('tools/mcp/aether_mcp.py', 'tools/mcp/queries.py'):
            dest = base / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / name, dest)
            artifacts.append(dict(name=name, sha256=hashlib.sha256(dest.read_bytes()).hexdigest()))
    module = base / 'stdlib/vec.aeth'
    module.write_text(version)
    manifest = dict(release_id=version, platform=dict(system=platform.system(), machine=platform.machine()),
                    artifacts=artifacts, stdlib=dict(files={'stdlib/vec.aeth': hashlib.sha256(module.read_bytes()).hexdigest()}))
    (base / 'manifest.json').write_text(json.dumps(manifest))
    return base

def invoke(label, base, expected=0, env=None, dest=prefix, extra=()):
    r = subprocess.run([root / 'install.sh', '--package', base, '--prefix', dest, *extra],
                       capture_output=True, text=True, env=env, timeout=20)
    records.append(dict(label=label, exit=r.returncode, stderr=r.stderr))
    assert r.returncode == expected, (label, r.stderr)

def check(version):
    assert subprocess.check_output([prefix / 'bin/aethc'], text=True).strip() == version
    assert subprocess.check_output([prefix / 'bin/jxz'], text=True).strip() == version
    assert (prefix / 'bin/stdlib/vec.aeth').read_text() == version
    if (prefix/'bin/aether04').exists():
        selector = work/'select kit'
        if not selector.is_symlink():
            selector.symlink_to('prefix Ω/bin/aether04')
        assert Path(subprocess.check_output([selector, '--bin'], text=True).strip()) == (prefix/'bin').resolve()
        assert subprocess.check_output([selector, 'aether-graphics'], text=True).strip() == version
        for sdk in ('graphics', 'systems', 'surface', 'composite'):
            path = subprocess.check_output([selector, '--' + sdk + '-sdk'], text=True).strip()
            assert Path(path) == (prefix/'bin'/sdk).resolve()
        for tool in ('aether-vdevice','aether-protocol','aether-input','aether-transport','aether-opt','aether-codegen'):
            assert subprocess.check_output([selector, tool], text=True).strip() == version
        assert subprocess.run([selector, 'systems/bin/aether-dx'], capture_output=True).returncode == 2

one, two = package('one'), package('two')
legacy = package('legacy-systems', ('aethc','jxz','aether04','systems/bin/aether-protocol'))
invoke('legacy-protocol', legacy, dest=work/'systems only')
old = work/'systems only/bin/aether04'
assert subprocess.check_output([old,'aether-protocol'],text=True).strip() == 'systems-legacy-systems'
assert subprocess.run([old,'--surface-sdk'],capture_output=True).returncode == 1
assert subprocess.run([old,'aether-input'],capture_output=True).returncode == 127
assert subprocess.run([old,'--composite-sdk'],capture_output=True).returncode == 1
assert subprocess.run([old,'aether-opt'],capture_output=True).returncode == 127
incomplete = package('incomplete-composite')
receipt = incomplete/'manifest.json'
receipt.write_text(json.dumps(dict(json.loads(receipt.read_bytes()), composite={"abi":1})))
invoke('incomplete-composite', incomplete, 1)
invoke('install', one, extra=['--manifest-sha256', hashlib.sha256((one/'manifest.json').read_bytes()).hexdigest()])
check('one')
selector = work/'select kit'
assert Path(subprocess.check_output([selector,'--prefix'],text=True).strip()) == prefix.resolve()
stale = dict(os.environ, AETHC='old', AETHER_PATH='old-stdlib', AETHER_DEVICEC='old-devicec',
             WEB_COMPILER='old-web', AETHER_BACKEND='c', CC='clang')
for key in ('AETHER_LLVM_PREFIX','AETHER_LLVM_VERSION','AETHER_LLVM_CPU'):
    stale.pop(key,None)
for args_,expected in [([],['unset']*4), (['--inherit-tools'],['old','old-stdlib','old-devicec','old-web'])]:
    got = subprocess.check_output([selector,*args_,'jxz-native','probe'],text=True,env=stale).splitlines()
    assert got[:5] == [*expected,'c']
    assert [Path(v) for v in got[5:]] == [(prefix/'bin'/v).resolve() for v in ('aethc-native','systems/bin/aether-dx')]
    records.append(dict(label='external-paths-'+('inherit' if args_ else 'isolate'),exit=0))
for name in optional_tools:
    (two/name).chmod(0o644)
    invoke('non-executable-package-'+name, two, 1)
    check('one')
    (two/name).chmod(0o755)
invoke('mismatched-receipt', two, 1, extra=['--manifest-sha256', '0'*64])
check('one')
(two/'stdlib/vec.aeth').write_text('damaged')
invoke('damaged-payload', two, 1)
check('one')
(two/'stdlib/vec.aeth').write_text('two')
hook = work / 'fault'
hook.mkdir()
(hook / 'sitecustomize.py').write_text(
    'import os, signal\noriginal=os.replace\n'
    'def replace(a,b):\n if str(b).endswith("/bin"): os.kill(os.getpid(), signal.SIGKILL)\n return original(a,b)\n'
    'os.replace=replace\n')
invoke('killed-before-activation', two, -signal.SIGKILL, {**os.environ, 'PYTHONPATH': str(hook)})
check('one')
invoke('recover-and-upgrade', two)
check('two')
# Run the installed adapter with no PATH tools and a fresh writable project.
# The manifest project exercises discovery of both packaged executables.
project = work / 'sample project'
project.mkdir()
(project / 'Jxz.toml').write_text('[package]\nname = "sample"\n')
messages = [
    dict(id=1, method='initialize', params=dict(protocolVersion='2025-11-25', capabilities={},
         clientInfo=dict(name='package-test', version='1'))),
    dict(method='notifications/initialized'),
    dict(id=2, method='tools/call', params=dict(name='aether_check', arguments={})),
]
wire = ''.join(json.dumps({'jsonrpc':'2.0', **msg})+'\n' for msg in messages)
adapter = prefix / 'bin/tools/mcp/aether_mcp.py'
r = subprocess.run([sys.executable, adapter, '--root', project], input=wire, capture_output=True,
                   text=True, timeout=10, env={**os.environ, 'PATH': ''})
assert r.returncode == 0, r.stderr
response = json.loads(r.stdout.splitlines()[1])['result']
assert not response['isError'] and response['structuredContent']['compiler'] == 'two', response
assert not (adapter.parent / '__pycache__').exists()
records.append(dict(label='installed-mcp-both-bundled-drivers', exit=r.returncode))
invoke('idempotent', two)
check('two')
installed = (prefix / 'bin/aethc').resolve()
installed.chmod(0o644)
invoke('damaged-installed-mode', two, 1)
installed.chmod(0o755)
for name in optional_tools:
    tool = (prefix/'bin'/name).resolve()
    tool.chmod(0o644)
    invoke('non-executable-installed-'+name, two, 1)
    tool.chmod(0o755)
invoke('roll-back-to-verified-version', one)
check('one')
foreign = work / 'unmanaged'
(foreign/'bin').mkdir(parents=True)
(foreign/'bin/user-data').write_bytes(b'keep')
invoke('preserve-existing-bin', two, 1, dest=foreign)
assert (foreign/'bin/user-data').read_bytes() == b'keep'
legacy = package('legacy', tools=('aethc', 'jxz'))
legacy_prefix = work / 'legacy prefix'
invoke('legacy-two-tool-package', legacy, dest=legacy_prefix)
assert subprocess.check_output([legacy_prefix/'bin/aethc'], text=True).strip() == 'legacy'
(args.work_dir / 'results.json').write_text(json.dumps(records, indent=2)+'\n')
print(f'{len(records)} package installation and rollback scenarios passed')
