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
            for i, text in enumerate(invalid()):
                source.write_text('/* 😀 */ '+text+'\n')
                p = subprocess.run([compiler, "check", source, "--sysroot", ROOT, "--error-format", "json"],
                                   capture_output=True, timeout=15)
                assert p.returncode == 1 and not p.stdout, (kind, text, p)
                error = json.loads(p.stderr)
                loc = error['location']
                assert 0 <= loc['start'] < loc['end'] <= source.stat().st_size, (kind, text, error)
                result["rejected"].append(dict(text=text, code=error["code"], start=loc["start"]))
                if 'no_mangle(' in text:
                    for backend in ('llvm', 'c'):
                        obj = root / f'invalid-{kind}-{backend}-{i}.o'
                        sample([compiler, "build", source, "--sysroot", ROOT, "--backend", backend,
                                "--emit-obj", "-o", obj], accepted=(1,))
                        assert not obj.exists(), (text, obj)
            print(kind, len(result["builds"]), "layout executables,", len(result["rejected"]), "rejected")
    (out / "declarations.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler", required=True, type=Path)
    p.add_argument("--work-dir", required=True, type=Path)
    p.add_argument("--seed", type=Path)
    p.add_argument("--quick", action="store_true")
    run(p.parse_args())
