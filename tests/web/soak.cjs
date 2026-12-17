// node tests/web/soak.cjs <Mote directory> <output.json> [seconds=1800]
// The same navigation, renderer and primary simulation persist throughout.
// Temporary SDK clients are disposable, the browser and tab are not.
const {isolated,wait}=require("./isolated.cjs");
const {serve,write}=require("./harness.cjs");
const fs=require("node:fs");
const assert=require("node:assert/strict");
const {execFileSync}=require("node:child_process");
const [dir,out,seconds="1800"]=process.argv.slice(2);
const duration=Number(seconds)*1000;
const time=()=>performance.now();
async function setup() {
  const {createAether}=await import("./aether.js");
  const app=await createAether({budget:64*1048576,test:true});
  const saved={version:1,requires:"state",precision:32,batch:1,axis:0,shots:128,seed:992,output:"checkpoint",
    budget:64*1048576,work:536870912,program:{qubits:7,gates:[{op:"h",q:[0]},{op:"cx",q:[0,6]},{op:"cz",q:[6,0]},{op:"h",q:[0]}]}};
  let gpu=null;
  try{gpu=(await app.probe()).gpu;}catch(e){if(e.code!=="NO_GPU")throw e;}
  const counters={cycles:0,clients:0,released:0,aborts:0,restores:0,pauses:0,gpu:0,
    partial:0,visible:0,hidden:0,checkpoints:0,dispatches:0,uploadBytes:0,readbackBytes:0,
    maxLiveBuffers:0,highWaterBytes:0,normError:0};
  const demand=(condition,label)=>{if(!condition)throw Error(label);};
  const $=id=>document.getElementById(id);
  const screen=()=>({ticks:+$("ticks").textContent,frames:+$("stage").dataset.frame,
    visible:!document.hidden,idle:!$("wake").hidden,pause:$("pause").getAttribute("aria-pressed"),
    problem:$("problem").textContent,low:$("low").getAttribute("aria-pressed")});
  document.addEventListener("visibilitychange",()=>{counters[document.hidden?"hidden":"visible"]++;});
  const origin=performance.timeOrigin,nonce=crypto.randomUUID();
  $("low").click();
  async function cycle(){
    const i=++counters.cycles;
    const temp=await createAether({simd:i%2===0,webgpu:false,threads:2,budget:64*1048576});
    counters.clients++;
    try{
      const state=await app.step(saved,{backend:i%2 && gpu?"webgpu":"scalar"});
      counters.checkpoints++;
      const m=state.metrics;
      counters.normError=Math.max(counters.normError,Math.abs(1-state.norm));
      demand(counters.normError<1e-5 && state.counts[0]+state.counts[1]===128,"state error");
      if(m.selected==="webgpu"){
        counters.gpu++;counters.dispatches+=m.dispatches;
        counters.maxLiveBuffers=Math.max(counters.maxLiveBuffers,app.diagnostics().gpu.liveBuffers);
        counters.uploadBytes+=m.uploadBytes;counters.readbackBytes+=m.readbackBytes;
      }
      const snap=app.snapshot();
      demand(await temp.restore(snap,saved)===app.diagnostics().tick,"portable checkpoint");
      counters.restores++;
      const step=await temp.step(saved);
      let result;
      if(gpu && i%9===1){
        result=await app.step(saved,{backend:"webgpu",fault:"partial",allowFallback:true});
        demand(result.metrics.fallback,"partial submit fallback");counters.partial++;
      }else result=await app.step(saved,{backend:"scalar"});
      demand(step.p1===result.p1&&step.counts.join()===result.counts.join(),"restoration drift");
      counters.checkpoints++;
      const batch={...saved,batch:4,output:"summary",program:{...saved.program,qubits:10+i%4}};
      const parallel=await temp.simulate(batch,{backend:"threads"});
      demand(parallel.rows.length===4 && parallel.metrics.lanes===2,"missing worker lane");
      const request=temp.simulate(batch);
      demand(temp.cancel(request.id),"failed cancellation");
      await request.then(()=>{throw Error("cancelled result leaked");},e=>demand(e.code==="CANCELLED","cancel error"));
      demand(!temp.cancel(request.id),"stale ticket");
      counters.aborts++;
      temp.pause();
      await temp.simulate(batch).then(()=>{throw Error("pause failed");},e=>demand(e.code==="PAUSED","wrong pause code"));
      temp.resume();counters.pauses++;
      const serial=await temp.simulate(batch,{backend:"scalar"});
      demand(JSON.stringify(serial.rows)===JSON.stringify(parallel.rows),"batch drift");
      const d=app.diagnostics();
      counters.maxLiveBuffers=Math.max(counters.maxLiveBuffers,d.gpu?.liveBuffers||0);
      counters.highWaterBytes=Math.max(counters.highWaterBytes,...d.wasm.map(w=>w.peak));
      demand(d.wasm.every(m=>!m.live) && !d.queued && !d.running && !d.discarded,"live allocations or stale tickets");
      // Reset the physical experiment at explicit 32-tick boundaries.
      if(i%16===0)app.reset();
    }finally{
      await temp.dispose();
      const d=temp.diagnostics();
      demand(!d.children && !d.gpu && !d.wasm.length && d.closed,"temporary client retained resources");
      counters.released++;
    }
    return counters;
  }
  const finish=async()=>{
    await app.dispose();
    const d=app.diagnostics();
    demand(!d.children&&!d.gpu&&!d.wasm.length&&d.closed,"primary disposal");
    return {...counters,disposed:true};
  };
  globalThis.runSoak={nonce,origin,cycle,counters,screen,finish};
  return {nonce,origin,gpu};
}
async function sample(b,started) {
  const state=await b.evaluate(()=>({origin:performance.timeOrigin,nonce:runSoak.nonce,screen:runSoak.screen(),
    ...runSoak.counters}));
  const metrics=Object.fromEntries((await b.call("Performance.getMetrics")).metrics.map(x=>[x.name,x.value]));
  const processes=(await b.send("SystemInfo.getProcessInfo")).processInfo;
  let rssKiB=null;
  if(process.platform!=="win32"){
    const ids=processes.map(p=>p.id).filter(p=>Number.isInteger(p)&&p>0);
    if(ids.length)rssKiB=execFileSync("ps",["-o","rss=","-p",ids.join(",")],{encoding:"utf8"})
      .trim().split(/\s+/).reduce((s,v)=>s+Number(v),0);
  }
  return {...state,seconds:(time()-started)/1000,jsHeapUsed:metrics.JSHeapUsedSize,
    nodes:metrics.Nodes,listeners:metrics.JSEventListeners,processes:processes.length,rssKiB,
    browserCPUSeconds:processes.reduce((a,p)=>a+p.cpuTime,0)};
}
(async()=>{
  assert(Number.isFinite(duration) && duration>=5000 && duration<=86400000);
  const server=await serve(dir);
  let b;
  const summary={schema:1,requestedSeconds:duration/1000,startedAt:new Date().toISOString(),
    samples:[],tabSwitches:0,idleChecks:0,complete:false};
  try{
    b=await isolated(server.origin);
    const initial=await b.evaluate(setup);
    summary.browser=b.version.product;summary.gpu=initial.gpu;
    const started=time();
    let nextReport=0,nextSwitch=0,nextCycle=0;
    const screen=()=>b.evaluate(()=>runSoak.screen());
    while(time()-started<duration){
      const t=time()-started;
      if(t>=nextCycle){
        await b.evaluate(()=>runSoak.cycle());
        nextCycle=t+4000;
      }
      if(t>=nextSwitch){
        const state=await screen();
        if(summary.tabSwitches>0 && state.idle){
          await wait(400);
          const idle=await screen();
          assert.equal(idle.frames,state.frames);assert.equal(idle.ticks,state.ticks);
          await b.evaluate(()=>document.getElementById("wake").click());
          summary.idleChecks++;
        }
        await b.show(false);await wait(180);
        const off=await screen();await wait(650);
        const still=await screen();
        assert.equal(off.visible,false);assert.equal(still.ticks,off.ticks);assert.equal(still.frames,off.frames);
        await b.show(true);await wait(390);
        const on=await screen();
        assert(on.visible && on.frames>off.frames && on.ticks>off.ticks,"missing foreground recovery");
        summary.tabSwitches++;
        await b.evaluate(i=>{
          document.querySelector('[data-form="'+(i%3)+'"]:is(button)').click();
          const drive=document.getElementById("drive");drive.value=10+(i*17)%75;
          drive.dispatchEvent(new Event("input"));
        },summary.tabSwitches);
        nextSwitch=t+60000;
      }
      if(t>=nextReport){
        const row=await sample(b,started);
        assert.equal(initial.nonce,row.nonce);assert.equal(initial.origin,row.origin);
        assert.equal(row.screen.problem,"");
        assert.deepEqual(b.errors,[]);assert.deepEqual(b.external,[]);
        delete row.nonce;delete row.origin;
        summary.samples.push(row);
        console.log(Math.round(row.seconds),"s",row.cycles,"cycles",row.rssKiB,"KiB RSS",row.screen.ticks,"UI ticks");
        write(out+".partial",summary);
        nextReport=t+30000;
      }
      const left=duration-time()+started;
      if(left>1)await wait(Math.min(1000,left));
    }
    const end=await sample(b,started);
    assert.equal(initial.nonce,end.nonce);assert.equal(initial.origin,end.origin);
    delete end.nonce;delete end.origin;summary.samples.push(end);
    summary.final=await b.evaluate(()=>runSoak.finish());
    assert.deepEqual(b.errors,[]);assert.deepEqual(b.external,[]);
    assert.equal(summary.final.clients,summary.final.released);
    assert.equal(summary.final.hidden,summary.tabSwitches);
    assert.equal(summary.final.visible,summary.tabSwitches);
    if(duration>=1800000)assert(summary.idleChecks>=1);
    summary.elapsedSeconds=(time()-started)/1000;
    summary.complete=summary.elapsedSeconds>=1800;
    summary.sameProcess=true;summary.sameNavigation=true;
    summary.finishedAt=new Date().toISOString();
    write(out,summary);fs.unlinkSync(out+".partial");
    console.log(JSON.stringify(summary.final));
  }finally{if(b)await b.close();server.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
