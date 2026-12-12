#!/usr/bin/env python3
"""Execute child lifecycle checks natively or cross-link and inspect the Windows fixtures."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


root = Path(__file__).resolve().parents[1]
fixtures = root / 'tests/regressions/process'
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--compiler', type=Path, required=True)
parser.add_argument('--work-dir', type=Path, required=True)
parser.add_argument('--cc', type=Path)
parser.add_argument('--sysroot', type=Path, default=root)
parser.add_argument('--backends', nargs='+', choices=['c', 'llvm'], default=['c', 'llvm'])
parser.add_argument('--levels', nargs='+', choices=['0', '2'], default=['0', '2'])
parser.add_argument('--windows-cross', action='store_true', help='cross-link with Zig, without running a PE')
parser.add_argument('--zig', default='zig')
args = parser.parse_args()
work = args.work_dir.resolve()
work.mkdir(parents=True, exist_ok=True)
windows = os.name == 'nt' or args.windows_cross
env = dict(os.environ, TMPDIR=str(work), TMP=str(work), TEMP=str(work))
if args.windows_cross:
    sys.path.insert(0, str(root / 'scripts'))
    from windows_support import inspect_pe
    env.setdefault('ZIG_GLOBAL_CACHE_DIR', str(work / 'zig-global'))
    env['ZIG_LOCAL_CACHE_DIR'] = str(work / 'zig-local')


def run(command):
    result = subprocess.run(list(map(str, command)), cwd=work, env=env,
                            capture_output=True, text=True, timeout=90)
    if result.returncode:
        raise SystemExit(f'{result.args} exited {result.returncode}\n{result.stdout}\n{result.stderr}')


records = []
with tempfile.TemporaryDirectory(prefix='child test ', dir=work) as temp:
    source = Path(temp) / 'lifecycle.aeth'
    shutil.copyfile(fixtures / source.name, source)
    helper = 'lifecycle_windows.aeth' if windows else 'lifecycle_os.aeth'
    shutil.copyfile(fixtures / helper, source.with_name('lifecycle_os.aeth'))
    if not windows:
        # Force exactly one interruption so the test does not depend on signal timing.
        probe = Path(temp) / 'interrupted.aeth'
        probe.write_text("""use process::{Child, child_signal, child_wait_for, PROCESS_ARGUMENT};
use result::Result;
use option::Option;
fn main()->i32 {
    match child_signal(0 as *Child, 0) {
        Result::Err(e)=>{if e.stage!=PROCESS_ARGUMENT{return 1;}},
        _=>{return 2;},
    }
    let mut c:Child=Child{pid:42,reaped:false,status:0};
    match child_wait_for(&mut c as *Child, 0) {
        Result::Ok(Option::None)=>0,
        _=>3,
    }
}
""")
        shim = Path(temp) / 'interrupted.c'
        shim.write_text("""#include <errno.h>
#include <sys/wait.h>
pid_t waitpid(pid_t pid, int *status, int options) {
    static int calls;
    if (pid != 42 || options != WNOHANG || ++calls > 2) { errno = EINVAL; return -1; }
    if (calls == 1) { errno = EINTR; return -1; }
    return 0;
}
""")
    for backend in args.backends:
        if not windows:
            obj = Path(temp) / 'interrupted.o'
            exe = Path(temp) / 'interrupted'
            run([args.compiler.resolve(), 'build', probe, '--backend', backend, '-O2',
                 '--sysroot', args.sysroot.resolve(), '--emit-obj', '-o', obj])
            run([args.cc or os.environ.get('CC', 'clang'), shim, obj, '-lm', '-o', exe])
            run([exe])
            records.append(dict(case='waitpid-EINTR', backend=backend, executed=True))
        for level in args.levels:
            name = f'child lifecycle-{backend}-O{level}'
            output = work / (name + '.exe' if windows else name)
            build = [args.compiler.resolve(), 'build', source, '--backend', backend,
                     f'-O{level}', '--sysroot', args.sysroot.resolve()]
            if args.windows_cross:
                build.extend(['--target', 'x86_64-windows-gnu'])
                unit = Path(temp) / ('child.obj' if backend == 'llvm' else 'child.c')
                run([*build, '--emit-obj' if backend == 'llvm' else '--emit-c', '-o', unit])
                run([args.zig, 'cc', '-target', 'x86_64-windows-gnu', f'-O{level}', unit, '-o', output])
                record = inspect_pe(output, {'CreateProcessW', 'WaitForSingleObject', 'TerminateProcess',
                                             'GetExitCodeProcess', 'CloseHandle', 'GetProcessHandleCount'})
                record['executed'] = False
            else:
                if args.cc:
                    build.extend(['--cc', args.cc.resolve()])
                run([*build, '-o', output])
                run([output])
                record = dict(file=str(output), executed=True)
            records.append(record)
            (work / 'results.json').write_text(json.dumps(records, indent=2) + '\n', encoding='utf-8')
            print(f'PASS {name} ({"native" if record["executed"] else "cross-link and PE imports"})')
