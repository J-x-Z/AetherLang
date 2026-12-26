#!/usr/bin/env python3
"""Build scripts must export paths usable after subprocesses change directory."""
import os
from pathlib import Path
import subprocess
import tempfile
import sys
from types import SimpleNamespace

root = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory(prefix='aether-build-paths-') as directory:
    work = Path(directory).resolve()
    tools = work / 'bin'
    tools.mkdir()
    stubs = {
        'cargo': '''#!/bin/sh
if [ "$1" = --version ]; then echo cargo-probe; exit 0; fi
printf '%s\\n%s\\n' "$CARGO_TARGET_DIR" "$TMPDIR" > "$AETHER_PATH_PROBE"
exit 42
''',
        'rustc': '#!/bin/sh\necho rustc-probe\n',
        'rustup': '#!/bin/sh\nexit 1\n',
    }
    for name, source in stubs.items():
        tool = tools / name
        tool.write_text(source)
        tool.chmod(0o755)
    for script in ['build', 'test']:
        for custom_tmp in [False, True]:
            output = work / 'environment.txt'
            target = work / f'{script}-{custom_tmp}'
            tmp = work / 'custom-tmp' if custom_tmp else target / 'tmp'
            env = dict(os.environ, PATH=f'{tools}:/usr/bin:/bin',
                       CARGO_TARGET_DIR=os.path.relpath(target, root),
                       AETHER_PATH_PROBE=str(output))
            env.pop('TMPDIR', None)
            if custom_tmp:
                env['TMPDIR'] = os.path.relpath(tmp, root)
            run = subprocess.run(['sh', str(root / 'scripts' / f'{script}.sh'), 'c'],
                                 cwd=root, env=env, capture_output=True, text=True, timeout=10)
            assert run.returncode == 42, (run.returncode, run.stdout, run.stderr)
            assert output.read_text().splitlines() == [str(target), str(tmp)]
            # A child working outside the repository can use both exported paths.
            subprocess.run(['sh', '-c', 'test -d "$1" && touch "$2/child-file"',
                            'probe', str(target), str(tmp)], cwd=work, check=True)
    if sys.version_info >= (3, 11):
        import engineering04
        # No new compiler build. Exercise PATH selection using pre-existing
        # tool paths, even if a different python3 is beside those tools.
        (tools / 'python3').write_text('#!/bin/sh\nexit 42\n')
        (tools / 'python3').chmod(0o755)
        engineering04.ROOT = work
        session = engineering04.Session(SimpleNamespace(
            profile='cpu', out=work/'checks Ω', compiler=tools/'rustc', jxz=tools/'cargo',
            seed=None, seed_backend=None))
        session.prepare()
        verifier = root/'tools/verify/aether-verify'
        subprocess.run([verifier, '--help'], env=session.env, capture_output=True,
                       check=True, timeout=10)
        old = subprocess.run([sys.executable, '-B', '-c',
                              'import runpy,sys; sys.version_info=(3,9); runpy.run_path(sys.argv[1])',
                              verifier], capture_output=True, text=True, timeout=10)
        assert old.returncode and 'Python 3.10' in old.stderr and 'Traceback' not in old.stderr, old

        # Stop at the initial seed invocation. The local SDK launchers are
        # already in place, so check them without rebuilding a compiler.
        sdk = work/'dev kit'
        local = dict(env, AETHC_SEED=str(tools/'cargo'), AETHER_PYTHON=sys.executable)
        setup = subprocess.run(['sh', root/'scripts/build_native_sdk.sh', sdk],
                               cwd=work, env=local, capture_output=True, timeout=10)
        assert setup.returncode == 42, setup
        assert (sdk/'bin/aethc').readlink() == Path('aethc-native')
        subprocess.run([sdk/'bin/aether-verify', '--help'], env=local, cwd=work,
                       check=True, capture_output=True, timeout=10)

    # Simulate both platforms, including an existing fallback, without
    # loading a test dylib or changing the parent process's loader state.
    rust = work / 'rust lib'
    (rust / 'lib').mkdir(parents=True)
    (rust / 'lib/libLLVM.dylib').touch()
    probe = r"""
set -eu
. ./scripts/toolchain.sh
uname() { echo "$TEST_OS"; }
rustc() { test "$1 $2" = "--print sysroot"; echo "$RUST_BASE"; }
cargo() { printf 'during:%s|%s|%s\n' "$DYLD_FALLBACK_LIBRARY_PATH" "$1" "$2"; }
DYLD_FALLBACK_LIBRARY_PATH=existing
aether_cargo test "one argument"
echo "after:$DYLD_FALLBACK_LIBRARY_PATH"
"""
    for platform, expected in [('Darwin', f'existing:{rust}/lib'), ('Linux', 'existing')]:
        result = subprocess.run(['sh', '-c', probe], cwd=root, check=True, timeout=10,
                                env=dict(env, TEST_OS=platform, RUST_BASE=str(rust)),
                                capture_output=True, text=True)
        assert result.stdout.splitlines()[-2:] == [f'during:{expected}|test|one argument',
                                                  'after:existing'], result.stdout
print('PASS: build/test preserve relative output paths across child working directories')
