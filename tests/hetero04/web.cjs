// Called by tests/hetero04.py. One local page, one Worker, one backend at
// a time. No full-vector transfer through the automation protocol.
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const {serve,host,launch} = require("../web/harness.cjs");
const {build} = require("../web/workloads.cjs");
const [root,repeat] = process.argv.slice(2);
const samples = Number(repeat);
const cases = JSON.parse(fs.readFileSync(path.join(root,"cases.json")));
const report = {samples,init:{},records:[],unavailable:{},decisions:[]};
const persist = () => fs.writeFileSync(path.join(root,"web.json"),JSON.stringify(report,null,2)+"\n");
for (const {n,batch,task} of cases) assert.deepEqual(task,build(n,batch));

async function waterfall() {
  const {openModule}=await import("./core.mjs");
  const rows=[];
  for(const variant of ["scalar","simd"]) {
    const t=performance.now();
    const bytes=await (await fetch("./"+variant+".wasm",{cache:"no-store"})).arrayBuffer();
    const read=performance.now();
    const compiled=await WebAssembly.compile(bytes);
    const linked=performance.now();
    const mod=await openModule(compiled);
    const ready=performance.now();
    rows.push({variant,bytes:bytes.byteLength,loadMs:read-t,compileMs:linked-read,
      linkInitMs:ready-linked,abiInitMs:mod.meta.initMs});
    mod.close();
  }
  return rows;
}
async function begin({backend,webgpu}) {
  const {createAether}=await import("./aether.js");
  const start=performance.now();
  try {
    globalThis.client=await createAether({backend,webgpu,threads:1,budget:352*1048576,
      allowFallback:false,timeout:90000});
  } catch(e) {
    if(backend==="webgpu" && e.code==="NO_GPU")return {unavailable:e.message};
    throw e;
  }
  const ready=performance.now();
  if (webgpu && backend==="auto")await client.calibrate();
  const d=client.diagnostics();
  if(d.gpu?.isFallbackAdapter || d.children)throw Error("unexpected software GPU or extra Worker");
  return {backend,createMs:ready-start,readyMs:d.readyMs,manifestMs:d.manifestMs,
          calibrationMs:performance.now()-ready,calibration:d.calibration,wasm:d.wasm,gpu:d.gpu,
          isolated:crossOriginIsolated};
}
async function finish() {
  await client.dispose();
  const d=client.diagnostics();
  if(!d.closed || d.children || d.queued || d.gpu || d.wasm.length)throw Error("unfinished Worker");
  globalThis.client=null;
}

async function measure({job,backend,samples,mode}) {
  const {n,batch,expected}=job;
  const task=structuredClone(job.task),stateful=mode==="checkpoint";
  task.output=mode;
  if(stateful) {
    // Only two active wires. The reference below evolves all four exact
    // coefficients and checks the reduced state after every committed step.
    task.program.gates=[{op:"ry",q:[0],angle:.15},{op:"cx",q:[0,n-1]}];
    task.shots=128;
    task.budget=320*1048576;
    client.reset();
  }
  const entries=[];
  const oracle=[1,0,0,0], c=Math.cos(.075),s=Math.sin(.075);
  const raw=2**n*batch*8;
  const groups=Math.min(1024,Math.max(1,2**(n-7)))*batch;
  let maxError=0,maxCountError=0,maxSpotError=0,observed;
  // Average several sub-millisecond calls, also for small checkpoints.
  // The evolving checkpoint is never reset within a series.
  const loops=n<=6?12:n<=12?4:1;
  let tick=0, previous="";
  for(let i=0;i<=samples;i++) {
    const rounds=i===0?1:loops;
    const calls=[];
    for(let j=0;j<rounds;j++) {
      const t=performance.now();
      const r=await client[stateful?"step":"simulate"](task,{reuse:1+samples*loops});
      const wallMs=performance.now()-t, m=r.metrics;
      if(m.fallback || backend!=="auto" && m.selected!==backend || m.wasmLive ||
         m.peakBound>task.budget || r.rows.length!==batch || r.precision!==32)
        throw Error("backend, ABI or allocation mismatch "+JSON.stringify(m));
      const read=8*groups+(mode==="summary"?0:raw);
      if(m.cost && m.cost.read!==read)
        throw Error("auto readback estimate "+m.cost.read+" expected "+read);
      if(m.selected==="webgpu") {
        if(m.readbackBytes!==read || m.submits!==1 ||
           m.dispatches!==task.program.gates.length+(stateful && tick?1:2))
          throw Error("unexpected transfer or dispatch "+JSON.stringify(m));
        if(stateful && tick && previous==="webgpu" && (!m.resident || (tick>=2 && m.uploadBytes)))
          throw Error("checkpoint not resident");
      }
      previous=m.selected;
      calls.push({...m,wallMs});
      if(stateful) {
        const [a,b,d,e]=oracle;
        oracle.splice(0,4,c*a-s*b,s*d+c*e,c*d-s*e,s*a+c*b);
        const p1=oracle[2]**2+oracle[3]**2;
        maxError=Math.max(maxError,Math.abs(r.p1-p1),Math.abs(r.norm-1));
        if(client.diagnostics().tick!==++tick)throw Error("tick mismatch");
      } else {
        r.rows.forEach(({p0,p1,z,norm,counts},k)=>{
          const ref=expected[k];
          maxError=Math.max(maxError,Math.abs(z-ref.z),Math.abs(p0-ref.p0),Math.abs(p1-ref.p1),Math.abs(norm-1));
          maxCountError=Math.max(maxCountError,Math.abs(counts[1]-ref.ones));
          if(counts[0]+counts[1]!==task.shots)throw Error("missing shots");
          if(mode==="amplitudes") {
            if(!r.amplitudes || r.amplitudes.byteLength!==raw)throw Error("missing amplitudes");
            for(const [index,x,y] of ref.spots) {
              const at=2*(2**n*k+index);
              maxSpotError=Math.max(maxSpotError,Math.hypot(x-r.amplitudes[at],y-r.amplitudes[at+1]));
            }
          } else if(r.amplitudes)throw Error("unexpected full readback");
        });
      }
    }
    if(!(maxError<5e-6 && maxCountError<=2 && maxSpotError<5e-6))
      throw Error("oracle error "+JSON.stringify({maxError,maxCountError,maxSpotError}));
    entries.push(calls);
  }
  if(stateful) {
    const snapshot=client.snapshot();
    if(snapshot.byteLength!==raw+64)throw Error("wrong AVS1 size");
    const projected=await client.observe(snapshot,task,{backend:"scalar"});
    const q=projected.rows[0];
    if(projected.tick!==1+samples*loops || client.diagnostics().tick!==projected.tick)
      throw Error("read-only observation advanced the tick");
    if(projected.metrics.selected!=="scalar")throw Error("expected a CPU AVS1 observation");
    const [a,b,d,e]=oracle;
    const reduced=[2*(a*d+b*e),0,a*a+b*b-d*d-e*e];
    const error=Math.max(...[q.x,q.y,q.z].map((v,k)=>Math.abs(v-reduced[k])));
    if(!(error<5e-6))throw Error("checkpoint observation mismatch "+error);
    observed={error,ms:projected.metrics.totalMs,selected:projected.metrics.selected,
              checkpointBytes:snapshot.byteLength};
    client.reset();
  }
  const d=client.diagnostics();
  if(d.children)throw Error("extra worker");
  return {entries,observed,maxError,maxCountError,maxSpotError,wasmPages:d.wasm.map(w=>w.pages)};
}

async function reject({base,backend}) {
  const tests=[["BUDGET",{...base,budget:8*1048576}],["INVALID",{...base,axis:base.program.qubits}]];
  if(backend==="webgpu")tests.push(["PRECISION",{...base,precision:64}]);
  const errors=[];
  for(const [expected,bad] of tests) {
    try {await client.simulate(bad);}
    catch(e) {
      if(e.code!==expected)throw Error(expected+" got "+e.code+" "+e.message);
      errors.push(expected);continue;
    }
    throw Error("accepted "+expected);
  }
  return errors;
}

function median(values) {
  const sorted=[...values].sort((a,b)=>a-b),n=sorted.length;
  return (sorted[(n-1)>>1]+sorted[n>>1])/2;
}
function summarize(result) {
  const warm=result.entries.slice(1);
  const last=warm.at(-1).at(-1);
  const medians={};
  for(const key of ["wallMs","totalMs","elapsedMs","planMs","postMs","deviceRoundtripMs","encodeMs",
                    "submitMs","queueWaitMs","mapMs","copyMs"]){
    if (Number.isFinite(last[key]))medians[key]=median(warm.map(rows=>rows.reduce((s,r)=>s+r[key],0)/rows.length));
  }
  return {selected:last.selected,reason:last.reason,warm_medians:medians,
          resident:last.resident,uploadBytes:last.uploadBytes,readbackBytes:last.readbackBytes,
          deviceBytes:last.deviceBytes,peakBound:last.peakBound,wasmPeak:last.wasmPeak,...result};
}
function decisions() {
  for(const auto of report.records.filter(v=>v.backend==="auto")) {
    const forced=report.records.filter(v=>v.id===auto.id && v.mode===auto.mode && v.backend!=="auto");
    const best=forced.reduce((a,b)=>a.warm_medians.wallMs<b.warm_medians.wallMs?a:b);
    const selected=forced.find(v=>v.backend===auto.selected);
    assert(selected);
    const fastest=best.warm_medians.wallMs, chosen=selected.warm_medians.wallMs;
    report.decisions.push({id:auto.id,mode:auto.mode,selected:auto.selected,best:best.backend,
      selectedForcedMs:chosen,bestForcedMs:fastest,autoMs:auto.warm_medians.wallMs,
      wrong:auto.selected!==best.backend,material:chosen-fastest>Math.max(.2,.2*fastest)});
  }
}

(async()=>{
  const server=await serve(root);
  let browser;
  try{
    browser=await launch("chromium");
    report.browser=browser.version();
    let webgpu=true;
    for (const backend of ["scalar","simd","webgpu","auto"]) {
      const h=await host(browser,server.origin);
      const page=h.page;
      try {
        await page.goto(server.origin+"/lab/_empty");
        if(!report.waterfall)report.waterfall=await page.evaluate(waterfall);
        const init=await page.evaluate(begin,{backend,webgpu});
        if(init.unavailable) {
          report.unavailable[backend]=init.unavailable;
          webgpu=false;
          persist();
          continue;
        }
        report.init[backend]=init;
        for(const job of cases) {
          const modes=job.batch===1?["summary","amplitudes","checkpoint"]:["summary"];
          for(const mode of modes) {
            const result=summarize(await page.evaluate(measure,{job,backend,samples,mode}));
            report.records.push({backend,id:job.id,mode,...result});
            console.log(backend,job.id,mode,result.selected,result.warm_medians.wallMs);
          }
          persist();
        }
        init.rejections=await page.evaluate(reject,{base:cases[0].task,backend});
        await page.evaluate(finish);
      }finally{await h.finish();}
    }
    decisions();
    persist();
  }finally{if(browser)await browser.close();server.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
