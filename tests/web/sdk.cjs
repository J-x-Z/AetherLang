// node tests/web/sdk.cjs <lab directory> [evidence.json]
const {serve,matrix,host,write}=require("./harness.cjs");
const bell=require("../../examples/web/bell.json");
const [folder,output]=process.argv.slice(2);
async function verify({task,needGpu}) {
  const {createAether,defineAetherElement}=await import("./aether.js");
  let checks=0;
  function check(ok,msg){if(!ok)throw new Error(msg);checks++;}
  async function reject(fn,code){
    try{await fn();}
    catch(e){
      check(e.code===code,"expected "+code+", got "+e.code+" "+e.message);
      return e.message;
    }
    throw Error("unexpected success, expected "+code);
  }
  const info={};
  const a=await createAether({backend:"scalar",webgpu:false,queueLimit:1});
  const b=await createAether({threads:2,test:true});
  check(!crossOriginIsolated && !a.diagnostics().isolated,"unexpected isolation");
  const before=(await a.run("simulate",task));
  info.start={wasm:a.diagnostics().wasm[0],ready:a.diagnostics().readyMs};
  check(info.start.wasm.streamed && before.metrics.selected==="scalar" && Math.abs(before.p1-.5)<1e-6,"baseline");
  check(!a.diagnostics().gpu,"GPU loaded in scalar mode");
  await reject(()=>a.simulate(task,{backend:"webgpu"}),"NO_GPU");
  await reject(()=>a.simulate(task,{backend:"threads"}),"NO_THREADS");
  await reject(()=>a.simulate({...task,version:2}),"VERSION");
  await reject(()=>a.simulate({...task,budget:1024}),"BUDGET");
  await reject(()=>a.simulate({...task,seed:NaN}),"INVALID");
  await reject(()=>a.inspect({...task,unknown:0}),"INVALID");
  const x=a.simulate(task),y=a.simulate(task);
  const rejected=reject(()=>a.simulate(task),"BUSY");
  check(a.cancel(y.id) && !a.cancel(y.id),"queued cancellation");
  await Promise.all([x,rejected,reject(()=>y,"CANCELLED")]);
  check(!a.cancel(x.id),"late cancellation");
  const saved={...task,output:"checkpoint"};
  await reject(()=>a.step(task),"INVALID");
  await reject(()=>a.step(saved,{tick:2}),"INVALID");
  await a.step(saved);
  const checkpoint=a.snapshot();
  const slow={...task,output:"summary",program:{...task.program,qubits:19}};
  const interrupted=a.simulate(slow);
  check(a.cancel(interrupted.id),"in-flight cancellation");
  await reject(()=>interrupted,"CANCELLED");
  check(a.diagnostics().tick===1,"lost checkpoint");
  const step2=await a.step(saved);
  const copy=a.snapshot();
  a.reset();
  check(await a.restore(checkpoint,saved)===1,"checkpoint restore");
  checkpoint[32]^=1;
  await reject(()=>a.restore(checkpoint,saved),"CORRUPT");
  check(a.diagnostics().tick===1,"corruption rollback");
  a.pause();
  await reject(()=>a.step(saved),"PAUSED");
  a.resume();
  const replay=await a.step(saved);
  check(replay.p1===step2.p1 && a.snapshot().every((v,i)=>v===copy[i]),"replay");
  const abort=new AbortController();
  const stopped=a.simulate(slow,{signal:abort.signal});
  abort.abort();
  await reject(()=>stopped,"CANCELLED");
  await reject(()=>a.simulate(slow,{timeout:1}),"TIMEOUT");
  check((await a.simulate(task)).p1===before.p1,"recreate on timeout");
  check(!b.diagnostics().tick && !b.diagnostics().stateBytes,"independent states");
  const many={...task,batch:7,output:"summary",program:{...task.program,qubits:12}};
  await reject(()=>b.simulate(many,{backend:"threads",previous:copy}),"CORRUPT");
  const MiB=1048576;
  // Small host budgets must not be defeated by a larger instance budget.
  const dense={...task,program:{...task.program,qubits:22}};
  const extent=await b.inspect(dense);
  check(extent.controlled===1 && !extent.rotations,"QISA cost metadata");
  const light=await b.simulate({...task,output:"summary"},{reuse:1});
  check(!b.diagnostics().gpu && light.metrics.selected!=="webgpu","small task woke GPU");
  check(extent.stateBytes===32*MiB && extent.gpuPeak>=6*extent.stateBytes &&
    extent.peak>=3*extent.stateBytes && extent.budget===task.budget,"full state budget");
  const tight={...dense,budget:160*MiB};
  await reject(()=>b.simulate(tight,{backend:"webgpu"}),"BUDGET");
  await reject(()=>b.inspect({...dense,output:"checkpoint",budget:192*MiB}),"BUDGET");
  await reject(()=>b.simulate({...many,budget:12*MiB},{backend:"threads"}),"BUDGET");
  const constrained=await createAether({budget:10*MiB,backend:"scalar"});
  const queued=constrained.call("x",{previous:new Uint8Array(5*MiB)});
  const excess=reject(()=>constrained.call("y",{previous:new Uint8Array(5*MiB)}),"BUDGET");
  constrained.cancel(queued.id);
  await Promise.all([reject(()=>queued,"CANCELLED"),excess]);
  await constrained.dispose();
  const expected=JSON.stringify((await a.simulate(many)).rows);
  const simd=await b.simulate(many,{backend:"simd"});
  check(simd.metrics.selected==="simd" && expected===JSON.stringify(simd.rows),"SIMD");
  const parallel=await b.simulate(many,{backend:"threads"});
  check(parallel.metrics.lanes===2 && b.diagnostics().children===1 &&
    expected===JSON.stringify(parallel.rows),"thread partition/basis/PRNG");
  info.workers=parallel.metrics;
  const noAdapter=await createAether({test:true,inject:"adapter"});
  await reject(()=>noAdapter.simulate(task,{backend:"webgpu"}),"NO_GPU");
  const fallback=await noAdapter.simulate(task,{backend:"webgpu",allowFallback:true});
  check(fallback.metrics.fallback && fallback.metrics.selected!=="webgpu","adapter fallback");
  await noAdapter.dispose();
  let ready;
  try{ready=await b.probe();}
  catch(e){info.gpuError={code:e.code,message:e.message};if(needGpu || e.code!=="NO_GPU")throw e;}
  if(ready){
    info.gpu=ready.gpu;
    const {calibration}=await b.calibrate();
    check(calibration.large.depth>=16 && calibration.large.work>1000000 &&
      calibration.small.depth===2 && calibration.totalMs>=0,"calibration scale");
    const forced={backend:"webgpu"};
    await reject(()=>b.simulate({...task,precision:64},forced),"PRECISION");
    const precise=await b.simulate({...task,precision:64});
    check(precise.precision===64 && precise.metrics.selected!=="webgpu","FP64 auto");
    const gpu=await b.simulate(task,forced);
    check(gpu.metrics.selected==="webgpu" && gpu.metrics.dispatches===4 && gpu.metrics.submits===1 &&
      Math.abs(gpu.p1-before.p1)<2e-6,"real GPU");
    const merged=await b.simulate(task,{...forced,split:true});
    check(merged.metrics.submits>gpu.metrics.submits && merged.p1===gpu.p1 &&
      merged.amplitudes.every((v,i)=>v===gpu.amplitudes[i]),"unfused differential");
    info.submit=[merged.metrics,gpu.metrics];
    // Same shape and decimal width. A plan hit must never retain the old
    // rotation after a parameter change, even with reusable GPU buffers.
    const rotate=angle=>b.simulate({...task,program:{qubits:2,gates:[{op:"ry",q:[0],angle}]}},forced);
    const firstAngle=await rotate(.125),sameAngle=await rotate(.125),changed=await rotate(.625);
    check(sameAngle.metrics.planHit && sameAngle.metrics.uploadBytes===0 &&
      firstAngle.p1===sameAngle.p1,"repeated angle");
    check(!changed.metrics.planHit && changed.metrics.uploadBytes>0 &&
      Math.abs(changed.p1-Math.sin(.625/2)**2)<2e-6,"changed angle");
    const restored=await rotate(.125);
    check(firstAngle.amplitudes.every((v,i)=>v===restored.amplitudes[i]) &&
      firstAngle.counts.join()===restored.counts.join(),"restored angle and sample stream");
    info.planChange=[sameAngle.metrics,changed.metrics,restored.metrics];
    const shader=await createAether({test:true,inject:"shader"});
    await reject(()=>shader.simulate(task,forced),"SHADER");
    await shader.dispose();
    await b.step(saved,forced);
    await b.step(saved,forced);
    const resident=await b.step(saved,forced);
    check(resident.metrics.resident && resident.metrics.uploadBytes===0,"GPU state reuse");
    const frozen=b.snapshot();
    const bad=frozen.slice();bad[32]^=1;
    await reject(()=>b.simulate(saved,{...forced,previous:bad,tick:3}),"CORRUPT");
    const rebound=await b.simulate(saved,{...forced,previous:frozen,tick:3});
    check(!rebound.metrics.resident && rebound.metrics.uploadBytes>=frozen.length-64,"validated rebind");
    const baseline=b.snapshot();
    for(const [fault,code] of [["partial","SUBMIT"],["oom","GPU_MEMORY"],["numeric","NUMERIC"],["loss","DEVICE_LOST"]]){
      await reject(()=>b.step(saved,{...forced,fault,allowFallback:fault==="numeric"}),code);
      check(b.diagnostics().tick===3 && b.snapshot().every((v,i)=>v===baseline[i]),"rollback "+fault);
    }
    const fromCPU=await a.simulate(saved,{tick:3,previous:baseline});
    const result=await b.step(saved,{...forced,fault:"loss",allowFallback:true});
    check(result.metrics.fallback && result.metrics.selected!=="webgpu" &&
      b.diagnostics().tick===4 && fromCPU.p1===result.p1 && result.counts.join()===fromCPU.counts.join(),
      "device recovery exactly once");
    info.recovery=result.metrics;
    check((await b.step(saved,forced)).metrics.selected==="webgpu","device reopen");
  }
  for(const app of [a,b]){
    await Promise.all([app.dispose(),app.dispose()]);
    const d=app.diagnostics();
    check(d.closed && !d.gpu && !d.wasm.length && !d.children && !d.queued,"dispose");
    await reject(()=>app.simulate(task),"CLOSED");
  }
  defineAetherElement();
  const first=document.createElement("aether-runtime");
  first.setAttribute("manifest","./manifest.json");
  const second=first.cloneNode();
  const readyApp=el=>new Promise((ok,err)=>{
    el.addEventListener("aether-ready",e=>ok(e.detail),{once:true});
    el.addEventListener("aether-error",e=>err(e.detail),{once:true});
    document.body.append(el);
  });
  const [one,two]=await Promise.all([readyApp(first),readyApp(second)]);
  check(one!==two && (await one.simulate(task)).p1===(await two.simulate(task)).p1,"two components");
  first.remove();second.remove();
  await Promise.all([one.dispose(),two.dispose()]);
  check(one.diagnostics().closed && two.diagnostics().closed,"custom element removal");
  return {...info,checks};
}
(async()=>{
  const good=await serve(folder),bad=await serve(folder,{mime:false});
  try{
    write(output,await matrix(async(browser,name)=>{
      const h=await host(browser,good.origin);
      await h.page.goto(good.origin+"/_empty");
      const r=await h.page.evaluate(verify,{task:bell,needGpu:(process.env.REQUIRE_GPU||"").split(",").includes(name)});
      await h.finish();
      const alt=await host(browser,bad.origin);
      await alt.page.goto(bad.origin+"/_empty");
      r.mime=await alt.page.evaluate(async task=>{
        const api=await import("./aether.js");
        const app=await api.createAether({manifest:"./manifest.json",root:"./",simd:false,webgpu:false});
        const stats=app.diagnostics().wasm[0];
        if(stats.streamed||stats.mime!=="application/octet-stream"||Math.abs((await app.simulate(task)).p1-.5)>1e-6)
          throw Error("WASM MIME fallback");
        await app.dispose();
        return stats.mime;
      },bell);
      await alt.finish();
      return r;
    }));
  }finally{good.close();bad.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
