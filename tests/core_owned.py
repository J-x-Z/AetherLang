#!/usr/bin/env python3
"""Owned-resource semantic agreement and exactly-once native scope cleanup."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--compiler',type=Path,required=True)
p.add_argument('--seed',type=Path,required=True)
p.add_argument('--seed-backends',nargs='+',choices=['c','llvm'],default=['c','llvm'])
p.add_argument('--work-dir',type=Path,required=True)
p.add_argument('--fixtures',type=Path,default=Path(__file__).resolve().parent/'regressions/bootstrap/owned')
a=p.parse_args();work=a.work_dir.resolve();work.mkdir(parents=True,exist_ok=True)
core=a.compiler.resolve();seed=a.seed.resolve();records=[]
def run(command,status=0):
    command=list(map(str,command))
    r=subprocess.run(command,capture_output=True,text=True,timeout=60,env={**os.environ,'TMPDIR':str(work)})
    records.append(dict(command=command,status=r.returncode,expected=status,stdout=r.stdout,stderr=r.stderr))
    (work/'results.json').write_text(json.dumps(dict(core_sha256=hashlib.sha256(core.read_bytes()).hexdigest(),seed_sha256=hashlib.sha256(seed.read_bytes()).hexdigest(),checks=records),indent=2))
    assert r.returncode==status,(command,r.returncode,r.stdout,r.stderr)
    return r
for name in ['cleanup','descriptors','error_paths','heap','packed','temporary_arguments','result','optional','generic']:
    source=a.fixtures/f'{name}.aeth'
    run([seed,'check',source]);run([core,source,'--check'])
    for backend in ['c','llvm']:
        generated=work/f'{name}.{ "c" if backend=="c" else "ll"}'
        run([core,source,'-o',generated,'--emit-'+backend])
        for level in [0,2]:
            if name in ('result','optional','generic') and backend in a.seed_backends:
                seed_binary=work/f'seed-{name}-{backend}-{level}'
                run([seed,'build',source,'--backend',backend,f'-O{level}','-o',seed_binary])
                r=run([seed_binary]);assert r.stdout=='' and r.stderr==''
            binary=work/f'{name}-{backend}-{level}'
            run(['clang',f'-O{level}',generated,'-lm','-o',binary])
            r=run([binary]);assert r.stdout=='' and r.stderr==''
        sanitized=work/f'{name}-{backend}-sanitized'
        run(['clang','-O1','-g','-fsanitize=address,undefined','-fno-sanitize-recover=all',generated,'-lm','-o',sanitized])
        r=run([sanitized]);assert r.stdout=='' and r.stderr==''
prefix='struct R{fd:i32}fn make()->own R{unsafe{return R{fd:7} as own R;}}'
affine = prefix + 'enum Outcome{Err(i32),Ok(own R)}fn open()->Outcome{let h:own R=make();return Outcome::Ok(h);}'
# An unbound owner now has statement lifetime, as in the seed compiler.
# Execute the former rejected expression and verify immediate destruction.
discarded=work/'ignored_owner_result.aeth'
discarded.write_text(prefix+'static mut closed:i32=0;@drop fn close(x:own R){closed+=x.fd;}fn bad(){make();}fn main()->i32{bad();if closed!=7{return 1;}return 0;}')
for backend in ['c','llvm']:
    binary=work/f'discarded-{backend}'
    run([core,'build',discarded,'--backend',backend,'-O2','-o',binary]);run([binary])
optional = prefix + 'enum Maybe{None,Some(own R)}fn find()->Maybe{let a:own R=make();Maybe::Some(a)}'
negative={
 'option_field_borrow':optional+'fn bad()->Maybe{let y:&i32=&find()?.fd;find()}',
 'option_field_write':optional+'fn bad()->Maybe{find()?.fd=0;find()}',
 'option_after_match':optional+'fn bad(){let x:Maybe=find();match x{_=>{}}let y:Maybe=x;}',
 'option_after_try':optional+'fn bad()->Maybe{let x:Maybe=find();let a:own R=x?;x}',
 'option_copy_payload':optional+'fn bad(){match find(){Maybe::Some(x)=>{let y:own R=x;let z:own R=x;},_=>{}}}',
 'option_guard':optional+'fn bad(){match find(){Maybe::Some(x) if x.fd==0=>{},_=>{}}}',
 'option_nested':optional+'struct Box{item:Maybe}fn bad(){let b:Box=Box{item:find()};}',
 'option_ffi':optional+'extern "C"{fn bad(x:Maybe);}',
 'option_some_empty':'enum M{Some,None}fn bad(x:M)->M{x?;M::None}',
 'option_extra':'enum M{Some(i32),None,Pending}fn bad(x:M)->M{M::Some(x?)}',
 'option_none_payload':'enum M{Some(i32),None(i32)}fn bad(x:M)->M{M::Some(x?)}',
 'option_to_result':'enum M{Some(i32),None}enum R{Ok(i32),Err(i32)}fn bad(x:M)->R{R::Ok(x?)}',
 'result_to_option':'enum M{Some(i32),None}enum R{Ok(i32),Err(i32)}fn bad(x:R)->M{M::Some(x?)}',
 'option_lifetime':'enum M{Some(&i32),None}fn bad()->M{let x:i32=1;let m:M=M::Some(&x);M::Some(m?)}',
 'reuse_discarded':prefix+'fn bad(){let x:own R=make();x;let y:own R=x;}',
 'reuse_discarded_result':affine+'fn bad(){let x:Outcome=open();x;let y:Outcome=x;}',
 'result_from_borrow':affine+'fn bad(view:&Outcome)->Outcome{return *view;}',
 'result_branch_move':affine+'fn bad(flag:bool){let x:Outcome=open();if flag{let y:Outcome=x;}let z:Outcome=x;}',
 'reuse_result':affine+'fn bad(){let x:Outcome=open();let y:Outcome=x;let z:Outcome=x;}',
 'reuse_extracted':affine+'fn bad(){let x:Outcome=open();match x{Outcome::Ok(a)=>{let b:own R=a;let n:i32=a.fd;},_=>{}}}',
 'result_guard':affine+'fn bad(){match open(){Outcome::Ok(a) if a.fd>0=>{},_=>{}}}',
 'result_container':affine+'struct Box{value:Outcome}fn bad(){let box:Box=Box{value:open()};}',
 'result_overwrite':affine+'fn bad(){let mut x:Outcome=open();x=open();}',
 'result_after_match':affine+'fn bad(){let x:Outcome=open();match x{_=>{}}let y:Outcome=x;}',
 'result_external':affine+'extern "C"{fn bad(value:Outcome);}',
 'result_two_owners':prefix+'enum Bad{Ok(own R),Err(own R)}fn bad(value:Bad){}',
 'duplicate_owner':prefix+'fn bad(){let a:own R=make();let b:own R=a;let fd:i32=a.fd;}',
 'write_moved_field':prefix+'fn bad(){let mut a:own R=make();let b:own R=a;a.fd=2;}',
 'borrow_moved_owner':prefix+'fn bad(){let a:own R=make();let b:own R=a;let view:&own R=&a;let fd:i32=view.fd;}',
 'branch_move':prefix+'fn use_it(x:own R){}fn bad(flag:bool){let a:own R=make();if flag{use_it(a);}let fd:i32=a.fd;}',
 'loop_move':prefix+'fn use_it(x:own R){}fn bad(flag:bool){let a:own R=make();while flag{use_it(a);}}',
 'move_during_borrow':prefix+'fn use_it(x:own R){}fn bad(){let a:own R=make();let view:&own R=&a;use_it(a);let fd:i32=view.fd;}',
 'move_out_of_borrow':prefix+'fn bad(view:&own R)->own R{return *view;}',
 'return_local_borrow':prefix+'fn bad()->&own R{let a:own R=make();return &a;}',
 'adopt_requires_unsafe':'struct R{fd:i32}fn bad()->own R{return R{fd:7} as own R;}',
 'release_requires_unsafe':prefix+'fn bad(value:own R)->R{return value as R;}',
 'live_replacement':prefix+'fn bad(){let mut a:own R=make();a=make();}',
 'copy_into_plain':prefix+'fn bad(){let a:own R=make();let plain:R=a;}',
 'primitive_owner':'fn bad(value:own i64){}',
 'destructor_arity':prefix+'@drop fn bad(a:own R,b:own R){}',
 'destructor_result':prefix+'@drop fn bad(a:own R)->i64{return 1;}',
 'duplicate_destructor':prefix+'@drop fn first(a:own R){}type Alias=R;@drop fn second(a:own Alias){}',
 'foreign_owner':prefix+'extern "C"{fn bad(a:own R);}',
 'borrowed_raw_field':'struct R{data:*i32}fn bad(value:&own R)->*i32{return value.data;}',
 'raw_field_requires_unsafe':'struct R{data:*i32}fn bad(value:own R)->*i32{return value.data;}',
 'nested_raw_field':'struct Inner{data:*i32}struct R{inner:Inner}fn bad(value:own R)->Inner{return value.inner;}',
}
# The old generic_destructor rejection was a self-host limitation. Preserve
# that exact declaration as a legal unused template and test malformed
# templates on both compilers, including those without a concrete caller.
generic=work/'generic_destructor.aeth'
generic.write_text('struct Box<T>{value:T}@drop fn bad<T>(value:own Box<T>){}fn main()->i32{return 0;}')
run([seed,'check',generic]);run([core,generic,'--check'])
negative.update({
 'drop_unused':'struct Box<T>{v:T}@drop fn bad<T,U>(x:own Box<T>){}',
 'drop_reorder':'struct Box<A,B>{a:A,b:B}@drop fn bad<T,U>(x:own Box<U,T>){}',
 'drop_fixed':'struct Box<T>{v:T}@drop fn bad<T>(x:own Box<i32>){}',
 'drop_const':'struct Box<const N:usize>{v:u8}@drop fn bad<const N:u8>(x:own Box<N>){}',
 'drop_duplicate':'struct Box<T>{v:T}@drop fn a<T>(x:own Box<T>){}@drop fn b<U>(x:own Box<U>){}',
 'drop_intersect':'struct Box<T>{v:T}@drop fn a<T>(x:own Box<T>){}@drop fn b(x:own Box<i32>){}',
 'drop_twice':prefix+'@drop @drop fn twice(x:own R){}',
 'drop_contract':prefix+'@drop fn bad(x:own R) [requires true] {}',
 'borrowed_owner_bad_pointer':prefix+'fn bad(x:&own R)->*i32{unsafe{x as *i32}}',
 'generic_drop_effect':'struct Box<T>{v:T}static mut n:i32=0;@drop fn a<T>(x:own Box<T>){n+=1;}fn discard(x:own Box<i32>) pure{}',
})
for name,source in negative.items():
    path=work/f'{name}.aeth';path.write_text(source+'fn main()->i32{return 0;}')
    run([seed,'check',path],1);run([core,path,'--check'],1);run([core,path,'-o',work/'rejected.c'],1)
# Deliberately bounded surfaces; rejecting these must remain an ordinary error.
boundaries={
 'owner_array':prefix+'fn bad(){let a:own R=make();let values:[own R;1]=[a];}',
 'owner_record':prefix+'struct Box{value:own R}fn bad(){let a:own R=make();let b:Box=Box{value:a};}',
 'drop_on_record':'@drop struct Bad{x:i32}',
 'repr_on_drop':'@repr(C) @drop fn bad(){}',
 'drop_before_inner_attribute':'@drop #![no_main] fn bad(){}',
 'annotation_on_extern':'@drop extern "C"{fn bad();}',
}
for name,source in boundaries.items():
    path=work/f'{name}.aeth';path.write_text(source+'fn main()->i32{return 0;}');run([core,path,'--check'],1)
(work/'resource.aeth').write_text('pub struct Resource{fd:i32}')
for module in ['a','b']:
    (work/f'{module}.aeth').write_text('use resource::Resource;@drop fn destroy(value:own Resource){}pub fn marker(){}')
source=work/'duplicate_modules.aeth';source.write_text('use a::marker;use b::marker as other;fn main()->i32{return 0;}')
run([seed,'check',source],1);run([core,source,'--check'],1)
print(f'{len(records)} Core owned-resource commands passed')
