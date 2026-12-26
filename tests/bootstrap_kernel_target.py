#!/usr/bin/env python3
"""Check the self-hosted x86-64 and AArch64 bare-metal LLVM targets and their C ABIs."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--compiler', type=Path, required=True)
p.add_argument('--work-dir', type=Path, required=True)
p.add_argument('--cc', default=os.environ.get('CC', 'clang'))
p.add_argument('--qemu', action='store_true')
p.add_argument('--arm-qemu', action='store_true')
p.add_argument('--seed', type=Path, help='compare Rust LLVM on both targets')
args = p.parse_args()
compiler = args.compiler.resolve(strict=True)
cc = shutil.which(args.cc)
if not cc:
    p.error('a target-capable Clang is required')
args.work_dir.mkdir(parents=True, exist_ok=True)
work = Path(tempfile.mkdtemp(dir=args.work_dir.resolve(), prefix='kernel-target-'))
target = 'x86_64-unknown-none'
repo = Path(__file__).resolve().parents[1]
abi = repo/'tests/regressions/bootstrap/native_abi'
example = repo/'examples/kernel'
records = []


def run(argv, expected=0):
    result = subprocess.run(list(map(str, argv)), env={**os.environ, 'TMPDIR': str(work)},
                            cwd=work, capture_output=True, text=True, timeout=30)
    records.append(dict(argv=result.args, status=result.returncode, expected=expected, stderr=result.stderr))
    (work/'results.json').write_text(json.dumps(records, indent=2)+'\n', encoding='utf-8')
    assert result.returncode == expected, (result.args, result.stderr, result.stdout)
    return result


def llvm_tool(name):
    full = Path(cc).parent/name
    return str(full) if full.is_file() else shutil.which(name) or name


# Reuse the bidirectional SysV ABI oracle, including register exhaustion,
# mixed int/SSE aggregates, sret, packed-integer argument pieces and varargs.
source = work/'cross.aeth'
source.write_text('#![no_std]\n'+(abi/'values.aeth').read_text(), encoding='utf-8')
flags = ['--target', target, '--backend', 'llvm', '--cc', cc]
run([compiler, 'check', source, *flags])
if args.qemu:
    cflags = [cc, '--target='+target, '-ffreestanding', '-fno-stack-protector', '-mno-red-zone', '-O2']
    entry = work/'entry.c'
    entry.write_text('extern int main(int, char **);\n'
                     'int kernel_main(void *base, unsigned pages){ return pages == 4 ? main(0,0) : 1; }\n')
    for src, name in ((entry, 'entry'), (abi/'oracle.c', 'oracle'), (example/'memory.c', 'memory')):
        run([*cflags, '-c', src, '-o', name+'.o'])
    run([*cflags, '-DAETHER_BOOT_SSE2', '-c', example/'pages_boot.S', '-o', 'boot.o'])

for opt in ('-O0','-O2'):
    ir, obj = (work/('cross'+opt+suffix) for suffix in ('.ll','.o'))
    run([compiler, source, '--target='+target, '--emit-llvm', opt, '--cc', cc, '-o', ir])
    text = ir.read_text()
    assert f'target triple = "{target}"' in text
    assert 'target datalayout = "e-m:e-' in text
    assert 'byval(' in next(line for line in text.splitlines() if line.startswith('declare') and '@spill(' in line)
    protected = set(re.findall(r'^attributes #(\d+) = \{[^}]*\bnoredzone\b', text, re.M))
    for definition in re.findall(r'^define [^\n]+', text, re.M):
        group = re.search(r'#(\d+)\s*\{', definition)
        assert ' noredzone' in definition or group and group[1] in protected, definition
    run([compiler, source, *flags, '--emit-obj', opt, '-o', obj])
    header = obj.read_bytes()[:64]
    assert header[:7] == b'\x7fELF\x02\x01\x01' and header[16:20] == b'\x01\x00\x3e\x00'
    if args.qemu:
        image = work/('abi'+opt+'.bin')
        elf = image.with_suffix('.elf')
        run([llvm_tool('ld.lld'), '-T', repo/'examples/kernel.ld', 'boot.o','entry.o',
             'memory.o','oracle.o', obj, '-o', elf])
        run([llvm_tool('llvm-objcopy'), '-O', 'binary', elf, image])
        run(['qemu-system-x86_64', '-machine', 'pc,accel=tcg', '-m', '32M', '-nodefaults',
             '-display', 'none', '-no-reboot', '-device', 'isa-debug-exit,iobase=0xf4,iosize=4',
             '-kernel', image], expected=33)

arm = 'aarch64-unknown-none'
if args.arm_qemu:
    cflags = [cc, '--target='+arm, '-mstrict-align', '-ffreestanding', '-fno-stack-protector', '-O2']
    entry = work/'entry-arm.c'
    entry.write_text('extern int main(int, char **);\n'
                     'int kernel_main(void *base, unsigned pages){ return pages == 4 ? main(0,0) : 1; }\n')
    for src, name in ((entry,'entry'), (abi/'oracle.c','oracle'), (example/'memory.c','memory'),
                      (example/'virt64_boot.S','boot')):
        run([*cflags, '-c', src, '-o', 'arm-'+name+'.o'])
for opt in ('-O0','-O2'):
    ir, obj = (work/('arm'+opt+suffix) for suffix in ('.ll','.o'))
    options = [compiler, source, '--target='+arm, '--backend', 'llvm', opt, '--cc', cc]
    run([*options, '--emit-llvm', '-o', ir])
    text = ir.read_text()
    assert f'target triple = "{arm}"' in text and 'i8:8:32-i16:16:32' in text
    assert '+strict-align' in text
    assert 'byval(' not in next(line for line in text.splitlines() if line.startswith('declare') and '@spill(' in line)
    run([*options, '--emit-obj', '-o', obj])
    # The staging name is deliberately random, but must never enter STT_FILE.
    other = work/('different-output'+opt+'.o')
    run([*options, '--emit-obj', '-o', other])
    assert obj.read_bytes() == other.read_bytes(), 'non-reproducible AArch64 ELF object'
    header = obj.read_bytes()[:64]
    assert header[:7] == b'\x7fELF\x02\x01\x01' and header[16:20] == b'\x01\x00\xb7\x00'
    if args.arm_qemu:
        elf = obj.with_suffix('.elf')
        run([llvm_tool('ld.lld'), '-T', example/'virt64.ld', 'arm-boot.o', 'arm-entry.o',
             'arm-memory.o', 'arm-oracle.o', obj, '-o', elf])
        serial = run(['qemu-system-aarch64', '-machine', 'virt,accel=tcg', '-cpu', 'cortex-a72',
                      '-m', '64M', '-nodefaults', '-display', 'none', '-no-reboot',
                      '-serial', 'stdio', '-kernel', elf])
        assert serial.stdout.strip() == 'A64 00000000', serial.stdout

if args.seed:
    # Use the same C oracle and startup objects to catch frontend and native
    # lowering disagreements. The kernel links with no host libraries.
    for triple, machine in [(target, 62), (arm, 183)]:
        for opt in ('-O0','-O2'):
            obj = work/f'seed-{triple}{opt}.o'
            ir = obj.with_suffix('.ll')
            flags_seed = [args.seed.resolve(), source, '--target', triple, '--backend','llvm',opt]
            run([*flags_seed,'--emit-llvm','-o',ir])
            assert ('+strict-align' if triple == arm else 'noredzone') in ir.read_text()
            run([*flags_seed,'--emit-obj','-o',obj])
            assert obj.read_bytes()[16:20] == bytes((1,0,machine,0))
            elf = obj.with_suffix('.elf')
            if triple == arm and args.arm_qemu:
                run([llvm_tool('ld.lld'), '-T', example/'virt64.ld', 'arm-boot.o', 'arm-entry.o',
                     'arm-memory.o', 'arm-oracle.o', obj, '-o', elf])
                check = run(['qemu-system-aarch64', '-machine', 'virt,accel=tcg', '-cpu', 'cortex-a72',
                             '-m', '64M', '-nodefaults', '-display','none','-no-reboot',
                             '-serial','stdio','-kernel',elf])
                assert check.stdout.strip() == 'A64 00000000', check.stdout
            if triple == target and args.qemu:
                image = obj.with_suffix('.bin')
                run([llvm_tool('ld.lld'), '-T', repo/'examples/kernel.ld', 'boot.o','entry.o',
                     'memory.o','oracle.o',obj,'-o',elf])
                run([llvm_tool('llvm-objcopy'),'-O','binary',elf,image])
                run(['qemu-system-x86_64','-machine','pc,accel=tcg','-m','32M','-nodefaults',
                     '-display','none','-no-reboot','-device','isa-debug-exit,iobase=0xf4,iosize=4',
                     '-kernel',image], expected=33)

# Run a naked return, tied register operands and the x86-only library against
# emulated devices. No host executable is produced and no host port is used.
if args.qemu:
    guest=work/'assembly.aeth'
    arithmetic=(repo/'examples/asm_test.aeth').read_text().replace('fn main()', 'fn arithmetic()')
    guest.write_text('#![no_std]\nuse x86io::*;\n'+arithmetic+'''
@naked fn leaf(){unsafe{asm!("ret");}}
fn main()->i32{
    leaf();
    if arithmetic()!=0{return 1;}
    port_out_u8(233,65);
    if port_in_u8(233)!=(233 as u8){return 2;}
    return 0;
}
''')
    for owner,driver in [('native',compiler)]+([('seed',args.seed.resolve())] if args.seed else []):
        for level in (0,2):
            obj=work/f'assembly-{owner}-O{level}.o'
            run([driver,guest,*flags,'--sysroot',repo,'--emit-obj',f'-O{level}','-o',obj])
            elf=obj.with_suffix('.elf')
            image=obj.with_suffix('.bin')
            run([llvm_tool('ld.lld'),'-T',repo/'examples/kernel.ld','boot.o','entry.o','memory.o',obj,'-o',elf])
            run([llvm_tool('llvm-objcopy'),'-O','binary',elf,image])
            observed=run(['qemu-system-x86_64','-machine','pc,accel=tcg','-m','32M','-nodefaults',
                       '-display','none','-no-reboot','-debugcon','stdio','-device',
                       'isa-debug-exit,iobase=0xf4,iosize=4','-kernel',image],expected=33)
            assert observed.stdout=='A',observed.stdout
            records[-1]['debugcon']=observed.stdout

# Every rejection preserves the output that existed before the command.
old = work/'preserved'
old.write_bytes(b'previous')
small = work/'small.aeth'
for contents, extra, diagnostic in (
    ('fn main()->i32{ return 0; }', [*flags,'--emit-obj'], 'no_std'),
    ('#![no_std] fn main()->i32{ return __errno_get(); }', [*flags,'--emit-llvm'], 'errno'),
    ('#![no_std] fn main()->i32{ return 0; }', ['--target','aarch64_be-unknown-none','--emit-llvm'], 'supported cross target'),
    ('#![no_std] fn main()->i32{ return __errno_get(); }', ['--target',arm,'--emit-llvm'], 'errno'),
    ('#![no_std] @interrupt fn bad(x:*u64) {}', ['--target',arm,'--emit-llvm'], 'x86_64-unknown-none'),
    ('#![no_std] fn main()->i32{ return 0; }', [*flags,'--target',arm,'--emit-obj'], 'duplicate'),
    ('#![no_std] fn main()->i32{ return 0; }', [*flags], '--emit-obj'),
    ('#![no_std] fn main()->i32{ return 0; }', ['--target',target,'--emit-c'], 'LLVM'),
    ('#![no_std] fn main()->i32{ return 0; }', [*flags,'--target',target,'--emit-obj'], 'duplicate'),
):
    small.write_text(contents)
    failed = run([compiler, small, *extra, '-o', old], expected=1)
    assert diagnostic in failed.stderr and old.read_bytes() == b'previous'
# Wrap the actual assembler, deliberately returning an ELF64 object of a
# different architecture. A successful tool exit must not publish that file.
if os.name == 'posix':
    import shlex
    wrong = work/'wrong-target-cc'
    wrong.write_text('#!/bin/sh\nexec '+shlex.quote(cc)+' "$@" --target=aarch64-unknown-none\n')
    wrong.chmod(0o755)
    failed = run([compiler, small, '--target', target, '--emit-obj', '--cc', wrong,
                  '-o', old], expected=1)
    assert 'invalid native output' in failed.stderr and old.read_bytes() == b'previous'
    # Clang also succeeds while writing assembly IR for the overridden target.
    failed = run([compiler, small, '--target', target, '-O2', '--emit-llvm', '--cc', wrong,
                  '-o', old], expected=1)
    assert 'wrong or missing bare-metal target triple or data layout' in failed.stderr
    assert old.read_bytes() == b'previous'
    # Keep the requested triple but model a tool returning a different pointer layout.
    altered = work/'wrong-layout-cc'
    module = 'target datalayout = "e-p:32:32"\ntarget triple = "x86_64-unknown-none"\n'
    altered.write_text('#!/usr/bin/env python3\nimport pathlib, sys\n'
                       + f'pathlib.Path(sys.argv[sys.argv.index("-o")+1]).write_text({module!r})\n')
    altered.chmod(0o755)
    failed = run([compiler, small, '--target', target, '-O2', '--emit-llvm', '--cc', altered,
                  '-o', old], expected=1)
    assert 'wrong or missing bare-metal target triple or data layout' in failed.stderr
    assert old.read_bytes() == b'previous' and not list(work.glob('preserved.tmp.*'))
print(f'{len(records)} checks passed; {work}/results.json')
