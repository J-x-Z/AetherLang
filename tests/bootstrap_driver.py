#!/usr/bin/env python3
"""Exercise native artifact publication and JXZ with an Aether-built compiler."""
import argparse
import hashlib
import json
import os
import platform
from pathlib import Path
import shutil
import subprocess
import tempfile

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--compiler', required=True, type=Path)
parser.add_argument('--work-dir', required=True, type=Path)
parser.add_argument('--jxz', type=Path)
parser.add_argument('--cc', default='clang')
options = parser.parse_args()
compiler = options.compiler.resolve()
cc = shutil.which(options.cc)
if not cc:
    parser.error('host C/LLVM compiler unavailable')
root = Path(__file__).resolve().parents[1]
work = options.work_dir.resolve()
work.mkdir(parents=True, exist_ok=True)
case = Path(tempfile.mkdtemp(prefix='core driver Ω ', dir=work))
env = {**os.environ, 'CC': cc, 'TMPDIR': str(case)}
records = []
def run(label, args, status=0, **kwargs):
    args = list(map(str, args))
    process = subprocess.run(args, cwd=kwargs.pop('cwd', case), env=kwargs.pop('env', env), timeout=150,
                             text=True, capture_output=True, **kwargs)
    records.append(dict(label=label, args=args, exit=process.returncode,
                        stdout=process.stdout, stderr=process.stderr))
    (work/'results.json').write_text(json.dumps(dict(
        compiler_sha256=hashlib.sha256(compiler.read_bytes()).hexdigest(), checks=records), indent=2))
    assert process.returncode == status, (label, status, process.returncode, process.stdout, process.stderr)
    return process

module = case/'external package'/'entry.aeth'
module.parent.mkdir()
module.write_text('pub fn value()->i32 { return 9; }')
src = case/'-entry Ω.aeth'
src.write_text('use package::value;extern "C" {fn offset(x:i32)->i32;}'
               'fn main()->i32{return offset(value());}')
foreign = case/'native.c'
foreign.write_text('int offset(int x) {return 3*x+4;}')
obj = case/'@native file.o'
run('independent native object', [cc, '-c', foreign, '-o', obj])
mapping = ['--module', 'package='+str(module)]


def wrong_machine(data):
    image=bytearray(data)
    if image[:4]==b'\x7fELF':
        assert image[18] in (62,183)
        image[18]=62 if image[18]==183 else 183
    else:
        assert image[:4]==b'\xcf\xfa\xed\xfe' and image[4] in (7,12)
        image[4]=12 if image[4]==7 else 7
    return image

# Simulate an accidentally configured cross tool. A successful exit and a
# non-empty -o are insufficient both for -c and for final publication.
other=case/'wrong tool'
other.write_text("""#!/bin/sh
set -eu
while [ "$1" != "-o" ]; do shift; done
cp "$IMAGE" "$2"
chmod +x "$2"
""")
other.chmod(0o755)
fixture=case/'mistargeted output'


def repeat_link(backend, strip):
    """The private stage path must never be part of the final image identity."""
    name = 'program'
    options = [compiler, 'build', '--backend', backend, '-O2', *mapping, '--link-object', obj.name,
               *(['--strip'] if strip else []), '-o', name, '--', src.name]
    label = backend + ('/strip' if strip else '/regular')
    run(label+'/baseline link', options)
    baseline = (case/name).read_bytes()
    # Both children target the same path. Each one needs a separate directory.
    children = [subprocess.Popen(list(map(str, options)), cwd=case, env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
    for child in children:
        out, err = child.communicate(timeout=150)
        assert child.returncode == 0, (out, err)
    assert (case/name).read_bytes() == baseline, label
    assert not list(case.glob('*.tmp.*'))
    run(label+'/execute after concurrent links', [case/name], 31)
    if platform.system() == 'Darwin' and platform.machine() == 'arm64':
        run(label+'/valid ad hoc signature', ['codesign','--verify','--strict',case/name])
        info = run(label+'/stable identifier', ['codesign','-dvv',case/name])
        assert 'Identifier='+name in info.stderr.splitlines(), info.stderr


for backend in ('llvm', 'c'):
    if platform.system() in ('Darwin', 'Linux'):
        repeat_link(backend, False)
        repeat_link(backend, True)
    run(backend+'/check', [compiler,'check','--backend',backend,*mapping,'--',src.name])
    executable = case/('@program '+backend)
    run(backend+'/build with native object', [compiler,'build','--backend',backend,'-O','2',*mapping,
        '--link-object',obj.name,'-o',executable.name,'--',src.name])
    run(backend+'/execute', [executable],31)
    product = case/(backend+'.o')
    run(backend+'/emit object', [compiler,'--emit-obj','--backend',backend,'-O0',*mapping,
                                  '-o',product,'--',src.name])
    run(backend+'/independent link', [cc,product,obj,'-lm','-o',executable])
    run(backend+'/independent execution',[executable],31)
    # The native compiler previously required a separate emit/cc script.
    service = case/('accumulator-'+backend)
    run(backend+'/existing service', [compiler,'build',root/'examples/upgrade/accumulator.aeth',
        '--sysroot',root,'--backend',backend,'-O2','-o',service])
    journal=case/('journal-'+backend)
    child=run(backend+'/service event loop', [service,journal],input='add 4\nget\nquit\n')
    assert child.stdout=='READY\nOK 4\nVALUE 4 1\nBYE 4 1\n' and journal.read_bytes()==b'add 4\n', child
    old=executable.read_bytes()
    for which,tool in [('missing',case/'missing cc'),('unsuccessful',shutil.which('false')),
                       ('empty output',shutil.which('true'))]:
        run(backend+'/'+which, [compiler,'build',*mapping,'--link-object',obj,'-o',executable,
                                '--backend',backend,'--',src.name],
            1,env={**env,'CC':str(tool)})
        assert executable.read_bytes()==old and not list(case.glob('*.tmp.*'))
    saved=product.read_bytes()
    run(backend+'/empty object rejected', [compiler, '--emit-obj','--backend',backend,*mapping,
        '-o',product,'--',src.name],1,env={**env,'CC':str(shutil.which('true'))})
    assert product.read_bytes()==saved
    for disposition, output, original, flags in [
            ("object",product,saved,["--emit-obj"]), ("program",executable,old,["build"])]:
        for reason,bad in [("wrong CPU",wrong_machine(original)),("truncated tables",original[:64])]:
            fixture.write_bytes(bad)
            process=run(f"{backend}/{disposition} {reason}", [compiler,*flags,*mapping,
                "--backend",backend,"-o",output,"--",src.name],1,
                env={**env,"CC":str(other),"IMAGE":str(fixture)})
            assert 'invalid native output' in process.stderr
            assert output.read_bytes()==original and not list(case.glob("*.tmp.*"))
    # Never open the generated unit at the requested output path.
    for name in ('unit.c', '_unit.ll'):
        run(backend+'/source basename collision', [compiler, 'build', *mapping, '--backend', backend,
            '--link-object', obj.name, '-o', name, '--', src.name])
        run(backend+'/collision executable', [case/name], 31)
    assert not list(case.glob('*.tmp.*'))
# Link a deterministic POSIX wait implementation into one compiler generation.
# Two consecutive interruptions must keep waiting for exactly the original pid.
wait_source = case/'wait.c'
wait_source.write_text("""#include <sys/wait.h>
#include <errno.h>
pid_t waitpid(pid_t pid, int *status, int flags) {
    static unsigned attempts;
    if (flags || pid <= 0) { errno = EINVAL; return -1; }
    if (attempts++ < 2) { errno = EINTR; return -1; }
    return wait4(pid, status, 0, 0);
}
""")
wait_obj = case/'wait.o'
generation = case/'interrupted-driver'
run('compile interrupted wait implementation',[cc,'-c',wait_source,'-o',wait_obj])
run('link interrupted compiler generation',[compiler,'build',root/'src_aether/core/main.aeth',
    '--sysroot',root,'--backend','llvm','--link-object',wait_obj,'-o',generation])
simple = case/'wait-main.aeth'
simple.write_text('fn main()->i32{return 23;}')
wait_result = case/'wait-result'
run('build after two interruptions',[generation,'build',simple,'-o',wait_result])
run('child result after two interruptions',[wait_result],23)
foreign_aggregate=case/'aggregate.aeth'
foreign_aggregate.write_text('struct P{x:i64} extern "C"{fn consume(p:P)->i32;} fn main()->i32{return 0;}')
for target_backend in ('c','llvm'):
    run(target_backend+'/foreign aggregate check',[compiler,'check',foreign_aggregate,'--backend',target_backend])
    run(target_backend+'/foreign aggregate build',[compiler,'build',foreign_aggregate,'--backend',target_backend,'-o',case/('foreign-'+target_backend)])
modules = case/'module declarations'
modules.mkdir()
(modules/'part.aeth').write_text('pub fn number()->i32{17}')
nested = modules/'nested.aeth'
nested.write_text('use top::inner::number as declared;mod top{pub mod inner{pub fn number()->i32{3}}}'
                  'mod part;fn main()->i32{part::number()+declared()+top::inner::number()}')
for backend in ('llvm','c'):
    binary = case/('nested-'+backend)
    run(backend+'/nested external and inline modules',[compiler,'build',nested,'--backend',backend,'-o',binary])
    run(backend+'/module declaration execution',[binary],23)
hidden=modules/'hidden.aeth'
hidden.write_text('mod top{mod inner{pub fn number()->i32{3}}}fn main()->i32{top::inner::number()}')
run('private nested namespace',[compiler,'check',hidden],1)
missing=case/'missing native object Ω.o'
failure=run('missing link input includes path',[compiler,'build',nested,'--link-object',missing,'-o',case/'missing'],1)
assert str(missing) in failure.stdout+failure.stderr
run('duplicate binding', [compiler,'check',*mapping,*mapping,'--',src.name],1)
run('invalid binding', [compiler,'check','--module','fn='+str(module),'--',src.name],1)
run('exact binding does not expose sibling roots', [compiler,'check','--module','unrelated='+str(module),'--',src.name],1)
run('disallow object overwrite', [compiler,'build',*mapping,'--link-object',obj,'-o',obj,'--',src.name],1)
run('disallow imported source overwrite', [compiler,'build',*mapping,'-o',module,'--',src.name],1)
conflict = case/'package'
conflict.mkdir()
(conflict/'mod.aeth').write_text('pub fn value()->i32 { return 7; }')
run('reject local conflict', [compiler,'check',*mapping,'--',src.name],1)
assert not list(case.glob('*.tmp.*'))
if options.jxz:
    project = case/'project'
    lib = project/'dependency Ω'
    (project/'src').mkdir(parents=True)
    (lib/'src').mkdir(parents=True)
    (project/'tests').mkdir()
    (lib/'Jxz.toml').write_text("[package]\nname='mathlib'\nversion='0.1.0'\n")
    (lib/'src/lib.aeth').write_text('pub fn value()->i32 {return 17;}')
    (project/'Jxz.toml').write_text("[package]\nname='driverproject'\nversion='0.1.0'\n"
                                    "[dependencies]\nmathlib={path='dependency Ω'}\n")
    (project/'src/main.aeth').write_text('use mathlib::value;fn main()->i32{return value()+3;}')
    (project/'tests/test_value.aeth').write_text('use mathlib::value;fn main()->i32{if value()==17{return 0;}return 1;}')
    for backend in ('c','llvm'):
        command = [options.jxz.resolve()]
        settings = {**env,'AETHC':str(compiler),'AETHER_BACKEND':backend}
        for argv,status in [(['build'],0),(['run'],20),(['test'],0),(['clean'],0)]:
            run('JXZ/'+backend+'/'+argv[0],command+argv,status,cwd=project,env=settings)
    run('no dependencies leaked into the caller directory', [compiler,'check',root/'examples/upgrade/accumulator.aeth','--sysroot',root])
print(f'{len(records)} native Core driver checks passed')
