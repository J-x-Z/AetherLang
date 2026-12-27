// node tests/web/compare041.mjs OLD_LAB NEW_LAB OUT.json [--browser] [--cpu-only]
// Both inputs are normal, independent aether-web --profile quantum Lab sites.
// Browser mode uses tests/web/harness.cjs and real Dedicated Workers.
// AW_BACKENDS=webgpu AW_CASES=resume AW_SAMPLES=180 narrows a follow-up run.
import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import {pathToFileURL} from "node:url";
import workloads from "./workloads.cjs";

const [a,b,file,...options]=process.argv.slice(2);
assert(a&&b&&file,"expected OLD_LAB NEW_LAB OUT.json");
const browser=options.includes("--browser");
const selected=(name,value)=>!process.env[name]||process.env[name].split(",").includes(value);
const backends=(browser?["scalar","simd","threads",...(options.includes("--cpu-only")?[]:["webgpu"])]:["scalar","simd"])
  .filter(value=>selected("AW_BACKENDS",value));
const rounds=6;
const json=data=>JSON.stringify(data);
const sha=data=>createHash("sha256").update(data).digest("hex");
function site(dir){
  const content=fs.readFileSync(path.join(dir,"manifest.json"));
  const {version,abi,files,source_sha256}=JSON.parse(content);
  assert.equal(abi,1);
  for(const [name,entry] of Object.entries(files)){
    assert.equal(path.basename(name),name);
    const data=fs.readFileSync(path.join(dir,name));
    assert.equal(data.length,entry.bytes);
    assert.equal(sha(data),entry.sha256);
  }
  return {dir:path.resolve(dir),version,manifest:sha(content),source:source_sha256,files};
}
const sites=[site(a),site(b)];
assert.equal(sites[0].source,sites[1].source,"caller changed");
function task(n,batch,depth,output="summary"){
  return {...workloads.build(n,batch,depth),output,shots:128};
}
const grid=[
  ["angles",task(6,1,240),144],
  ["scan",task(6,1,240),144],
  ["batch",task(12,8,30),48],
  ["full",task(16,1,0,"amplitudes"),32],
  ["resume",task(16,1,0,"checkpoint"),12]
];
const cases=grid.filter(([name])=>selected("AW_CASES",name)).map(([name,task,count])=>{
  const samples=Number(process.env.AW_SAMPLES||count);
  assert(Number.isSafeInteger(samples)&&samples>=5);
  return {name,task,samples,warmup:Math.min(16,samples)};
});

// This function runs identically in Node and in the test page. The timed
// section includes the public invocation and result decoding. No rendering.
async function run({variant,work,dir,browser}){
  const {name,task,samples,warmup}=work;
  const {bytes,openModule,decode,inspect}=await import(dir+"core.mjs");
  const inputs=Array.from({length:name==="scan"?17:1},(_,i)=>{
    const t=structuredClone(task);
    if(name==="scan")t.program.gates[0].angle=-.75+i/32;
    return bytes(t);
  });
  const stage=performance.now();
  let app,core,previous,tick=0;
  if(browser){
    const {createAether}=await import(dir+"aether.js");
    app=await createAether({backend:variant,threads:2,allowFallback:false});
  }else{
    const {readFileSync}=await import("node:fs");
    core=await openModule(readFileSync(new URL(dir+variant+".wasm")));
  }
  const loadMs=performance.now()-stage;
  const times=[],records=[],checks=[];
  let firstMs;
  const mark=async data=>{
    const output=await crypto.subtle.digest("SHA-256",data);
    return Array.from(new Uint8Array(output),n=>n.toString(16).padStart(2,"0")).join("");
  };
  try{
    for(let i=-warmup;i<samples;i++){
      // Keep each repeated FP32 evolution within the original short-chain
      // envelope. A longer timing run must not relax the norm check.
      if(name==="resume"&&i>0&&i%12===0){
        if(app)app.reset();
        previous=undefined;tick=0;
      }
      const raw=inputs[(i+warmup)%inputs.length];
      const start=performance.now();
      let r;
      if(browser)r=await app[name==="resume"?"step":"simulate"](raw);
      else{
        const meta=inspect(core,raw);
        const v=core.invoke(raw,{capacity:meta.reply+meta.saved,previous,tick});
        r=decode(v.output);
        if(name==="resume"){previous=v.checkpoint;tick++;}
      }
      const ms=performance.now()-start;
      if(i===-warmup)firstMs=ms;
      if(r.rows.length!==task.batch||r.rows.some(row=>!(Math.abs(row.norm-1)<=1e-5)||row.counts[0]+row.counts[1]!==task.shots))
        throw Error("invalid result");
      if(browser){
        const m=r.metrics;
        if(m.fallback||m.selected!==variant||m.wasmLive||m.peakBound>task.budget||
           variant==="threads"&&m.lanes!==2||variant==="webgpu"&&(!m.dispatches||!m.submits||
           name==="resume"&&i>=0&&(i===0||i%12!==0)&&!m.resident))throw Error("backend contract violated");
        if(i>=0)records.push(m);
      }else if(core.memory().live)throw Error("live allocations");
      if(i>=0){
        times.push(ms);
        checks.push(r.rows);
      }
      if(i===samples-1){
        if(r.amplitudes)checks.push(await mark(r.amplitudes));
        if(name==="resume")checks.push(await mark(app?app.snapshot():previous));
      }
    }
    const diagnostics=app?app.diagnostics():core.memory();
    if(variant==="webgpu"&&diagnostics.gpu?.isFallbackAdapter!==false)throw Error("unverified GPU");
    return {loadMs,firstMs,times,records,diagnostics,signature:await mark(bytes(checks))};
  }finally{
    if(app){
      await app.dispose();
      const d=app.diagnostics();
      if(!d.closed||d.gpu||d.children||d.queued||d.wasm.length)throw Error("unfinished disposal");
    }else core.close();
  }
}
function stats(values){
  const sorted=[...values].sort((a,b)=>a-b);
  const at=q=>sorted[Math.ceil(q*sorted.length)-1];
  const mean=values.reduce((a,b)=>a+b)/values.length;
  return {n:sorted.length,p50:at(.5),p95:at(.95),p99:sorted.length>=1000?at(.99):null,
    mean,sd:Math.sqrt(values.reduce((s,x)=>s+(x-mean)**2,0)/values.length),callsPerSecond:1000/mean};
}
const rows=[];
async function pair(execute){
  for(const variant of backends)for(const work of cases){
    if(variant==="threads"&&work.task.batch<2)continue;
    if(variant==="webgpu"&&work.name==="scan")continue;
    const raw=[[],[]];
    for(let i=0;i<rounds;i++){
      for(const side of i%2?[1,0]:[0,1])raw[side].push(await execute(side,{variant,work,browser}));
      assert.equal(raw[0][i].signature,raw[1][i].signature,variant+" "+work.name+" output changed");
    }
    const [old,next]=raw.map(arm=>stats(arm.flatMap(r=>r.times)));
    const paired=raw[0].map((v,i)=>[stats(v.times),stats(raw[1][i].times)]);
    const p95Change=100*(next.p95/old.p95-1),throughputChange=100*(next.callsPerSecond/old.callsPerSecond-1);
    console.log(variant,work.name,"p50 ms",old.p50.toFixed(4),next.p50.toFixed(4),
                "p95 %",p95Change.toFixed(1),"calls/s %",throughputChange.toFixed(1));
    rows.push({variant,name:work.name,old,next,p95Change,throughputChange,paired,raw});
  }
}
let engine=process.version;
if(browser){
  const {serve,launch,host}=await import("./harness.cjs");
  const servers=[],contexts=[];
  const instance=await launch("chromium");
  try{
    engine="Chromium "+instance.version();
    for(const site of sites){
      const server=await serve(site.dir);
      servers.push(server);
      const context=await host(instance,server.origin);
      contexts.push(context);
      await context.page.goto(server.origin+"/_empty");
    }
    await pair((side,data)=>contexts[side].page.evaluate(run,{...data,dir:"./"}));
    for(const context of contexts)await context.finish();
  }finally{
    await instance.close();
    for(const server of servers)server.close();
  }
}else await pair((side,data)=>run({...data,dir:pathToFileURL(sites[side].dir+"/").href}));
assert(rows.length,"no matching workloads");
fs.writeFileSync(file,json({engine,os:os.version(),cpu:os.cpus()[0].model,arch:process.arch,rounds,
  clock:"performance.now() ms",order:"alternating AB BA",sites,cases,rows})+"\n");
