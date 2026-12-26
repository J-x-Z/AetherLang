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
    # Existing native fixtures are their own oracles. Use them unchanged,
    # including the owned frame arena, slot reuse and half-open boundaries.
    cases = [root/'examples/upgrade/fixed_step.aeth', root/'examples/upgrade/panel_events.aeth',
             root/'tests/regressions/viewport/boundaries.aeth',
             root/'tests/regressions/viewport/damage_region.aeth',
             root/'tests/web/source_writer.aeth']
    for case in cases:
        folder = work / case.stem
        folder.mkdir()
        includes = [root/'src_aether/core'] if case.stem=='source_writer' else []
        native(case, folder/'native', driver, includes)
        run(folder/'native')
        assert modules(case, folder, driver, includes=includes) == "main"
    adjacent = work/'adjacent'
    adjacent.mkdir()
    (adjacent/'next.aeth').write_text("""#![no_main]
use web::*;
extern "C" {fn nextafter(x:f64,y:f64)->f64;}
#[no_mangle] fn aether_run(r:*WebRequest)->i32 {
    if r.length!=16 || !web_space(r,8,0) {return WEB_INVALID;}
    let xy:*f64=r.input as *f64;
    (r.output as *f64)[0]=nextafter(xy[0],xy[1]);
    0
}
""")
    modules(adjacent/'next.aeth',adjacent,driver)
    run('node',root/'tests/web/programs.mjs',work,*(case.stem for case in cases))
    src = work / 'path with spaces.aeth'
    for dependency in ['fork', 'inaccessible_native_ffi']:
        src.write_text('extern "C" {fn '+dependency+'()->i32;}\nfn hidden()->i32 { '+dependency+'() }\n'
                       'fn call()->i32 { hidden() }\nfn main()->i32 { call() }\n')
        result=subprocess.run([driver,'check',src,'--target','web'],capture_output=True,text=True)
        assert result.returncode!=0 and all(word in result.stderr for word in
                [str(src)+':2:', 'EWEB01', dependency, 'main -> call -> hidden', '--target native']),result
        src.write_text(src.read_text().replace('main()->i32 { call()', 'main()->i32 { 7'))
        run(driver,'check',src,'--target','web')
    # fs carries a private LP64 malloc declaration. A different module
    # uses wasm32 malloc. The former must not poison the latter.
    imports = 'use fs::file_exists;\nuse string::{dup,len,dealloc};\n'
    library = 'fn probe()->bool {file_exists("unused")}\n'
    body = 'let s:*u8=dup("abc");let n:i32=len(s) as i32;dealloc(s);n'
    src.write_text(imports + library + 'fn main()->i32 {' + body + '}\n')
    run(driver,'build',src,'--sysroot',root,'--target','web','--emit-c','-o',work/'shared.c')
    c = (work/'shared.c').read_text()
    assert 'malloc(' in c and 'access(' not in c and 'fopen(' not in c
    src.write_text(imports + library + 'fn main()->i32 {if probe(){return 0;}' + body + '}\n')
    result=subprocess.run([driver,'check',src,'--sysroot',root,'--target','web'],capture_output=True,text=True)
    assert result.returncode and all(word in result.stderr for word in
           ['fs.aeth:', 'EWEB01', 'access', 'main -> probe -> file_exists']), result
    # Checking only the machine signature is not enough. Distinct pointer
    # types lower to i32 but still give incompatible C declarations.
    duplicate = ('use string::len;\nextern "C" {fn strlen(p:*void)->usize;}\n'
                 'fn main()->i32 {let a:i32=len("q") as i32;')
    src.write_text(duplicate + 'a}\n')
    run(driver,'check',src,'--sysroot',root,'--target','web')
    for target,message in [('native','incompatible cross-module'),('web','EWEB02')]:
        src.write_text(duplicate + 'a + (strlen("m" as *void) as i32)}\n')
        result=subprocess.run([driver,'check',src,'--sysroot',root,'--target',target],capture_output=True,text=True)
        assert result.returncode and message in result.stderr, result
        if target=='web':
            assert 'strlen' in result.stderr, result
    # Substitution of an actual Aether definition for an imported symbol
    # must still validate the source-level type of the live call.
    (work/'linked.aeth').write_text(
        '#[no_mangle] pub fn transform(x:i32)->i32 { x+1 }\npub fn marker()->i32 { 2 }\n')
    for width in ('i32','i64'):
        src.write_text('use linked::marker;\nextern "C" {fn transform(x:'+width+')->i32;}\n'
                       'fn main()->i32 {marker()+transform(9)}\n')
        result=subprocess.run([driver,'check',src,'--sysroot',root,'-I',work,'--target','web'],
                              capture_output=True,text=True)
        if width=='i32':
            assert result.returncode==0, result
        else:
            assert result.returncode and 'EWEB02' in result.stderr and 'transform' in result.stderr, result
    src.write_text('extern "C" {fn malloc(size:u64)->*void;} fn native_page(){malloc(8);} fn main()->i32 {3}\n')
    run(driver,'build',src,'--target','web','--emit-c','-o',work/'pruned.c')
    assert 'malloc(' not in (work/'pruned.c').read_text()
    for bad,diagnostic in [
        ('extern "C" {fn sin(value:i32)->i32;} fn main()->i32{sin(90)}', 'EWEB02'),
        ('extern "C" {fn malloc(size:u64)->*void;} fn main()->i32{malloc(32);0}', 'EWEB02'),
        ('extern "C" {fn realloc(p:*void,n:u64)->*void;} fn main()->i32{realloc(0 as *void,32);0}', 'EWEB02'),
        ('#![no_main]\nstruct Fake {x:i32}\n#[no_mangle] fn aether_run(x:*Fake)->i32{0}', 'EWEB03')]:
        src.write_text(bad+"\n")
        result=subprocess.run([driver,'check',src,'--target','web'],capture_output=True,text=True)
        assert result.returncode and diagnostic in result.stderr, result
    run(driver,'check',root/'examples/math/fit.aeth','--target','native','--sysroot',root)
    print("Web compiler target, reachable host dependencies and native reference passed")
