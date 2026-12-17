// Native scalar complex FP64 vs every component of Wasm/WebGPU FP32.
// node tests/web/vectors.cjs PACKAGE OUT.json
const fs=require("node:fs"),path=require("node:path"),os=require("node:os");
const assert=require("node:assert/strict");
const {serve,host,write,matrix}=require("./harness.cjs");
const {sizes,MB,build,estimate,native}=require("./workloads.cjs");
const [pkg,out]=process.argv.slice(2);
const root=path.resolve(pkg);
const scratch=fs.mkdtempSync(path.join(os.tmpdir(),"aw-vectors-"));
const plans=[...sizes.map(n=>[n,0]),...[32,64,128,248].map(d=>[14,d])].map(([n,depth])=>{
  const task={...build(n,1,depth),output:"amplitudes"};
  const fp64=estimate({...task,precision:64}),fp32=estimate(task);
  // Native exits before the browser loads its file. Leave room for both
  // the reference buffer and the browser's network copy during comparison.
  return {task,fp32,fp64,comparisonBytes:Math.max(fp64.cpu,fp32.device+2*fp64.raw+16*MB)};
});
async function compare({task,backends}){
  const {createAether}=await import("./aether.js");
  const ref=await (await fetch("./__reference.bin",{cache:"no-store"})).arrayBuffer();
  const base=new Float64Array(ref,64,6),input=new Float64Array(ref,112);
  const nr=2**task.program.qubits,depth=task.program.gates.length;
  if(input.length!==nr*2||Math.abs(base[5]-1)>1e-10)throw Error("invalid reference");
  const rows=[];
  for(const backend of backends){
    const app=await createAether({backend,allowFallback:false});
    try{
      const r=await app.simulate(task);
      if(r.metrics.selected!==backend || r.amplitudes.length!==input.length || r.metrics.wasmLive)
        throw Error("invalid backend/extent");
      const amp=r.amplitudes;
      let max=0,l2=0,norm=0,p1=0,worst=0,nonzero=0;
      for(let j=0;j<amp.length;j+=2){
        const a=amp[j],b=amp[j+1],x=input[j],y=input[j+1];
        const magnitude=a*a+b*b;
        norm+=magnitude;
        if((j/2)&(1<<task.axis))p1+=magnitude;
        if(x||y)nonzero++;
        const e=(a-x)*(a-x)+(b-y)*(b-y);
        if(e>max){max=e;worst=j/2;}
        l2+=e;
      }
      const err={maxComplex:Math.sqrt(max),l2:Math.sqrt(l2),norm:Math.abs(norm-1),
        reduction:Math.max(Math.abs(p1-r.p1),Math.abs(norm-r.norm)),p0:Math.abs(r.p0-base[0]),
        p1:Math.abs(r.p1-base[1]),z:Math.abs(r.z-base[2]),count:Math.abs(r.counts[1]-base[4]),
        sampled:Math.abs(r.counts[1]/task.shots-base[1])};
      const gpu=backend==="webgpu"?app.diagnostics().gpu:undefined;
      if(backend==="webgpu" && (!gpu || gpu.isFallbackAdapter || !r.metrics.submits))throw Error("no hardware submission");
      const item={backend,complex:nr,nonzero,worst,err,p1:r.p1,counts:r.counts,metrics:r.metrics,gpu};
      // Same numeric gates at every depth. No fitted phase or normalization.
      // Hoeffding 2exp(-2m*epsilon^2)=1e-6 for one binary sample.
      if(!Object.values(err).every(Number.isFinite) || err.maxComplex>2e-6 || err.l2>5e-6 ||
        err.reduction>2e-6 || err.norm>5e-6 || err.p0>5e-6 || err.p1>5e-6 || err.z>5e-6 ||
        err.sampled>Math.sqrt(Math.log(2e6)/(2*task.shots)) || err.count>2 ||
        (depth===task.program.qubits+7 && nonzero!==nr))
        throw Error("mismatch "+JSON.stringify(item));
      rows.push(item);
    }finally{await app.dispose();}
  }
  return rows;
}
(async()=>{
  const max=Math.max(...plans.map(v=>v.comparisonBytes));
  console.log("active arrays upper bound",max,"bytes plus engine overhead");
  assert(os.totalmem()>=4*1024*MB && max<384*MB,"insufficient test host budget");
  const server=await serve(path.join(root,"public/lab"),{reference:path.join(scratch,"reference.bin")});
  try{
    const report=await matrix(async(browser,engine)=>{
      const h=await host(browser,server.origin);
      const rows=[];
      await h.page.goto(server.origin+"/_empty");
      const backends=(process.env.VECTOR_BACKENDS||"scalar,simd,webgpu").split(",");
      for(const {task,fp32,fp64,comparisonBytes} of plans){
        const n=task.program.qubits,depth=task.program.gates.length;
        const ref=native(root,scratch,{...task,precision:64});
        const results=await h.page.evaluate(compare,{task,backends});
        for(const row of results)assert.equal(row.metrics.peakBound,row.backend==="webgpu"?fp32.device:fp32.cpu);
        if(process.env.REQUIRE_GPU_VENDOR){
          const gpu=results.find(x=>x.backend==="webgpu")?.gpu;
          assert.equal(gpu?.vendor,process.env.REQUIRE_GPU_VENDOR,"unexpected WebGPU adapter");
        }
        console.log(engine,n+"q",depth,"gates, worst L2",Math.max(...results.map(v=>v.err.l2)));
        rows.push({n,depth,fp32,fp64,comparisonBytes,native:ref.rows[0],results});
      }
      await h.finish();
      return {max,rows};
    },"chromium");
    write(out,report);
  }finally{server.close();}
})().catch(e=>{console.error(e);process.exitCode=1;}).finally(()=>fs.rmSync(scratch,{recursive:true,force:true}));
