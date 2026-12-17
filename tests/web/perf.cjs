// Sequential benchmark. No simulator or timing loop runs on the UI thread.
// ENGINES=chromium node tests/web/perf.cjs PACKAGE OUT.json
// CPU_ONLY=1 skips WebGPU on a host without a hardware adapter.
const fs=require("node:fs"),path=require("node:path"),os=require("node:os");
const assert=require("node:assert/strict");
const {serve,host,write,matrix}=require("./harness.cjs");
const {sizes,MB,build,estimate,native,quantile}=require("./workloads.cjs");
const [pkg,out]=process.argv.slice(2);
const root=path.resolve(pkg);
const cpuOnly=process.env.CPU_ONLY==="1";
const scratch=fs.mkdtempSync(path.join(os.tmpdir(),"aw-perf-"));
const cases=[];
const grid=process.env.GRID?process.env.GRID.split(",").map(Number):sizes;
for(const n of grid){
  assert(Number.isInteger(n)&&n>=6&&n<=22);
  for(const batch of [1,n<=18?8:n<=20?4:2]){
    const task=build(n,batch);
    const bounds=estimate(task);
    const samples=process.env.SHORT?3:n>=22?9:n>=20?13:31;
    cases.push({n,batch,task,bounds,samples});
  }
}
// Separate waterfall without the overlap of instantiateStreaming. Browser
// code and OS caches may be warm, even on a new application instance.
async function waterfall(){
  const {openModule}=await import("./core.mjs");
  const results=[];
  for(const variant of ["scalar","simd"]){
    const start=performance.now();
    const data=await (await fetch("./"+variant+".wasm",{cache:"no-store"})).arrayBuffer();
    const network=performance.now();
    const mod=await WebAssembly.compile(data);
    const compiled=performance.now();
    const core=await openModule(mod);
    const ready=performance.now();
    core.close();
    results.push({variant,bytes:data.byteLength,downloadMs:network-start,compileMs:compiled-network,
      initAndLinkMs:ready-compiled,abiInitMs:core.meta.initMs});
  }
  return results;
}
async function start({backend,cpuOnly}){
  const {createAether}=await import("./aether.js");
  const now=performance.now();
  globalThis.client=await createAether({backend,threads:2,webgpu:!cpuOnly,allowFallback:false,timeout:90000});
  const ready=performance.now();
  let calibration;
  if(backend==="auto"&&!cpuOnly)calibration=(await client.calibrate()).calibration;
  const d=client.diagnostics();
  return {backend,createMs:ready-now,readyMs:d.readyMs,manifestMs:d.manifestMs,
    calibrationMs:performance.now()-ready,calibration,wasm:d.wasm,gpu:d.gpu};
}
async function timed({task,repeats,reference,backend,step}){
  const entries=[];
  let maxRowError=0,maxCountError=0;
  if(step)client.reset();
  for(let i=0;i<repeats;i++){
    const t=performance.now();
    const r=await client[step?"step":"simulate"](task,{reuse:repeats});
    const wallMs=performance.now()-t,m=r.metrics;
    if(m.fallback || backend!=="auto"&&m.selected!==backend || r.rows.length!==task.batch ||
       m.wasmLive || m.peakBound>task.budget || m.selected==="webgpu" && !(m.dispatches && m.submits))
      throw Error("backend/shape/memory mismatch: "+JSON.stringify(m));
    if(step){
      if(Math.abs(r.norm-1)>1e-5 || client.diagnostics().tick!==i+1)throw Error("checkpoint drift");
      if(backend==="webgpu" && i>=2 && (!m.resident||m.uploadBytes))throw Error("lost residency");
    }else{
      r.rows.forEach(({p0,p1,z,counts,norm},j)=>{
        const b=reference[j];
        maxRowError=Math.max(maxRowError,Math.abs(z-b.z),Math.abs(p0-b.p0),Math.abs(p1-b.p1),Math.abs(norm-b.norm));
        maxCountError=Math.max(maxCountError,Math.abs(counts[1]-b.counts[1]));
        if(counts[0]+counts[1]!==task.shots)throw Error("incomplete sample");
      });
      if(!(maxRowError<=5e-6 && maxCountError<=2))throw Error("sampling mismatch: "+maxRowError+" / "+maxCountError);
      if(m.selected==="webgpu"&&m.readbackBytes>=task.batch*2**task.program.qubits*8)
        throw Error("read back all amplitudes in summary mode");
    }
    entries.push({...m,wallMs});
  }
  const release=client.diagnostics();
  const peakPages=release.wasm.reduce((s,v)=>s+v.pages,0);
  return {entries,maxRowError,maxCountError,peakPages,children:release.children};
}
function summarize({entries,peakPages,children,...errors},task){
  const [first,...rest]=entries;
  const metrics=rest.at(-1);
  const {selected,reason,cost,wasmPeak,peakBound,deviceBytes,allocations,dispatches,submits,
    readbackBytes,uploadBytes,lanes,resident,planHit}=metrics;
  const stages={};
  for(const k of ["wallMs","elapsedMs","planMs","postMs","deviceRoundtripMs","encodeMs","submitMs",
    "queueWaitMs","mapMs","copyMs"]){
    if(rest.every(r=>Number.isFinite(r[k])))stages[k]=quantile(rest.map(r=>r[k]));
  }
  const seconds=rest.reduce((s,v)=>s+v.wallMs/1000,0);
  assert(seconds>0,"timer resolution too low");
  return {selected,reason,cost,firstMs:first.wallMs,firstUpload:first.uploadBytes,stages,wasmPeak,peakBound,
    peakPages,children,deviceBytes,allocations,dispatches,submits,readbackBytes,uploadBytes,lanes,resident,planHit,
    ...errors,statesPerSecond:task.batch*rest.length/seconds};
}
async function watch(){
  globalThis.longTasks=[];
  if(!PerformanceObserver.supportedEntryTypes?.includes("longtask"))return false;
  globalThis.observer=new PerformanceObserver(list=>longTasks.push(...list.getEntries().map(v=>v.duration)));
  observer.observe({type:"longtask"});return true;
}
async function finish(){
  await client.dispose();
  const d=client.diagnostics();
  if(!d.closed||d.queued||d.gpu||d.wasm.length||d.children)throw Error("pending resources");
  globalThis.client=null;
}
async function frames(page,origin){
  await page.goto(origin+"/mote/");
  await page.waitForFunction(()=>+document.querySelector("#ticks").textContent>=4);
  const stages=[];
  for(const mode of ["live","low","paused"]){
    if(mode!=="live")await page.click(mode==="low"?"#low":"#pause");
    await page.waitForTimeout(250);
    const {frame,tick,...result}=await page.evaluate(async mode=>{
      const canvas=document.querySelector("#stage"),count=document.querySelector("#ticks");
      const frame=[],tick=[],start=performance.now(),first=+canvas.dataset.frame,steps=+count.textContent;
      const observer=new MutationObserver(records=>{
        for(const r of records)(r.target===canvas?frame:tick).push(performance.now()-start);
      });
      observer.observe(canvas,{attributes:true,attributeFilter:["data-frame"]});
      observer.observe(count,{childList:true});
      await new Promise(done=>setTimeout(done,mode==="paused"?1000:3600));
      observer.disconnect();
      return {frame,tick,ms:performance.now()-start,frames:+canvas.dataset.frame-first,
        ticks:+count.textContent-steps,renderer:document.querySelector("#render").textContent};
    },mode);
    const intervals=a=>a.length<2?null:quantile(a.slice(1).map((v,i)=>v-a[i]));
    const fps=result.frames*1000/result.ms,hz=result.ticks*1000/result.ms;
    if(mode==="paused")assert.equal(result.frames+result.ticks,0);
    else assert(fps>0&&hz>0);
    stages.push({mode,...result,fps,hz,frameMs:intervals(frame),tickMs:intervals(tick)});
  }
  return stages;
}
(async()=>{
  assert(os.totalmem()>=4*1024*MB,"insufficient host test budget");
  console.log("tasks",cases.length,"max estimate (B)",Math.max(...cases.map(v=>Math.max(v.bounds.cpu,v.bounds.device,v.bounds.twoWorkers))));
  const server=await serve(path.join(root,"public"));
  try{
    const rows=cases.map(({task,samples,n,batch,bounds})=>{
      const {stats,rows}=native(root,scratch,task,samples+1);
      return {n,batch,depth:task.program.gates.length,shots:task.shots,bounds,native:{reference:rows,
        firstMs:stats.entryMs[0],rssBytes:stats.rssBytes,entryMs:quantile(stats.entryMs.slice(1))}};
    });
    const report=await matrix(async(browser,engine)=>{
      const h=await host(browser,server.origin);
      const p=h.page,init=[],residence=[],measurements=structuredClone(rows);
      await p.goto(server.origin+"/lab/_empty");
      const loading=await p.evaluate(waterfall);
      const supportsLongTask=await p.evaluate(watch);
      for(const backend of ["scalar","simd","threads",...(cpuOnly?[]:["webgpu"]),"auto"]){
        init.push(await p.evaluate(start,{backend,cpuOnly}));
        for(const [i,{task,samples,n,batch}] of cases.entries()){
          if(backend==="threads"&&batch<2)continue;
          const reference=rows[i].native.reference;
          const measured=await p.evaluate(timed,{backend,task,repeats:samples+1,reference});
          const result=summarize(measured,task);
          measurements[i][backend]=result;
          console.log(engine,backend,n+"q",batch+"x",result.selected,"p50",result.stages.wallMs.p50.toFixed(2));
        }
        if(["scalar","simd","webgpu"].includes(backend)){
          for(const n of [6,16]){
            const task={...build(n),output:"checkpoint",shots:128};
            task.program.gates=[{op:"ry",q:[0],angle:.15},{op:"cx",q:[0,n-1]}];
            estimate(task);
            const result=summarize(await p.evaluate(timed,{backend,step:true,task,repeats:17}),task);
            residence.push({backend,n,...result});
          }
        }
        await p.evaluate(finish);
        if(out)write(out+".partial",{engine,loading,init,measurements,residence});
      }
      const longTasks=await p.evaluate(()=>{globalThis.observer?.disconnect();return globalThis.longTasks;});
      const rendering=await frames(p,server.origin);
      await h.finish();
      return {measurements,residence,init,loading,supportsLongTask,longTasks,rendering};
    },"chromium");
    write(out,report);
    if(out)fs.unlinkSync(out+".partial");
  }finally{server.close();}
})().catch(e=>{console.error(e);process.exitCode=1;}).finally(()=>fs.rmSync(scratch,{force:true,recursive:true}));
