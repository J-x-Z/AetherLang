// Byte-compare the complete native and WebAssembly editor replies, including
// rejected programs, file locations, type tags, steps and bound rotations.
import fs from "node:fs";
import path from "node:path";
import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {pathToFileURL} from "node:url";

const out=process.argv[2],at=name=>path.join(out,"site",name);
const {openModule,decode}=await import(pathToFileURL(at("core.mjs")));
const {decodePlayground}=await import(pathToFileURL(at("aether.js")));
const rows=JSON.parse(fs.readFileSync(path.join(out,"cases.json")));
const program=fs.readFileSync(at("playground.wasm"));
const budget=32*1048576;
const module=await openModule(program,{budget});
const sim=await openModule(fs.readFileSync(at("scalar.wasm")),{budget});
assert.deepEqual(module.meta.imports,["strtod"]);
const stats={imports:module.meta.imports,errors:{},pure:0,checked:0,kernels:[],responses:0,
             transport:0,malformed:0,legacy:0,milliseconds:[]};
let good,diagnostic;
function compare(row){
  const begin=performance.now();
  let bytes;
  try{
    bytes=module.invoke(row.text,{op:row.op,capacity:row.capacity}).output;
  }catch(e){
    assert.equal(e.code,row.error,row.name+" "+e.message);
    assert(row.native.code,row.name);
    stats.transport++;
  }finally{
    stats.milliseconds.push(performance.now()-begin);
    assert.equal(module.memory().live,0,row.name);
    assert(module.memory().peak<=budget,row.name);
  }
  if(row.error)stats.errors[row.error]=(stats.errors[row.error]||0)+1;
  if(!bytes)return;
  assert.equal(createHash("sha256").update(bytes).digest("hex"),row.sha256,row.name);
  stats.responses++;
  if(row.error){
    if(row.name==="diagnostic")diagnostic=bytes;
    assert.throws(()=>decodePlayground(bytes),e=>e.code===row.error &&
      e.details.path===row.decoded.path && e.details.line===row.decoded.line &&
      e.details.column===row.decoded.column && e.details.diagnostic===row.decoded.diagnostic,row.name);
    return;
  }
  const r=decodePlayground(bytes);
  if(r.kind==="pure"){
    if(row.name==="simple")good=bytes;
    assert.equal(r.checkedOnly,row.op===2);
    assert.equal(r.value,row.expected,row.name);
    assert.equal(r.steps,row.decoded.steps);
    assert.equal(r.modules,row.decoded.files);
    assert.equal(r.functions,row.decoded.functions);
    assert.equal(r.type,["","i32","f64","bool"][row.decoded.type]);
    if(r.checkedOnly)stats.checked++;else stats.pure++;
  }else{
    assert.equal(r.kind,"kernel");
    assert.deepEqual(r.lines,[4,5,6]);
    assert.deepEqual(r.program,{qubits:2,gates:[{op:"ry",q:[0],angle:row.expected.theta},
      {op:"rz",q:[0],angle:-row.expected.phi},{op:"cx",q:[0,1]}]});
    if(row.op===2){stats.checked++;return;}
    const task={version:1,requires:"state",precision:64,axis:1,batch:1,shots:4096,
      seed:731,output:"summary",budget,work:1048576,program:r.program};
    const result=decode(sim.invoke(task).output);
    const analytic=Math.sin(row.expected.theta/2)**2;
    assert(Math.abs(analytic-result.p1)<1e-13 && result.counts[0]+result.counts[1]===task.shots);
    stats.kernels.push({theta:row.expected.theta,p1:result.p1,analytic,counts:result.counts});
  }
}
for(const row of rows)compare(row);
function malformed(buffer){
  assert.throws(()=>decodePlayground(buffer),e=>e.code==="CORRUPT");
  stats.malformed++;
}
for(const n of [0,12,16,24,31])malformed(good.slice(0,n));
for(const [pos,x] of [[0,0],[4,7],[8,0],[12,100001],[16,0],[20,0]]){
  const data=good.slice();
  new DataView(data.buffer).setUint32(pos,x,true);
  malformed(data);
}
const numeric=good.slice();new DataView(numeric.buffer).setFloat64(24,Infinity,true);malformed(numeric);
const invalid=diagnostic.slice();invalid[24]=255;malformed(invalid);
malformed(diagnostic.slice(0,-1));
assert.throws(()=>module.invoke(Uint8Array.of(0xc0,0x80),{op:1}),e=>e.code==="INVALID");
assert.throws(()=>module.invoke(rows[0].text,{op:1,previous:Uint8Array.of(1)}),e=>e.code==="INVALID");
// A local module with the same path must not survive a later invocation.
const missing={...JSON.parse(rows[0].text),files:[JSON.parse(rows[0].text).files[0]]};
assert.throws(()=>decodePlayground(module.invoke(missing,{op:1}).output),e=>e.code==="COMPILE");
assert.equal(module.memory().live,0);
stats.memory=module.memory();
stats.legacy=decodePlayground(module.invoke("fn kernel(){let q:QReg=qreg(1);init(q);x(q[0]);suspend();reset(q);qfree(q);}").output).program.gates.length;
assert.equal(stats.legacy,1);
module.close();sim.close();
console.log(JSON.stringify(stats));
