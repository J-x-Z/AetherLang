// AETHER_WEB_CC=clang AETHER_WEB_LD=wasm-ld node tests/web/memory.mjs
// Run the real freestanding AW1 functions with guard bytes and at the final
// byte of linear memory. Only the temporary test module exports libc symbols.
import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import {fileURLToPath} from "node:url";
import {openModule} from "../../runtime/web/core.mjs";

const runtime=fileURLToPath(new URL("../../runtime/web/",import.meta.url));
const tmp=fs.mkdtempSync(path.join(os.tmpdir(),"aw-memory-"));
const file=name=>path.join(tmp,name);
let moves=0,decimals=0;
function memory(api){
  const limit=api.memory.buffer.byteLength;
  const bytes=new Uint8Array(api.memory.buffer,limit-512);
  const input=Uint8Array.from(bytes,(_,i)=>(133*i+17)&255);
  const addr=i=>bytes.byteOffset+i;
  function check(fn,d,s,n){
    bytes.set(input);
    const expected=input.slice();
    if(fn==="memset")expected.fill(s,d,d+n);
    else expected.copyWithin(d,s,s+n);
    assert.equal(api[fn](addr(d),fn==="memset"?s:addr(s),n),addr(d));
    assert.deepEqual(bytes,expected);
    moves++;
  }
  for(let n=0;n<=79;n++){
    const end=bytes.length-n;
    for(let k=1;k<=16;k++){
      check("memcpy",k,end,n);
      check("memcpy",end,k,n);
      check("memmove",end-k,end,n);
      check("memmove",end,end-k,n);
      check("memset",end,511-k,n);
    }
    check("memmove",end,end,n);
    check("memset",end,-17,n);
  }
}
function parse(core){
  function check(input){
    // Match the original 4096-byte C-locale prefix, including partial exponents.
    const text=/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?/.exec(input.slice(0,4096))?.[0]||"";
    const raw=core.invoke(input+"\0",{capacity:16});
    const d=new DataView(raw.output.buffer);
    assert.equal(d.getFloat64(0,true),Number(text),input);
    assert.equal(d.getUint32(8,true),text.length,input);
    assert.equal(core.memory().live,0);
    decimals++;
  }
  for(const value of [""," ",".","-","+.",".3","5.","-0","-0.0","-0.e1","3.+1","8.8.8",
    "1e+","-1.2e","+.1e+42","1E-6x","4e-324","-5e-324","-1e-999","1.7976931348623157e308",
    "1e999","999999999999999","9007199254740993","0".repeat(4095)+"71"])check(value);
  for(let i=1;i<=24;i++){
    const mantissa="908172635465738291019283".slice(0,i);
    for(let cut=0;cut<=i;cut++)for(const sign of ["","-","+"])for(const tail of [",","e-02","E+","E+15"]){
      check(sign+mantissa.slice(0,cut)+"."+mantissa.slice(cut)+tail);
    }
  }
}
try{
  fs.writeFileSync(file("probe.c"),`
#include "abi.h"
extern double strtod(char *p, char **end);
int32_t aether_run(WebRequest *r){
  if(r->capacity<16 || !r->length)return AW_LIMIT;
  char *p=(char*)r->input,*end;
  *(double*)r->output=strtod(p,&end);
  *(uint32_t*)(r->output+8)=(uint32_t)(end-p);
  r->written=16;
  return 0;
}
`);
  fs.writeFileSync(file("imports"),"strtod\n");
  for(const variant of ["scalar","simd"]){
    const args=["--target=wasm32-unknown-unknown","-mcpu=mvp","-std=gnu11","-O3",
      "-ffreestanding","-fno-builtin","-ffp-contract=off","-I",runtime];
    if(variant==="simd")args.push("-msimd128");
    const compile=(src,o)=>execFileSync(process.env.AETHER_WEB_CC||"clang",[...args,"-c",src,"-o",file(o)]);
    compile(path.join(runtime,"abi.c"),"abi.o");
    compile(file("probe.c"),"probe.o");
    execFileSync(process.env.AETHER_WEB_LD||"wasm-ld",["--no-entry","--export-memory",
      "--export=memcpy","--export=memmove","--export=memset","--allow-undefined-file="+file("imports"),
      file("abi.o"),file("probe.o"),"-o",file("test.wasm")]);
    const mod=new WebAssembly.Module(fs.readFileSync(file("test.wasm")));
    memory(new WebAssembly.Instance(mod,{env:{strtod:()=>0}}).exports);
    const core=await openModule(mod);
    parse(core);
    core.close();
  }
  console.log(JSON.stringify({moves,decimals,variants:["scalar","simd"]}));
}finally{fs.rmSync(tmp,{recursive:true,force:true});}
