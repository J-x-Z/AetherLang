// Compare two isolated instances with authoritative, tick-indexed input.
// Also compare browser engines. A seed or one matching histogram is not
// sufficient evidence for replay. No browser-specific state is serialized.
const {serve,host,matrix,write}=require("./harness.cjs");
const {quantile}=require("./workloads.cjs");
const assert=require("node:assert/strict");
const path=require("node:path");
const [dir,out]=process.argv.slice(2);
async function trial({backend,precision,steps}){
  const {createAether,decodeKernel}=await import("./aether.js");
  const {createMotion}=await import("./motion.mjs");
  const check=(ok,msg)=>{if(!ok)throw Error(msg);};
  const origin=await createAether({backend:"scalar",webgpu:false,budget:32*1048576});
  const copy=await createAether({backend,budget:32*1048576});
  const a=createMotion(origin,decodeKernel,{backend:"scalar",precision});
  const b=createMotion(copy,decodeKernel,{backend,precision});
  const drive=t=>[.025,.65,.12,.99,.22,.5,.07][Math.floor(t/9)%7];
  const digest=s=>Array.from(s.slice(-32),b=>b.toString(16).padStart(2,"0")).join("");
  const hash=async s=>digest(new Uint8Array(await crypto.subtle.digest("SHA-256",s.slice(0,-32))));
  const eps=precision===64?1e-12:1e-5;
  const log=[],states=[],repairMs=[];
  let maxZ=0,maxP=0,maxPose=0,maxNormError=0,maxDifference=0,countsMismatch=0;
  const mark=(motion,at)=>states.push({at,digest:digest(motion.checkpoint().state)});
  try{
    for(let i=0;i<steps;i++){
      const pose=await a.advance(drive(i));
      log.push(pose);
      if((i+1)%16===0)mark(a,i+1);
    }
    // Serialize and decode just the input log. The first replay does not
    // copy any amplitudes or use the original instance as a data source.
    const inputs=JSON.parse(JSON.stringify(a.log()));
    check(inputs.hz===12&&inputs.steps===steps&&inputs.events[0].at===0,"log");
    const replay=[];
    let next=0;
    for(let i=0;i<inputs.steps;i++){
      if(inputs.events[next+1]?.at===i)next++;
      const actual=await b.advance(inputs.events[next].drive);
      const expected=log[i];
      check(actual.backend===backend && actual.step===i+1,"wrong backend or timestep");
      maxZ=Math.max(maxZ,Math.abs(actual.z-expected.z));
      maxP=Math.max(maxP,Math.abs(actual.p1-expected.p1));
      maxPose=Math.max(maxPose,Math.abs(actual.radius-expected.radius));
      maxNormError=Math.max(maxNormError,Math.abs(actual.norm-1),Math.abs(expected.norm-1));
      if(actual.counts.join()!==expected.counts.join())countsMismatch++;
      if((i+1)%16===0)replay.push({at:i+1,digest:digest(b.checkpoint().state)});
    }
    const left=a.checkpoint(),right=b.checkpoint(),T=precision===64?Float64Array:Float32Array;
    const components=s=>new T(s.buffer,s.byteOffset+32,(s.byteLength-64)/T.BYTES_PER_ELEMENT);
    const baseline=components(left.state);
    components(right.state).forEach((x,i)=>maxDifference=Math.max(maxDifference,Math.abs(x-baseline[i])));
    check(Math.max(maxZ,maxP,maxPose,maxNormError,maxDifference)<eps && countsMismatch===0,"replay drift");
    check(await hash(left.state)===digest(left.state) && await hash(right.state)===digest(right.state),"AVS1 digest");
    // Same seed and tick, deliberately different input, followed by repair.
    const values=await Promise.all([a.advance(1),b.advance(0)]);
    const divergence=Math.abs(values[0].z-values[1].z);
    check(divergence>1e-5 && digest(a.checkpoint().state)!==digest(b.checkpoint().state),"counterfactual");
    const authoritative=a.checkpoint();
    let rejections=0;
    for(const invalid of [c=>c.history.version++,c=>c.history.hz++,c=>c.history.steps++,
      c=>c.history.seed++,c=>c.history.events[1].at=0,c=>c.state[32]^=2]){
      const before=digest(b.checkpoint().state);
      const bad=structuredClone(authoritative);invalid(bad);
      await b.synchronize(bad).then(()=>{throw Error("invalid synchronization succeeded");},()=>rejections++);
      check(digest(b.checkpoint().state)===before,"invalid synchronization changed state");
    }
    for(let i=0;i<17;i++){
      const t=performance.now();
      const count=await b.synchronize(authoritative);
      repairMs.push(performance.now()-t);
      check(count===a.steps&&digest(b.checkpoint().state)===digest(authoritative.state),"repair");
      const [p,q]=await Promise.all([a.advance(drive(i)),b.advance(drive(i))]);
      check(Math.abs(p.z-q.z)<eps && p.counts.join()===q.counts.join(),"continuation");
      if(i!==16)await a.synchronize(authoritative);
    }
    return {backend,precision,steps,inputs,states,replay,maxZ,maxP,maxPose,maxNormError,maxDifference,
      countsMismatch,divergence,rejections,repairMs,stateBytes:left.state.length,readout:log.map(p=>p.z)};
  }finally{await Promise.all([origin.dispose(),copy.dispose()]);}
}
(async()=>{
  const server=await serve(path.join(dir,"public/mote"));
  let reference;
  try{
    const report=await matrix(async(browser,engine)=>{
      const h=await host(browser,server.origin);
      await h.page.goto(server.origin+"/_empty");
      const cases=[{backend:"simd",precision:64,steps:192}];
      if((process.env.REQUIRE_GPU||"").split(",").includes(engine))
        cases.push({backend:"webgpu",precision:32,steps:48});
      const runs=[];
      for(const c of cases){
        const result=await h.page.evaluate(trial,c);
        if(c.precision===64){
          reference??=result;
          assert.deepEqual(result.inputs,reference.inputs);
          const cross=Math.max(...result.readout.map((v,i)=>Math.abs(v-reference.readout[i])));
          assert(cross<1e-12);
          result.maxEngineDrift=cross;
        }
        runs.push({...result,repairMs:quantile(result.repairMs)});
        console.log(engine,c.backend,c.steps,"ticks",result.maxZ,"drift");
      }
      await h.finish();
      return {runs};
    });
    write(out,report);
  }finally{server.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
