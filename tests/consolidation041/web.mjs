// Called by web.py. The legacy page is read-only. Load its declared Wasm
// through the matching rebuilt AW1 host without evaluating HTML or inline JS.
import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import {pathToFileURL} from "node:url";

const [config,out,mode]=process.argv.slice(2);
const {labs,glass,prior}=JSON.parse(fs.readFileSync(config));
const sha=data=>createHash("sha256").update(data).digest("hex");
const read=(dir,file)=>fs.readFileSync(path.join(dir,file));
const sdk=async dir=>import(pathToFileURL(path.resolve(dir,"core.mjs")));
const budget=8*1024*1024;
const exportsOf=mod=>WebAssembly.Module.exports(mod).map(e=>e.kind+" "+e.name).sort();
function verify(dir){
  const manifest=JSON.parse(read(dir,"manifest.json"));
  assert.equal(manifest.abi,1);
  for(const [name,info] of Object.entries(manifest.files)){
    assert.equal(path.basename(name),name);
    const file=read(dir,name);
    assert.equal(file.length,info.bytes);
    assert.equal(sha(file),info.sha256);
  }
  return manifest;
}

function page(file){
  const html=fs.readFileSync(file);
  const {manifest,assets,worker}=JSON.parse(html.toString().match(/const inlinePackage=(.+?);\n/)[1]);
  const code=Buffer.from(assets["scalar.wasm"],"base64");
  assert.equal(manifest.abi,1);
  assert.equal(manifest.profile,"plain");
  assert.equal(manifest.simd,false);
  assert.equal(manifest.webgpu,false);
  assert.equal(sha(code),manifest.files["scalar.wasm"].sha256);
  assert.equal(code.length,manifest.files["scalar.wasm"].bytes);
  const info={version:manifest.version,abi:manifest.abi,html:sha(html),htmlBytes:html.length,
    wasm:sha(code),wasmBytes:code.length,worker:sha(worker),source:manifest.source_sha256};
  return {manifest,info,code};
}

// Aborted staged calls must release their allocation, reject stale tickets
// and keep another instance's live input untouched. No host import is called.
function tickets(module){
  const env={};
  for(const entry of WebAssembly.Module.imports(module)){
    assert.equal(entry.module,"env");
    assert.equal(entry.kind,"function");
    env[entry.name]=()=>{throw Error("unexpected import during staging")};
  }
  const open=()=>new WebAssembly.Instance(module,{env}).exports;
  const a=open(),b=open();
  assert.notEqual(a.memory.buffer,b.memory.buffer);
  for(const api of [a,b]){
    assert.equal(api.aw_init(1,budget),0);
    assert.equal(api.aw_begin(1,16,0,256),0);
    assert(api.aw_input(1)>0);
  }
  new Uint8Array(b.memory.buffer,b.aw_input(1),16).fill(123);
  assert.equal(a.aw_close(),407);
  assert.equal(a.aw_cancel(1),0);
  assert.equal(a.aw_input(1),0);
  assert.equal(a.aw_cancel(1),407);
  assert.equal(a.aw_begin(1,16,0,256),407);
  assert.equal(a.aw_begin(2,16,0,256),0);
  assert(a.aw_input(2)>0);
  assert.equal(a.aw_release(1),407);
  assert(new Uint8Array(a.memory.buffer,a.aw_input(2),16).every(v=>v===0));
  assert(new Uint8Array(b.memory.buffer,b.aw_input(1),16).every(v=>v===123));
  assert.equal(a.aw_cancel(2),0);
  assert.equal(b.aw_cancel(1),0);
  for(const api of [a,b]){
    assert.equal(api.aw_live(),0);
    assert.equal(api.aw_close(),0);
    assert.equal(api.aw_begin(3,16,0,256),408);
  }
}

const bell=JSON.parse(fs.readFileSync(new URL("../../examples/web/bell.json",import.meta.url)));
async function lifecycle(variant,precision){
  const sessions={},report={};
  const spec={...bell,precision,output:"checkpoint"};
  const other={...spec,seed:spec.seed+1};
  for(const [key,dir] of Object.entries(labs)){
    const bridge=await sdk(dir);
    const module=await WebAssembly.compile(read(dir,variant+".wasm"));
    assert.deepEqual(exportsOf(module),evidence.aw1);
    tickets(module);
    const [a,b]=await Promise.all([bridge.openModule(module),bridge.openModule(module)]);
    const one=a.invoke(spec),peer=b.invoke(other);
    assert.notDeepEqual(one.checkpoint,peer.checkpoint);
    const row=bridge.decode(one.output);
    const eps=precision===64?1e-12:1e-6;
    assert(Math.abs(row.p1-.5)<=eps&&Math.abs(row.norm-1)<=eps);
    assert.equal(row.counts[0]+row.counts[1],spec.shots);
    assert.throws(()=>a.invoke(spec,{tick:1,previous:peer.checkpoint}),{code:"CORRUPT"});
    assert.throws(()=>a.invoke(spec,{tick:2,previous:one.checkpoint}),{code:"CORRUPT"});
    const bad=one.checkpoint.slice();bad[32]^=1;
    assert.throws(()=>a.invoke(spec,{tick:1,previous:bad}),{code:"CORRUPT"});
    assert.throws(()=>a.invoke(spec,{capacity:spec.budget+1}),{code:"BUDGET"});
    assert.equal(a.memory().live,0);
    const next=a.invoke(spec,{tick:1,previous:one.checkpoint});
    const stable=a.memory();
    for(let i=0;i<8;i++){
      assert.deepEqual(a.invoke(spec,{tick:1,previous:one.checkpoint}),next);
      assert.deepEqual(a.memory(),stable);
    }
    assert.deepEqual(b.invoke(other),peer);
    const old=one.output.slice();
    b.close();
    assert.throws(()=>b.invoke(other),{code:"CLOSED"});
    assert.deepEqual(a.invoke(spec).output,old);
    sessions[key]={a,one,next};
    report[key]={first:sha(one.output),saved:sha(one.checkpoint),next:sha(next.checkpoint),memory:stable};
  }
  const {C,D}=sessions;
  assert.deepEqual(C.one,D.one);
  assert.deepEqual(C.next,D.next);
  for(const [to,from] of [[D,C],[C,D]]){
    assert.deepEqual(to.a.invoke(spec,{tick:1,previous:from.one.checkpoint}),from.next);
    assert.equal(to.a.memory().live,0);
    to.a.close();
  }
  return {variant,precision,replays:8,rollback:true,staleTickets:true,isolated:true,report};
}

function frame(n,mode,t){
  return Float64Array.of(t,n,.1,-.2,.3,1,2,.36,.3,-.1,t,0,mode,1,0,0,0,100,1,0);
}
async function migration(clients){
  const result={},reference=[];
  const order=Object.keys(clients);
  const first=order[0];
  let previous,step=0;
  for(const key of [...order,first]){
    const {bridge,code}=clients[key];
    const core=await bridge.openModule(code,{budget});
    let i=0,maxError=0;
    const digest=createHash("sha256");
    for(let n=1;n<=6;n++)for(let mode=0;mode<3;mode++){
      const {output}=core.invoke(frame(n,mode,2.4),{capacity:81920});
      const row=new Float32Array(output.buffer);
      assert(row.every(Number.isFinite)&&row[0]===n&&Math.abs(row[1]-1)<1e-6);
      if(!reference[i])reference.push(row);
      assert.equal(row.length,reference[i].length);
      for(let j=0;j<row.length;j++)maxError=Math.max(maxError,Math.abs(row[j]-reference[i][j]));
      digest.update(output);i++;
    }
    assert(maxError<1e-5);
    if(!previous)previous=core.invoke("init",{op:1}).checkpoint;
    // Reuse the consumer's own session blob on upgrade and on rollback.
    const wires=step%6+1,speed=125+step;
    const changed=core.invoke("qubits",{op:1,tick:wires,previous}).checkpoint;
    assert.deepEqual([...new Uint32Array(changed.buffer).slice(4,6)],[step?speed-1:100,wires]);
    assert.throws(()=>core.invoke("qubits",{op:1,tick:7,previous:changed}),{code:"INVALID"});
    previous=core.invoke("speed",{op:1,tick:speed,previous:changed}).checkpoint;
    assert.deepEqual([...new Uint32Array(previous.buffer).slice(4,6)],[speed,wires]);
    step++;
    const observation={frames:i,frameSha:digest.digest("hex"),maxError,memory:core.memory()};
    assert.equal(observation.memory.live,0);
    if(result[key])assert.equal(result[key].frameSha,observation.frameSha);
    result[key]=observation;
    core.close();
  }
  assert.equal(result.C.frameSha,result.D.frameSha);
  return {order:[...order,first],sessions:true,result};
}

async function frames(clients){
  const rows=[];
  // Keep the six independent CD/DC pairs and frozen short/long frame grids.
  for(const [n,mode] of [[1,0],[6,0],[6,1],[6,2]]){
    const count=mode?192:1024,warmup=mode?28:192;
    const opts={capacity:mode===2?81920:20480};
    const inputs=Array.from({length:count+warmup},(_,i)=>frame(n,mode,i/60));
    const raw=[[],[]];
    for(let k=0;k<6;k++){
      for(const side of k%2?[1,0]:[0,1]){
        const {bridge,code}=clients[side?"D":"C"];
        const start=performance.now();
        const core=await bridge.openModule(code,{budget});
        const loadMs=performance.now()-start;
        const times=[],digest=createHash("sha256");
        let firstMs;
        try{
          for(const [i,data] of inputs.entries()){
            const t=performance.now();
            const r=core.invoke(data,opts);
            const elapsed=performance.now()-t;
            if(i===0)firstMs=elapsed;
            if(i>=warmup)times.push(elapsed);
            const row=new Float32Array(r.output.buffer);
            assert(row[0]===n&&Math.abs(row[1]-1)<1e-6);
            assert.equal(core.memory().live,0);
            digest.update(r.output);
          }
          raw[side].push({loadMs,firstMs,times,memory:core.memory(),signature:digest.digest("hex")});
        }finally{core.close();}
      }
      assert.equal(raw[0][k].signature,raw[1][k].signature,"frame output changed");
    }
    rows.push({variant:"scalar",name:"glass-"+n+"q-mode"+mode,n,mode,warmup,count,raw});
  }
  return {engine:process.version,order:"alternating CD DC",rounds:6,
          clock:"AW1 invocation, milliseconds, no rendering or Worker",rows};
}

let clients={};
for(const [key,dir] of Object.entries(glass)){
  const manifest=verify(path.join(dir,"web"));
  const embedded=page(path.join(dir,"client.html"));
  assert.deepEqual(embedded.manifest,manifest);
  clients[key]={...embedded,bridge:await sdk(path.join(dir,"web"))};
}
if(prior){
  const old=page(prior);
  const matching=Object.values(clients).find(c=>c.manifest.files["core.mjs"].sha256===old.manifest.files["core.mjs"].sha256);
  assert(matching,"missing matching AW1 host for original embedded page");
  const fresh=clients.C.manifest;
  assert.equal(old.manifest.source_sha256,fresh.source_sha256);
  assert.equal(old.manifest.files["app.mjs"].sha256,fresh.files["app.mjs"].sha256);
  clients={original:{...old,bridge:matching.bridge},...clients};
}
const manifest=Object.values(labs).map(verify);
assert.equal(manifest[0].source_sha256,manifest[1].source_sha256);
assert.equal(new Set(Object.values(clients).map(c=>c.manifest.source_sha256)).size,1);
const evidence={node:process.version,embeds:Object.fromEntries(Object.entries(clients).map(([k,c])=>[k,c.info])),
  lifecycle:[]};
if(mode==="--bench"){
  Object.assign(evidence,await frames(clients));
}else{
  assert.equal(mode,undefined);
  evidence.aw1=exportsOf(new WebAssembly.Module(clients.C.code));
  for(const c of Object.values(clients)){
    assert.deepEqual(exportsOf(new WebAssembly.Module(c.code)),evidence.aw1);
  }
  evidence.upgrade=await migration(clients);
  for(const variant of ["scalar","simd"])for(const precision of [32,64]){
    evidence.lifecycle.push(await lifecycle(variant,precision));
  }
}
fs.writeFileSync(out,JSON.stringify(evidence,null,2)+"\n");
