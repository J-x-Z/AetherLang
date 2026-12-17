"""Target capability and ABI regressions. Requires a Web-enabled self-host."""
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / 'scripts'))
from web_build import compiler, modules, native, run

driver = compiler()
with tempfile.TemporaryDirectory() as d:
    work = Path(d)
    for program in ['fit', 'layout', 'config']:
        folder = work / program
        folder.mkdir()
        source = root / ('examples' if program == 'fit' else 'tests') / 'web' / (program+'.aeth')
        modules(source, folder, driver)
        native(source, folder / 'native', driver)
        payload = struct.pack('<6d',-4.5,-2.5,-.5,1.5,3.5,48) if program == 'fit' else bytes([1,2,3,4])
        if program == 'config':
            payload = "[app]\nname='量子'\nenabled=true\nvalue=-9007199254740993\n".encode()
        (folder / 'in').write_bytes(payload)
        run(folder / 'native', folder / 'in', '-', folder / 'out', '-')
        data = (folder / 'out').read_bytes()
        if program == 'fit':
            w,b,mse,steps = struct.unpack('<4d',data)
            assert abs(w-2)<1e-12 and abs(b+.5)<1e-6 and mse<1e-12 and steps==48
        elif program == 'config':
            assert data == struct.pack('<q', -9007199254740993) + '量子!\0'.encode()
        else:
            assert struct.unpack('<8Q',data)==(8,24,8,8,9,23,2,2**64-3)
    run('node',root/'tests/web/abi.cjs',work)
    src = work / 'path with spaces.aeth'
    for dependency in ['fork', 'inaccessible_native_ffi']:
        src.write_text('extern "C" {fn '+dependency+'()->i32;}\nfn hidden()->i32 { '+dependency+'() }\n'
                       'fn call()->i32 { hidden() }\nfn main()->i32 { call() }\n')
        result=subprocess.run([driver,'check',src,'--target','web'],capture_output=True,text=True)
        assert result.returncode!=0 and all(word in result.stderr for word in
                [str(src)+':2:', 'EWEB01', dependency, 'main -> call -> hidden', '--target native']),result
        src.write_text(src.read_text().replace('main()->i32 { call()', 'main()->i32 { 7'))
        run(driver,'check',src,'--target','web')
    src.write_text('extern "C" {fn malloc(size:u64)->*void;} fn native_page(){malloc(8);} fn main()->i32 {3}\n')
    run(driver,'build',src,'--target','web','--emit-c','-o',work/'pruned.c')
    assert 'malloc(' not in (work/'pruned.c').read_text()
    for bad,diagnostic in [
        ('extern "C" {fn sin(value:i32)->i32;} fn main()->i32{sin(90)}', 'EWEB02'),
        ('extern "C" {fn malloc(size:u64)->*void;} fn main()->i32{malloc(32);0}', 'EWEB02'),
        ('#![no_main]\nstruct Fake {x:i32}\n#[no_mangle] fn aether_run(x:*Fake)->i32{0}', 'EWEB03')]:
        src.write_text(bad+"\n")
        result=subprocess.run([driver,'check',src,'--target','web'],capture_output=True,text=True)
        assert result.returncode and diagnostic in result.stderr, result
    run(driver,'check',root/'examples/math/fit.aeth','--target','native','--sysroot',root)
    print("Web compiler target, reachable host dependencies and native reference passed")
