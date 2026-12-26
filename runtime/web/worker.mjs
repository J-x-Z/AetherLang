// One owner per worker. Nested workers receive disjoint intervals of the
// same batch; no SharedArrayBuffer, ambient credentials or shared heap.
import {openModule,inspect,bytes,decode,integer,failure,ensure,clock,simdAvailable,MB} from "./core.mjs";
const acceleration = () => import("./gpu.mjs");
const cores = new Map(), pool = [];
let cfg, gpu, moduleVariant, initial, shader, unavailable, calibration, serial=0;

function asset(name) {
  if(cfg.inline) {
    ensure(Object.hasOwn(cfg.inline,name),"LOAD","missing inline "+name);
    return Uint8Array.from(atob(cfg.inline[name]),c=>c.charCodeAt(0));
  }
  return fetch(new URL(name,cfg.root),{credentials:"omit"}).then(res=>{
    ensure(res.ok,"LOAD",name+" returned HTTP "+res.status);
    return res;
  });
}
async function cpu(variant) {
  if(cores.has(variant))return cores.get(variant);
  ensure(variant==="scalar" || (cfg.simd && simdAvailable()),"NO_SIMD","no usable SIMD module");
  const start=clock();
  const source=initial && variant===moduleVariant ? initial : await asset(cfg.playground?"playground.wasm":variant+".wasm");
  const fetchMs=clock()-start;
  let core;
  try { core=await openModule(source,cfg); }
  catch (e) {throw failure(e instanceof WebAssembly.LinkError?"CAPABILITY":"LOAD",
    variant+" module: "+e.message);}
  core.meta.fetchMs=fetchMs;
  if(cfg.quantum) {
    const check=single(2);
    const answer=decode(core.invoke(check).output);
    ensure(Math.abs(answer.p1-.5)<1e-6 && answer.counts[0]+answer.counts[1]===32,
           "NUMERIC","CPU self-test failed");
  }
  cores.set(variant,core);
  return core;
}
function single(n) {
  return bytes({version:1,requires:"state",precision:32,batch:1,shots:32,seed:101,
    axis:n-1,budget:cfg.budget,work:536870912,output:"summary",
    program:{qubits:n,gates:[{op:"h",q:[0]},{op:"cx",q:[0,n-1]}]}});
}

function releaseGpu(){
  gpu?.close();gpu=null;calibration=null;
}
async function executeGpu(core,input,info,opts) {
  const prep=clock();
  const previous=opts.previous||new Uint8Array();
  const plan=core.invoke(input,{op:1,capacity:64+48*info.depth,previous,tick:opts.tick}).output;
  const start=clock();
  const {data,metrics}=await gpu.run(plan,{budget:info.budget,previous,
    fault:cfg.test?opts.fault:null,split:cfg.test&&opts.split});
  const finish=clock();
  const result=core.invoke(input,{op:2,capacity:info.reply+info.saved,previous:data,tick:opts.tick});
  gpu.accept(result.checkpoint);
  return {...result,metrics:{...metrics,planMs:start-prep,postMs:clock()-finish}};
}
async function prepareGpu(core) {
  if(gpu)return;
  ensure(cfg.webgpu,"NO_GPU","WebGPU is disabled or absent from this build");
  if(unavailable)throw failure("NO_GPU",unavailable);
  try {
    ensure(globalThis.navigator?.gpu,"NO_GPU","WebGPU is unavailable in this Worker");
    const {openGpu}=await acceleration();
    if(!shader){
      const resource=await asset("statevector.wgsl");
      shader=resource instanceof Uint8Array?new TextDecoder().decode(resource):await resource.text();
    }
    try {gpu=await openGpu(shader,{inject:cfg.test && cfg.inject});}
    catch(e){throw typeof e.code==="string"?e:failure("NO_GPU",e.message);}
    // Independent of requested task, timing and draw streams.
    const input=single(6);
    const info=inspect(core,input);
    const answer=decode((await executeGpu(core,input,info,{})).output);
    ensure(Math.abs(answer.p1-.5)<1e-6 && Math.abs(answer.norm-1)<1e-6,
           "NUMERIC","WebGPU Bell self-test failed");
  }catch(e){
    unavailable=e.message;
    releaseGpu();throw e;
  }
}
// Pair work, not the wall time of a single dispatch, is the scale
// variable. Control masks skip half the matrix applications. The final
// reduction and initialization each require a pass over the vector.
function pairWork(info) {
  return info.batch*2**info.qubits*(2+info.depth-.5*info.controlled);
}
function calibrationInput(n,budget) {
  const gates=[];
  for(let i=0;i<6;i++){
    gates.push({op:i%2?"ry":"rx",q:[i],angle:.47+i*.13},
      {op:"h",q:[n-1-i]},{op:"cx",q:[i,n-1-i]});
  }
  return bytes({version:1,requires:"state",precision:32,batch:1,shots:32,seed:181,
    axis:0,budget,work:536870912,output:"summary",program:{qubits:n,gates}});
}
async function calibrate(core,budget=cfg.budget) {
  if(calibration)return calibration;
  const init=clock();
  await prepareGpu(core);
  const startup=clock()-init;
  const measure=async input=>{
    const info=inspect(core,input);
    // Warm both paths, then average several operations per clock sample.
    // Short dispatches often sit below a browser timer quantum.
    const reference=decode(core.invoke(input).output);
    const test=decode((await executeGpu(core,input,info,{})).output);
    ensure(Math.abs(reference.z-test.z)<=2e-6,"NUMERIC","WebGPU calibration mismatch");
    const loops=info.qubits<10?64:2;
    const host=clock();
    for(let i=0;i<loops;i++)core.invoke(input);
    const cpuMs=Math.max(.001,(clock()-host)/loops);
    const times=[];
    for(let i=0;i<3;i++){
      const t=clock();
      for(let j=0;j<3;j++)await executeGpu(core,input,info,{});
      times.push((clock()-t)/3);
    }
    const gpuMs=Math.max(.01,times.sort((a,b)=>a-b)[1]);
    return {n:info.qubits,depth:info.depth,work:pairWork(info),cpuMs,gpuMs};
  };
  const n=budget>=13*MB?18:16;
  ensure(budget>=10*MB,"BUDGET","insufficient calibration headroom");
  const small=await measure(single(6)),large=await measure(calibrationInput(n,budget));
  calibration={small,large,startup,totalMs:clock()-init};
  return calibration;
}
async function choose(core,variant,info,opts) {
  const forced=opts.backend||"auto";
  const decision=(selected,reason,cost=null)=>({selected,reason,cost,requested:forced,fallback:false});
  if(forced!=="auto")return decision(forced,"forced");
  if(info.mode||info.precision!==32)return decision(variant,"exact CPU capability required");
  const work=pairWork(info), reuse=Math.max(1,opts.reuse||1);
  const lanes=Math.min(info.batch,cfg.threads);
  const parallelOK=lanes>1 && typeof Worker!=="undefined" && info.output===0 &&
    info.peak+(lanes-1)*8*MB<=info.budget && !Object.keys(cfg.host).length;
  const cold=!gpu;
  const cpuOnly=reason=>parallelOK && work>=250000 && (pool.length||work*reuse>=4000000)
    ?decision("threads",reason+"; independent batch parallelism"):decision(variant,reason);
  if(!cfg.webgpu||unavailable)return cpuOnly(unavailable||"GPU disabled");
  if(info.gpuPeak>info.budget*.9 || info.budget<10*MB)return cpuOnly("preserve device allocation headroom");
  if(work<65536 || info.shots*info.batch>work*8)return cpuOnly("small or sampling-dominated task");
  if(cold && (opts.latencyMs<=16 || work*reuse<4000000))return cpuOnly("avoid cold adapter latency");
  const {small,large}=await calibrate(core,info.budget);
  const scale=Math.max(0,(work-small.work)/(large.work-small.work));
  // sv_compile_f32 returns two FP32 masses per 64-lane stripe. Full
  // states and checkpoints include those masses as well as amplitudes.
  let stripes=1;
  while(stripes<1024 && 128*stripes<2**info.qubits && 2*stripes*info.batch<=65535)stripes*=2;
  const read=8*stripes*info.batch+(info.output===0?0:info.stateBytes);
  const upload=opts.previous?.length && !gpu.holds(opts.previous) ? info.stateBytes : 0;
  const shots=info.batch*info.shots/1e6;
  const cpuMs=small.cpuMs+Math.max(.001,large.cpuMs-small.cpuMs)*scale+shots;
  // Use the absolute cost at scale when the two measurements are tied.
  // A tiny or negative timing delta must never imply infinite throughput.
  // The mapped range is copied out before unmap, then copied into
  // aw_prior for reduction and validation. Keep read as the API byte
  // count, but account for both copies in the transfer-time estimate.
  const gpuMs=small.gpuMs+Math.max(large.gpuMs*.25,large.gpuMs-small.gpuMs)*scale+
    .004*Math.max(0,info.depth-large.depth)+(2*read+upload)/(4*MB)+shots;
  const parallelMs=parallelOK?cpuMs/lanes+.1+(pool.length?0:4/reuse):null;
  const cost={cpuMs,gpuMs,parallelMs,work,read,upload,cold};
  if(parallelOK && parallelMs<Math.min(cpuMs,gpuMs))
    return decision("threads","calibrated independent batch",cost);
  if(gpuMs<cpuMs)return decision("webgpu","calibrated GPU advantage",cost);
  return decision(variant,"calibrated CPU cost",cost);
}

function transfer(r) {
  return [...new Set([r.output,r.checkpoint,...(r.events||[]).map(e=>e.data)]
    .filter(a=>a instanceof Uint8Array).map(a=>a.buffer))];
}
function notify(child,packet) {
  return new Promise((resolve,reject)=>{
    const fail=e=>{cleanup();reject(failure("THREAD",e.message||"batch worker failed"));};
    const accept=e=>{
      if(e.data.id!==packet.id)return;
      cleanup();
      if(e.data.error)reject(failure(e.data.error.code,e.data.error.message,e.data.error.details));
      else resolve(e.data.value);
    };
    function cleanup(){
      child.removeEventListener("message",accept);child.removeEventListener("error",fail);
    }
    child.addEventListener("message",accept);
    child.addEventListener("error",fail);
    try{child.postMessage(packet);}catch(e){fail(e);}
  });
}
function endPool(){
  for(const child of pool)child.terminate();
  pool.length=0;
}
async function parallel(core,variant,input,info,opts) {
  const lanes=Math.min(cfg.threads,info.batch);
  ensure(lanes>1 && typeof Worker!=="undefined" && !info.output && !info.mode,
         "NO_THREADS","need nested workers and a summary batch of two or more independent states");
  ensure(info.peak+(lanes-1)*8*MB<=info.budget,"BUDGET","insufficient memory for additional workers");
  ensure(!Object.keys(cfg.host).length,"CAPABILITY","batch execution requires pure compute");
  try {
    while(pool.length<lanes-1) {
      const child=new Worker(self.location.href,{type:cfg.inline?"classic":"module",name:"aether-lane"});
      pool.push(child);
      await notify(child,{id:++serial,kind:"boot",cfg:{...cfg,inline:null,threads:1,webgpu:false},
        module:core.module,variant});
    }
    const output=new Uint8Array(info.reply);
    const results=await Promise.all(Array.from({length:lanes},async (_,i)=>{
      const first=Math.floor(i*info.batch/lanes);
      const items=Math.floor((i+1)*info.batch/lanes)-first;
      const conf={first,items,tick:opts.tick,capacity:64+48*items};
      if(i<lanes-1)return notify(pool[i],{id:++serial,kind:"lane",input,opts:conf});
      return core.invoke(input,conf);
    }));
    let at=64;
    output.set(results[0].output.subarray(0,64));
    new Float64Array(output.buffer,0,8)[3]=info.batch;
    for(const r of results){
      output.set(r.output.subarray(64),at);at+=r.output.length-64;
    }
    ensure(at===output.length,"CORRUPT","missing batch rows");
    return {output,checkpoint:new Uint8Array(),events:[],metrics:{lanes,variant}};
  } catch(e){endPool();throw e;}
}

function diagnostics() {
  return {variant:moduleVariant,wasm:[...cores].map(([variant,c])=>({variant,...c.meta,...c.memory()})),
    gpu:gpu?.diagnostics()||null,calibration,unavailable,children:pool.length,isolated:!!self.crossOriginIsolated,
    taskCount:serial};
}
async function execute(kind,input,opts) {
  const start=clock(), requested=opts.backend||"auto";
  const variant=(requested==="scalar" || requested==="simd")?requested:moduleVariant;
  let core;
  try{core=await cpu(variant);}
  catch(e){
    if(!opts.allowFallback || variant==="scalar")throw e;
    core=await cpu("scalar");
  }
  const actual=cores.get("scalar")===core?"scalar":"simd";
  const tick=opts.tick||0;
  let decision={requested,selected:actual,reason:"application ABI",fallback:variant!==actual};
  let r,info;
  if(kind==="call" || kind==="lane"){
    ensure(!["threads","webgpu"].includes(requested),"UNSUPPORTED","the raw byte API executes in Wasm");
    r=core.invoke(input,opts);
  } else if(kind==="restore"){
    ensure(cfg.quantum,"UNSUPPORTED","this application has no quantum role");
    r=core.invoke(input,{op:4,previous:opts.previous,tick,capacity:64});
  } else {
    ensure(cfg.quantum,"UNSUPPORTED","this application has no quantum role");
    info=inspect(core,input);
    if(kind==="inspect")return {info,diagnostics:diagnostics()};
    if(opts.commit)ensure(info.output===2,"INVALID","step requires checkpoint output");
    if(opts.previous?.length)ensure(info.output===2,"CORRUPT","a previous state needs checkpoint output");
    const args={capacity:info.reply+info.saved,previous:opts.previous,tick};
    try {
      decision=await choose(core,actual,info,opts);
      if(decision.selected==="webgpu"){
        ensure(info.mode===0 && info.precision===32,"PRECISION","WebGPU requires an explicit FP32 state request");
        ensure(info.gpuPeak<=info.budget,"BUDGET","insufficient memory for device staging and readback");
        await prepareGpu(core);
        r=await executeGpu(core,input,info,opts);
      } else if(decision.selected==="threads"){
        r=await parallel(core,actual,input,info,opts);
      } else {
        decision.selected=actual;
        decision.fallback=actual!==variant;
        r=core.invoke(input,args);
      }
    } catch(e){
      if(decision.selected==="webgpu" || e.code==="DEVICE_LOST")releaseGpu();
      // No replay of host effects, measurements, invalid inputs or numerical
      // failures. Only the pure unitary task can reuse its last saved AVS1.
      const recoverable=["NO_GPU","GPU_LIMIT","GPU_MEMORY","SHADER","SUBMIT","DEVICE_LOST",
         "DEVICE","THREAD","NO_THREADS","PRECISION"].includes(e.code);
      if(!opts.allowFallback || !recoverable || info.mode || Object.keys(cfg.host).length)throw e;
      decision={...decision,selected:actual,fallback:true,reason:e.code+": "+e.message};
      r=core.invoke(input,args);
    }
  }
  const metrics={...decision,...r.metrics,elapsedMs:clock()-start,peakBound:!info?undefined:
    decision.selected==="webgpu"?info.gpuPeak:info.peak+((r.metrics?.lanes||1)-1)*8*MB,
    wasmPeak:core.memory().peak,wasmLive:core.memory().live};
  return {...r,metrics,diagnostics:diagnostics()};
}

let busy=false;
self.onmessage=async ({data})=>{
  const {id,kind,input,opts={}}=data;
  if(busy){self.postMessage({id,error:{code:"BUSY",message:"request already running"}});return;}
  busy=true;
  try {
    let value;
    if(kind==="boot"){
      ensure(!cfg,"STALE","already initialized");
      cfg=data.cfg;
      initial=data.module;
      if(cfg.strictSimd)ensure(simdAvailable(),"NO_SIMD","SIMD unavailable in this Worker");
      moduleVariant=data.variant||((!cfg.defaultScalar && cfg.simd && simdAvailable())?"simd":"scalar");
      try{await cpu(moduleVariant);}
      catch(e){
        if(moduleVariant==="scalar" || cfg.strictSimd || initial)throw e;
        moduleVariant="scalar";await cpu(moduleVariant);
        cfg.simdReason=e.message;
      }
      value=diagnostics();
      if(cfg.simdReason)value.simdReason=cfg.simdReason;
    } else if(kind==="dispose"){
      endPool();
      releaseGpu();
      for(const item of cores.values())item.close();
      cores.clear();value=diagnostics();
    } else if(kind==="diagnostics"){
      value=diagnostics();
    } else if(kind==="probe"){
      ensure(cfg.quantum,"UNSUPPORTED","no GPU task adapter");
      await prepareGpu(await cpu(moduleVariant));value=diagnostics();
    } else if(kind==="calibrate"){
      ensure(cfg.quantum,"UNSUPPORTED","no GPU task adapter");
      await calibrate(await cpu(moduleVariant));value=diagnostics();
    } else {
      value=await execute(kind,input,opts);
    }
    self.postMessage({id,value},transfer(value));
  } catch(e) {
    self.postMessage({id,error:{code:typeof e.code==="string"?e.code:"EXECUTION",
      message:e.message||String(e),details:e.details},diagnostics:diagnostics()});
  } finally {busy=false;}
};
