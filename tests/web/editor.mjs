import fs from "node:fs";
import path from "node:path";
import {spawnSync} from "node:child_process";
import assert from "node:assert/strict";
import {openModule,decode} from "../../runtime/web/core.mjs";
import {decodeKernel} from "../../runtime/web/aether.js";

const [editor,lab,native,tmp]=process.argv.slice(2);
const wasm=await openModule(fs.readFileSync(editor),{budget:32*1048576});
const app=await openModule(fs.readFileSync(lab));
assert.deepEqual(wasm.meta.imports,["strtod"]);
const task=JSON.parse(fs.readFileSync(new URL("../../examples/web/bell.json",import.meta.url)));
const kernel=(gates,tail="")=>"fn kernel() {\n let q:QReg=qreg(2);\n init(q);\n "+gates+
  "\n suspend();\n "+tail+"\n reset(q);\n qfree(q);\n}";
let runs=0;
function compile(text){
  const actual=wasm.invoke(text).output;
  assert.equal(wasm.memory().live,0);
  if(native){
    const src=path.join(tmp,"editor.source"),dest=path.join(tmp,"editor.bin");
    fs.writeFileSync(src,text);
    const r=spawnSync(native,[src,"-",dest,"-"],{encoding:"utf8"});
    assert.equal(r.status,0,r.stderr);
    assert.deepEqual(actual,new Uint8Array(fs.readFileSync(dest)));
  }
  runs++;
  return decodeKernel(actual);
}
const bell=compile(kernel("h(q[0]);cx(q[0],q[1]);"));
assert.deepEqual(bell.lines,[4,4]);
assert.deepEqual(bell.program,task.program);
const r=decode(app.invoke({...task,program:bell.program}).output);
assert(Math.abs(r.p1-.5)<1e-6);
const changed=compile(kernel("ry(q[0],0.75);cx(q[0],q[1]);"));
const v=decode(app.invoke({...task,program:changed.program,axis:1,precision:64}).output);
assert(Math.abs(v.p1-Math.sin(.375)**2)<1e-13);
for(const text of [
  kernel("cx(q[0],q[0]);"),kernel("invoke_driver(q);"),kernel("h(q[1]);","x(q[0]);"),
  kernel("z(q[2]);"),kernel("h(q[0]);").replace("suspend();",""),kernel("h(q[0]);").replace("qfree(q);",""),
  kernel("h(q[0]);").replace("init(q);",""),kernel("x(q[0]);").replace("kernel()","kernel(theta:f64)"),
  kernel("h(q[0]);").replace("suspend();","let b:Bit=mz(q[0]); suspend();"),
  kernel("x(q[0]);".repeat(255)), "fn kernel() {", "fn main() {}", "","/*","use fs::*;\n"+kernel("x(q[0]);")
])assert.throws(()=>compile(text),e=>e.code==="COMPILE" && e.details.line>0 && e.details.column>0,text.slice(0,60));
assert.throws(()=>wasm.invoke("x".repeat(8193)),e=>e.code==="BUDGET");
for(const raw of [Uint8Array.of(0xc0,0x80),Uint8Array.of(0),Uint8Array.of(255)])
  assert.throws(()=>wasm.invoke(raw),e=>e.code==="INVALID");
assert.throws(()=>decodeKernel(new Uint8Array(12)),e=>e.code==="CORRUPT");
assert.deepEqual(compile(kernel("x(q[1]);")).program.gates,[{op:"x",q:[1]}]);
console.log(JSON.stringify({runs,native:!!native,changedP1:v.p1,editor:wasm.memory(),compilerImports:wasm.meta.imports}));
wasm.close();app.close();
