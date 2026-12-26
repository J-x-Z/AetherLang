// Standalone ESM entry. No framework, DOM, remote endpoint or build tool.
import {bytes,integer,clock,ensure,failure,decode,MB,MAX_BYTES} from "./core.mjs";
const backends = ["auto","scalar","simd","threads","webgpu"];
const isBackend = b=>ensure(backends.includes(b),"INVALID","unknown backend "+b);
function own(data){return new Uint8Array(bytes(data));}
const abortError = reason => failure("CANCELLED",reason||"request cancelled");

export async function createAether(options={}) {
  ensure(typeof Worker!=="undefined" && options.worker!==false,"NO_WORKER",
    "Aether needs a dedicated Worker. Enable Workers in this page's CSP or use the bounded core API in a host Worker.");
  const start=clock(), embedded=options.bundle;
  const location=options.manifest || new URL("./manifest.json",import.meta.url);
  const base=new URL(location,import.meta.url);
  const root=new URL(options.root||"./",base).href;
  let manifest;
  if(embedded)manifest=embedded.manifest;
  else {
    const response=await fetch(base,{credentials:"omit"});
    ensure(response.ok,"LOAD","manifest returned HTTP "+response.status);
    manifest=await response.json();
  }
  ensure(manifest.schema==="aether.web/1" && manifest.abi===1 &&
    manifest.files?.["scalar.wasm"] && manifest.files?.["worker.mjs"],"VERSION","unsupported Web manifest");
  const backend=options.backend||"auto";
  isBackend(backend);
  const manifestMs=clock()-start;
  const budget=integer(options.budget??(options.module==="playground"?32:256)*MB,"budget",MAX_BYTES);
  const seed=integer(options.seed??42,"seed");
  const limit=integer(options.queueLimit??4,"queue limit",128);
  const timeout=integer(options.timeout??(options.module==="playground"?3000:30000),"timeout",600000);
  const host=options.host||{}, grants={};
  for(const name of ["log","request","present","write"]) {
    if(host[name]!==undefined) {
      ensure(typeof host[name]==="function","INVALID","expected event function for "+name);
      grants[name]=true;
    }
  }
  if(host.files){
    let total=0;
    ensure(host.files.length<=128,"BUDGET","too many virtual files");
    grants.files=Array.from(host.files,item=>{
      const data=bytes(item);total+=data.length;
      ensure(total<=budget/4,"BUDGET","file capability exceeds quota");return own(data);
    });
  }
  if(host.clock)grants.clock={step:host.clock.step};
  if(host.random)grants.random=true;
  const workers=options.threads===true?2:options.threads===false?1:options.threads??(backend==="threads"?2:1);
  const cfg={root,inline:embedded?.assets,host:grants,budget,simd:options.simd!==false && !!manifest.files["simd.wasm"],
    threads:integer(workers,"worker count",4),webgpu:options.webgpu!==false && !!manifest.files["statevector.wgsl"],
    quantum:manifest.profile==="quantum",strictSimd:backend==="simd",test:options.test===true,inject:options.inject};
  ensure(cfg.threads>0 && timeout>0,"INVALID","worker count and timeout must be positive");
  cfg.defaultScalar=backend==="scalar";
  ensure(!options.module||["application","playground"].includes(options.module),"INVALID","unknown module");
  if(options.module==="playground"){
    ensure(manifest.files["playground.wasm"],"LOAD","the compiler is absent from this package");
    ensure(!Object.keys(grants).length && budget<=32*MB && timeout<=5000,"CAPABILITY",
      "the editor requires a separate worker without host grants (max 32 MiB and 5000 ms)");
    cfg.playground=true;cfg.simd=false;cfg.quantum=false;cfg.webgpu=false;cfg.threads=1;
  }
  // A standalone page can contain both engines. Give each Worker only
  // its own assets, without mutating the shared embedded package.
  if(cfg.inline && manifest.files["playground.wasm"]){
    cfg.inline=Object.fromEntries(Object.entries(cfg.inline).filter(([name])=>
      (name==="playground.wasm")===!!cfg.playground));
  }
  if(backend==="simd")ensure(cfg.simd,"NO_SIMD","SIMD is disabled or not packaged");
  if(backend==="webgpu")ensure(cfg.webgpu,"NO_GPU","WebGPU is disabled or not packaged");
  if(backend==="threads")ensure(cfg.threads>1,"NO_THREADS","multiple Workers disabled");
  const url=embedded?URL.createObjectURL(new Blob([embedded.worker],{type:"text/javascript"})):new URL("worker.mjs",root);
  let worker=null, current=null, closed=false, paused=false, booted=false, bootTimer;
  let seq=0, state=null, tick=0, last=null, report={}, generation=0, completed=0, discarded=0;
  let onBoot, closing;
  const queue=[];
  function elapsed(job){return clock()-job.start;}
  function clean(job){
    clearTimeout(job.timer);
    if(job.signal)job.signal.removeEventListener("abort",job.abort);
  }
  function stop(){
    clearTimeout(bootTimer);
    generation++;
    worker?.terminate();worker=null;booted=false;
  }
  function rejectAll(err) {
    const jobs=current?[current,...queue]:queue.slice();
    current=null;queue.length=0;
    for(const job of jobs){clean(job);job.reject(err);}
  }
  function failedBoot(err){
    stop();
    if(onBoot){onBoot.reject(err);onBoot=null;}
    rejectAll(err);
  }
  function stopCurrent(e) {
    stop();
    if(current) {
      const job=current;current=null;clean(job);job.reject(e);
    } else if(onBoot) {onBoot.reject(e);onBoot=null;}
    dispatch();
  }
  function finish(data) {
    const job=current;
    if(!job || data.id!==job.id){discarded++;return;}
    current=null;
    clean(job);
    try {
      if(data.error){
        report=data.diagnostics||report;
        if(["TRAP","LEAK","EXECUTION"].includes(data.error.code))stop();
        throw failure(data.error.code,data.error.message,data.error.details);
      }
      const r=data.value;
      report=r.diagnostics||r;
      if(job.kind==="restore"){
        state=job.restore;tick=job.opts.tick;job.resolve(tick);
      } else if(job.kind==="inspect")job.resolve(r.info);
      else if(job.kind==="simulate" || job.kind==="call") {
        const result=job.kind==="simulate"?decode(r.output):{output:r.output};
        if(job.commit) {
          ensure(r.checkpoint.length>0,"INVALID","step requires checkpoint output");
          state=r.checkpoint;tick++;
        }
        last={...r.metrics,totalMs:elapsed(job),ticket:job.id};
        completed++;
        let delivered=0;
        for(const event of r.events||[]){
          try{host[event.type]?.(event.data,job.id);delivered++;}
          catch(e){
            // This event may already have changed the outside world. A
            // host exception never triggers a Worker restart or replay.
            throw failure("HOST_EFFECT",event.type+" callback failed after commit: "+String(e?.message||e),
              {committed:true,ticket:job.id,delivered,event:event.type});
          }
        }
        job.resolve({...result,metrics:{...last},checkpoint:job.commit?undefined:r.checkpoint});
      } else job.resolve(structuredClone(report));
    } catch(e){job.reject(e);}
    dispatch();
  }
  function boot() {
    if(worker||closed)return;
    const epoch=++generation;
    try {
      worker=new Worker(url,{type:embedded?"classic":"module",name:"aether-aw1"});
      worker.onmessage=({data})=>{
        if(epoch!==generation){discarded++;return;}
        if(data.id!==0){finish(data);return;}
        clearTimeout(bootTimer);
        if(data.error){failedBoot(failure(data.error.code,data.error.message));return;}
        report=data.value;booted=true;
        if(onBoot){onBoot.resolve();onBoot=null;}
        dispatch();
      };
      worker.onerror=e=>{
        if(epoch===generation) {
          const err=failure("WORKER",e.message||"Worker failed to start. Check same origin, JS MIME and CSP.");
          if(booted)stopCurrent(err);else failedBoot(err);
        }
      };
      worker.onmessageerror=()=>{if(epoch===generation)stopCurrent(failure("WORKER","message decoding failed"));};
      bootTimer=setTimeout(()=>failedBoot(failure("TIMEOUT","Worker initialization exceeded deadline")),timeout);
      worker.postMessage({kind:"boot",id:0,cfg});
    } catch(e){failedBoot(failure("WORKER",e.message));}
  }
  function dispatch(){
    if(current || closed || paused || !queue.length)return;
    if(!booted){boot();return;}
    const job=current=queue.shift();
    const previous=job.commit?state:job.restore;
    try{
      const packet={id:job.id,kind:job.kind,input:job.input,opts:{...job.opts,previous,
        tick:job.commit?tick:job.opts.tick}};
      // Retain the previous authoritative checkpoint until this ticket is
      // accepted. Only the private request buffer changes ownership.
      worker.postMessage(packet,job.input?[job.input.buffer]:[]);
    }catch(e){stopCurrent(e);}
  }
  function cancel(id,error=abortError()){
    if(!id || closed)return false;
    if(current && current.id===id){stopCurrent(error);return true;}
    const index=queue.findIndex(job=>job.id===id);
    if(index<0)return false;
    const [job]=queue.splice(index,1);
    clean(job);job.reject(error);
    if(!current && !booted && !queue.length && !onBoot)stop();
    return true;
  }
  function send(kind,input,opts={},commit=false) {
    const id=++seq;
    const promise=new Promise((resolve,reject)=>{
      ensure(!closed,"CLOSED","instance disposed");ensure(!paused,"PAUSED","instance paused");
      ensure(queue.length+(current?1:0)<limit+1,"BUSY","queue full");
      const selected=opts.backend||backend;
      if(commit)ensure(!opts.previous && opts.tick===undefined,"INVALID","step uses the committed state and clock");
      isBackend(selected);
      const ms=integer(opts.timeout??timeout,"timeout",600000);
      ensure(ms>0&&(!cfg.playground||ms<=5000),"TIMEOUT","invalid operation timeout");
      if(opts.latencyMs!==undefined)ensure(Number.isFinite(opts.latencyMs)&&opts.latencyMs>0,"INVALID","invalid latency target");
      if(opts.signal?.aborted)throw abortError();
      const conf={backend:selected,commit,allowFallback:opts.allowFallback??options.allowFallback??(selected==="auto"),
        seed:integer(opts.seed??seed,"seed"),tick:integer(opts.tick??0,"tick"),op:integer(opts.op??0,"operation"),
        capacity:integer(opts.capacity??65536,"capacity",budget),latencyMs:opts.latencyMs,
        reuse:integer(opts.reuse??1,"expected uses",1000000),
        fault:cfg.test?opts.fault:null,split:cfg.test?opts.split:false};
      const data=bytes(input);
      if(cfg.playground)ensure(data.length<=8192 && !opts.previous && conf.capacity<=65536,
        "BUDGET","the editor accepts up to 8192 source bytes, with 64 KiB for the result");
      ensure(data.length<=(kind==="simulate"||kind==="inspect"?65536:MB),"BUDGET","input too large");
      const prior=opts.previous?bytes(opts.previous):null;
      const pending=queue.reduce((n,j)=>n+j.input.byteLength+(j.restore?.byteLength||0),0);
      const retained=(state?.byteLength||0)+(current?.restore?.byteLength||0)+pending;
      ensure((prior?.length||0)<=budget/2 && retained+(prior?.length||0)+data.length<=budget,
        "BUDGET","checkpoint or pending input would exceed the instance budget");
      const job={id,kind,input:new Uint8Array(data),opts:conf,restore:prior?own(prior):null,commit,
        signal:opts.signal,start:clock(),resolve,reject};
      job.timer=setTimeout(()=>cancel(id,failure("TIMEOUT","request "+id+" timed out")),ms);
      if(job.signal){
        job.abort=()=>cancel(id);
        job.signal.addEventListener("abort",job.abort,{once:true});
      }
      queue.push(job);dispatch();
    });
    promise.id=id;
    return promise;
  }
  try{
    await new Promise((resolve,reject)=>{onBoot={resolve,reject};boot();});
    if(backend==="webgpu" && !options.allowFallback)await send("probe");
  }catch(e){stop();if(embedded)URL.revokeObjectURL(url);throw e;}
  const readyMs=clock()-start;
  return {
    manifest,
    call:(input,opts)=>send("call",input,opts),
    run(action,input,opts){
      if (action==="simulate" || action==="inspect")return send(action,input,opts);
      if (action==="run" || action==="call")return send("call",input,opts);
      throw failure("INVALID","unknown action "+action);
    },
    simulate:(input,opts)=>send("simulate",input,opts),
    inspect:input=>send("inspect",input),
    step:(input,opts)=>send("simulate",input,opts,true),
    probe:()=>send("probe"),
    calibrate:()=>send("calibrate"),
    diagnostics:()=>structuredClone({...report,manifestMs,readyMs,completed,discarded,last,
      generation,queued:queue.length,running:current?.id??null,closed,paused,tick,stateBytes:state?.length||0}),
    snapshot(){
      ensure(!closed,"CLOSED","instance disposed");
      ensure(state,"INVALID","no committed state");
      return state.slice();
    },
    observe(snapshot,task,opts={}) {
      const raw=bytes(snapshot);
      ensure(raw.length>=64,"CORRUPT","truncated AVS1 checkpoint");
      const tick=new DataView(raw.buffer,raw.byteOffset,32).getUint32(24,true);
      ensure(cfg.quantum,"UNSUPPORTED","this application has no quantum role");
      const ticket=send("call",task,{...opts,previous:raw,op:5,tick,capacity:65536,backend:opts.backend||"auto"});
      const rows=ticket.then(({output,metrics})=>{
        ensure(output.length>0 && output.length%64===0,"CORRUPT","invalid readout length");
        const data=new Float64Array(output.buffer,output.byteOffset,output.length/8);
        return {tick,metrics,rows:Array.from({length:data.length/8},(_,i)=>{
          const [x,y,z,purity,...joint]=data.subarray(8*i,8*i+8);
          return {x,y,z,purity,joint};
        })};
      });
      rows.id=ticket.id;
      return rows;
    },
    restore(snapshot,task,opts={}) {
      const raw=bytes(snapshot);
      ensure(raw.length>=64,"CORRUPT","truncated AVS1 checkpoint");
      const h=new DataView(raw.buffer,raw.byteOffset,32);
      ensure(h.getUint32(0,true)===0x31535641,"CORRUPT","bad checkpoint signature");
      return send("restore",task,{...opts,previous:raw,tick:h.getUint32(24,true)});
    },
    reset(){
      ensure(!closed,"CLOSED","instance disposed");
      ensure(!current&&!queue.length,"BUSY","cancel work before resetting");
      state=null;tick=0;
    },
    pause(){
      if(closed||paused)return;
      paused=true;
      if(current||!booted)stop();
      rejectAll(abortError("paused"));
    },
    resume(){ensure(!closed,"CLOSED","instance disposed");paused=false;},
    cancel,
    dispose(){
      if(closing)return closing;
      closed=true;paused=true;state=null;
      const idle=booted&&!current;
      rejectAll(failure("CLOSED","instance disposed"));
      closing=(async()=>{
        try{
          if(idle)await new Promise(resolve=>{
            const limit=setTimeout(resolve,750);
            worker.onmessage=({data})=>{
              if(data.id!==-1)return;
              if(data.value)report=data.value;
              clearTimeout(limit);resolve();
            };
            worker.postMessage({kind:"dispose",id:-1});
          });
        } finally {
          stop();
          if(embedded)URL.revokeObjectURL(url);
          report={...report,gpu:null,children:0,wasm:[]};
        }
      })();
      return closing;
    }
  };
}

// Decode qisac's verified observation prefix. Target is the first operand
// inside QISA and the second operand in portable two-wire JSON gates.
export function decodeKernel(output) {
  const data=bytes(output);
  ensure(data.byteLength>=16,"CORRUPT","missing editor response");
  const raw=new DataView(data.buffer,data.byteOffset,data.byteLength);
  const u=i=>raw.getUint32(i,true);
  if(!u(0)) {
    ensure(u(12)===data.length-16,"CORRUPT","truncated compiler diagnostic");
    const message=new TextDecoder("utf-8",{fatal:true}).decode(data.subarray(16));
    throw failure("COMPILE","editor.aeth:"+u(4)+":"+u(8)+": "+message,{line:u(4),column:u(8)});
  }
  ensure(u(0)===0x31495141 && u(4)===1 && u(8)>=1 && u(8)<=22 &&
    u(12)<=254 && data.length===16+24*u(12),"CORRUPT","invalid editor response");
  const ops=["","h","x","y","z","rx","ry","rz","cx","cz","swap"];
  const lines=[],gates=[],qubits=u(8);
  for(let i=16;i<data.length;i+=24){
    const op=u(i),a=u(i+4),b=u(i+8);
    ensure(op>=1 && op<=10 && a<qubits && (op<8 || b<qubits && b!==a),"CORRUPT","invalid gate");
    const gate={op:ops[op],q:op>=8?[b,a]:[a]};
    if(op>=5&&op<=7){
      gate.angle=raw.getFloat64(i+16,true);
      ensure(Number.isFinite(gate.angle),"NUMERIC","nonfinite rotation");
    }
    gates.push(gate);lines.push(u(i+12));
  }
  return {program:{qubits,gates},lines};
}

// Decode a checked workspace. A parameterized kernel keeps the established
// portable prefix format, including source lines and operand order.
export function decodePlayground(output) {
  const data=bytes(output);
  ensure(data.length>=16,"CORRUPT","short workspace response");
  const raw=new DataView(data.buffer,data.byteOffset,data.byteLength);
  const u=i=>raw.getUint32(i,true);
  if(u(0)===0x31495141)return {kind:"kernel",...decodeKernel(data)};
  if(u(0)===0x31455041){
    ensure(data.length>=24 && u(4)>0 && u(8)>0 && u(12)<=53 && u(20)<=24 &&
      data.length===24+u(12)+u(16)+u(20),"CORRUPT","invalid workspace diagnostic");
    const decoder=new TextDecoder("utf-8",{fatal:true});
    const end=24+u(12),start=end+u(20);
    let path,diagnostic,message;
    try {
      path=decoder.decode(data.subarray(24,end));
      diagnostic=decoder.decode(data.subarray(end,start));
      message=decoder.decode(data.subarray(start));
    }catch{throw failure("CORRUPT","invalid diagnostic encoding");}
    ensure(/^[A-Za-z_]\w{0,47}\.aeth$/.test(path) && /^[A-Z0-9_]{1,24}$/.test(diagnostic) &&
      message.length>0,"CORRUPT","invalid source diagnostic");
    const code=["NUMERIC","BUDGET"].includes(diagnostic)?diagnostic:"COMPILE";
    throw failure(code,path+":"+u(4)+":"+u(8)+": "+message,{path,line:u(4),column:u(8),diagnostic});
  }
  ensure(u(0)===0x31525041 && data.length===32 && u(4)>=1 && u(4)<=3 &&
    (u(8)===1||u(8)===2) && u(12)<=100000 && u(16)>=1 && u(16)<=8 &&
    u(20)>=u(16) && u(20)<=64,"CORRUPT","invalid scalar result");
  const checkedOnly=u(8)===2, value=raw.getFloat64(24,true);
  ensure(Number.isFinite(value) && (u(4)!==1 || Number.isInteger(value) && value>=-2147483648 && value<=2147483647) &&
    (u(4)!==3 || value===0 || value===1) && (checkedOnly?value===0 && !u(12):u(12)>0),
    "CORRUPT","invalid scalar value");
  return {kind:"pure",type:["","i32","f64","bool"][u(4)],checkedOnly,
    value:checkedOnly?null:u(4)===3?!!value:value,steps:u(12),modules:u(16),functions:u(20)};
}

// Optional. Importing the SDK never defines a custom element on its own.
export function defineAetherElement(tag="aether-runtime"){
  if(customElements.get(tag))return;
  customElements.define(tag,class extends HTMLElement {
    connectedCallback(){
      const epoch=this.epoch=(this.epoch||0)+1;
      createAether({manifest:new URL(this.getAttribute("manifest"),this.baseURI),
        backend:this.getAttribute("backend")||"auto"}).then(instance=>{
        if(epoch!==this.epoch||!this.isConnected){instance.dispose();return;}
        this.app=instance;this.dispatchEvent(new CustomEvent("aether-ready",{detail:instance}));
      },error=>{if(epoch===this.epoch)this.dispatchEvent(new CustomEvent("aether-error",{detail:error}));});
    }
    disconnectedCallback(){this.epoch++;this.app?.dispose();this.app=null;}
  });
}
