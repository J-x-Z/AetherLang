"""Check both frontends before formatting, lowering, ABI emission and execution."""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import os
from measure import ROOT, build, checksum, sample


def layouts():
    # Compare the aggregate layout against independently selected offsets.
    # None of the one-field wrappers is passed as a scalar through a C API.
    items = ['// 布局 😀', '#[volatile] @no_mangle #[no_mangle] pub fn read_packet()->i32{0}',
             '@simd fn id(x:i32)->i32{x}', '#[simd] fn second(x:i32)->i32{x}',
             '#[no_mangle] static MARK:i32=0;',
             'extern "C" { @pure fn abs(x:i32)->i32; }']
    tests = []
    for i, text in enumerate(('#[repr(C)]', '@repr(C)', '#[repr(packed)]', '@repr(packed)',
                              '@repr((C),)', '#[repr(C,)]', '@repr(transparent)', '#[repr(transparent)]')):
        wrapper = 'transparent' in text
        ty = f'R{i}'
        fields = 'b:u64' if wrapper else 'a:u8,b:u64,c:u16'
        items.append(f'{text} /* layout {i} */ pub struct {ty}{{{fields}}}')
        size, align, b, c = (8, 8, 0, None) if wrapper else (
            (11, 1, 1, 9) if 'packed' in text else (24, 8, 8, 16))
        tests += [f'size_of({ty})!={size}', f'align_of({ty})!={align}', f'offset_of({ty},b)!={b}']
        if not wrapper:
            tests += [f'offset_of({ty},a)!=0', f'offset_of({ty},c)!={c}']
    items += ['fn main()->i32{', *(f'if {test}{{return {i+1};}}' for i, test in enumerate(tests)),
              'return second(id(read_packet()))+MARK;', '}']
    return ('\r\n'.join(items) + '\r\n').encode()


def invalid():
    fn = 'pub fn demo()->i32{1}'
    record = 'pub struct Packet{x:u8}'
    for marker in ('no_mangle(bad)', 'no_mangle()', 'simd(4)', 'volatile(x)', 'naked(1)',
                   'interrupt(0)', 'drop(bad)', 'misspelled', 'repr(C)'):
        for form in (f'#[{marker}]', f'@{marker}'):
            yield f'{form} {fn}'
    for marker in ['#[repr(C)] @repr(C)', '@repr(C) #[repr(packed)]', '#[repr(C,packed)]',
                   '@repr((C,))', '@repr("C")', '@repr()', '#[repr(other)]', '@simd',
                   '#[no_mangle]', '@async_frame', '@drop', '#[volatile]', '@unknown']:
        yield f'{marker} {record}'
    for m in ['simd', 'interrupt', 'naked', 'volatile', 'drop']:
        yield f'@{m} #[{m}] {fn}'
    yield '@repr(transparent) struct Blank{}'
    yield '#[repr(transparent)] struct Pair{x:u8,y:u32}'
    yield '@repr(transparent) union Union{x:u64}'
    yield '@no_mangle const X:i32=1;'
    yield '#[no_mangle(bad)] static X:i32=1;'
    yield '@async fn surprise(){}'
    yield '#![no_std] #![no_std] fn f(){}'
    yield '#![unknown] fn f(){}'
    yield 'extern "C"{@unknown fn foreign();}'
    yield 'extern "C"{@reads static X:i32;}'
    yield 'extern "C"{@pure(bad) fn foreign();}'
    yield 'extern "C"{@drop fn foreign();}'
    yield 'extern "C"{@pure @reads static X:i32;}'
    yield '@repr struct Packet{x:u8}'
    yield '#[repr] pub struct Packet{x:u8}'
    yield '#[repr(C) pub struct Packet{x:u8}'
    yield '@unknown(arg) fn demo(){}'
    yield '@simd async fn demo(){}'
    yield '@no_mangle #[interrupt] static X:i32=0;'
    yield '@drop static X:i32=0;'
    yield '#[naked] static X:i32=0;'
    yield '@volatile static X:i32=0;'
    yield '#![no_main] @volatile'
    yield '#[volatile] pub'
    yield '#![no_main] #![no_main] fn f(){}'
    yield '@simd #![no_main] fn f(){}'
    yield 'fn f(){} #![no_std] fn g(){}'


# Anchor representative misuse to the spelling that needs fixing. Do not
# accept a false agreement where both parsers highlight the declaration.
ANCHORS = {
    '#[repr(C)] pub fn demo()->i32{1}': ('E1000', 'repr'),
    '@repr(C) #[repr(packed)] pub struct Packet{x:u8}': ('E1000', 'repr'),
    '#[repr(other)] pub struct Packet{x:u8}': ('E1000', 'other'),
    '#[no_mangle] pub struct Packet{x:u8}': ('E1000', 'no_mangle'),
    '@drop pub struct Packet{x:u8}': ('E2405', 'drop'),
    '@no_mangle #[interrupt] static X:i32=0;': ('E2202', 'interrupt'),
    '@volatile static X:i32=0;': ('E2202', 'volatile'),
    '#![no_main] @volatile': ('E1000', 'volatile'),
    '#[volatile] pub': ('E1000', 'volatile'),
    'extern "C"{@pure @reads static X:i32;}': ('E1000', 'pure'),
    '#![no_main] #![no_main] fn f(){}': ('E1000', 'no_main'),
}


def run(a):
    out = a.work_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    report = {}
    with tempfile.TemporaryDirectory(dir=out) as temp:
        root = Path(temp)
        os.environ["TMPDIR"] = temp
        original = root / "raw.aeth"
        original.write_bytes(layouts())
        pretty = root / "formatted.aeth"
        cmd = [a.compiler, "fmt"]
        pretty.write_bytes(sample([*cmd, original])[0])
        assert sample([*cmd, pretty])[0] == pretty.read_bytes()
        for text in (original.read_bytes(), pretty.read_bytes()):
            assert text.count(b"\n") == text.count(b"\r\n")
            assert "// 布局 😀".encode() in text
            assert all(f'/* layout {i} */'.encode() in text for i in range(8))
            assert text.count(b'@repr') == 4 and text.count(b'#[repr') == 4
        nm = shutil.which("llvm-nm") or shutil.which("nm")
        assert nm, "nm or llvm-nm is required to check the exported object"
        for kind, compiler in [('native', a.compiler), ('seed', a.seed)]:
            if not compiler:
                continue
            result = report[kind] = dict(sha256=checksum(compiler), rejected=[], builds=[])
            # Under no_main, an explicit export is the portable contract. Check
            # the symbol and the naked attribute, not just parser acceptance.
            entry = root / "entry.aeth"
            entry.write_text('#![no_std]\n#![no_main]\n'
                             '#[naked] @no_mangle pub fn raw_entry(){unsafe{asm!("ret");}}\n')
            ir = root / f'{kind}-entry.ll'
            sample([compiler, "build", entry, "--sysroot", ROOT, "--target", "x86_64-unknown-none",
                    "--backend", "llvm", "-O0", "--emit-llvm", "-o", ir])
            text = ir.read_text()
            definition = re.search(r"(?m)^define void @raw_entry\(\) ([^{\n]+)\{", text)
            assert definition, text
            attrs = definition[1].strip()
            if attrs.startswith('#'):
                group = re.search(r"(?m)^attributes " + re.escape(attrs) + r" = \{([^}]+)\}", text)
                assert group, text
                attrs = group[1]
            assert "naked" in attrs.split(), attrs
            result['entry_ir'] = checksum(ir)
            for src in (original, pretty):
                for backend in ("llvm", "c"):
                    for opt in (["0"] if a.quick else ["0", "2"]):
                        exe = root / f'{kind}-{src.stem}-{backend}-{opt}'
                        info = build(compiler, src, exe, backend, opt)
                        assert not sample([exe])[0]
                        symbols = sample([nm, "-g", exe])[0].decode()
                        assert re.search(r"(?m)\bT _?read_packet$", symbols), symbols
                        result['builds'].append(dict(id=exe.name, build=info))
            source = root / "invalid.aeth"
            prefix = '/* 😀 */ '
            checked = set()
            for i, text in enumerate(invalid()):
                source.write_bytes((prefix+text+'\n').encode())
                p = subprocess.run([compiler, "check", source, "--sysroot", ROOT, "--error-format", "json"],
                                   capture_output=True, timeout=15)
                assert p.returncode == 1 and not p.stdout, (kind, text, p)
                error = json.loads(p.stderr)
                loc = error['location']
                assert 0 <= loc['start'] < loc['end'] <= source.stat().st_size, (kind, text, error)
                if text in ANCHORS:
                    code, token = ANCHORS[text]
                    start = len((prefix+text[:text.rindex(token)]).encode())
                    assert (error["code"], loc["start"], loc["end"]) == (
                        code, start, start+len(token.encode())), (kind, text, error)
                    checked.add(text)
                    if token == "volatile":
                        detail = ("static definitions only accept #[no_mangle], found function attribute"
                                  if code == "E2202" else "expected a function declaration for attribute")
                        assert error["message"] == f"{detail} '{token}'", (kind, text, error)
                result["rejected"].append(dict(text=text, code=error["code"], start=loc["start"], end=loc["end"]))
                if 'no_mangle(' in text:
                    for backend in ('llvm', 'c'):
                        obj = root / f'invalid-{kind}-{backend}-{i}.o'
                        sample([compiler, "build", source, "--sysroot", ROOT, "--backend", backend,
                                "--emit-obj", "-o", obj], accepted=(1,))
                        assert not obj.exists(), (text, obj)
            assert checked == ANCHORS.keys(), ANCHORS.keys()-checked
            print(kind, len(result["builds"]), "layout executables,", len(result["rejected"]), "rejected")
    (out / "declarations.json").write_text(json.dumps(report, indent=2) + "\n")
    if a.seed:
        for native, seed in zip(report["native"]["rejected"], report["seed"]["rejected"], strict=True):
            assert native == seed, (native, seed)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler", required=True, type=Path)
    p.add_argument("--work-dir", required=True, type=Path)
    p.add_argument("--seed", type=Path)
    p.add_argument("--quick", action="store_true")
    run(p.parse_args())
