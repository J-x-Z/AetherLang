// One browser at a time. Exercise the standalone page with networking
// disabled, then the same SDK on a loopback static origin under CSP.
const fs=require("node:fs");
const path=require("node:path");
const assert=require("node:assert/strict");
const {pathToFileURL}=require("node:url");
const {matrix,host,serve,write}=require("../web/harness.cjs");
const root=process.argv[2];
const requireGpu=(process.env.REQUIRE_GPU||"").split(",");
const offlineUrl=pathToFileURL(path.join(root,"playground04.html")).href;

async function wait(page,want) {
  await page.waitForFunction(()=>!["checking","running"].includes(document.body.dataset.phase));
  const state=await page.locator("body").getAttribute("data-phase");
  assert.equal(state,want,await page.locator("#message").textContent());
}
async function offline(browser,engine) {
  const h=await host(browser,null,{offline:true,viewport:{width:1280,height:876},locale:"zh-CN"});
  const page=h.page;
  page.setDefaultTimeout(15000);
  const live=new Set(),opened=[];
  page.on("worker",worker=>{
    live.add(worker);opened.push(worker.url().split(":")[0]);
    worker.once("close",()=>live.delete(worker));
  });
  const run=async(value,phase="success")=>{
    await page.click("#run");await wait(page,phase);
    assert.equal(await page.locator("#value").textContent(),value);
  };
  const close=async()=>{
    await page.click("#close");
    await page.waitForFunction(()=>document.getElementById("message").textContent.includes("已释放"));
    const end=Date.now()+5000;
    while(live.size && Date.now()<end)await new Promise(ok=>setTimeout(ok,30));
    assert.equal(live.size,0,"live Worker after close");
  };
  try{
    await page.goto(offlineUrl);
    const context=await page.evaluate(()=>({protocol:location.protocol,online:navigator.onLine,
      isolated:crossOriginIsolated,workers:document.getElementById("workers").textContent}));
    assert.equal(context.protocol,"file:");
    assert(!context.online && !context.isolated && !opened.length);
    await page.click("#check");await wait(page,"checked");
    assert.equal(await page.locator("#value").textContent(),"");
    assert.equal(live.size,1);
    await run("25");
    if(engine==="chromium")await page.screenshot({path:path.join(root,"desktop.png"),fullPage:true});
    await page.fill("#args","[5,12]");await run("169");
    await page.locator("#files button").nth(1).click();
    const original=await page.locator("#source").inputValue();
    await page.fill("#source",original.replace("x * x","x * x + 1.0"));
    await run("171");
    await page.fill("#source","pub fn square(x:f64)->f64 {\n/*中*/ missing\n}");
    await page.locator("#files button").first().click();
    await run("","error");
    const diagnosis=await page.locator("#message").textContent();
    assert.match(diagnosis,/ops\.aeth:2:9:/);
    await page.click("#jump");
    assert.equal(await page.locator("#files button[aria-pressed=true]").textContent(),"ops.aeth");
    assert(await page.locator("#source").evaluate(t=>t.value.slice(t.selectionStart).startsWith("missing")));
    await page.fill("#source","pub fn square(x:f64)->f64 {\n/*中*/ false\n}");
    await run("","error");
    const mismatch=await page.locator("#message").textContent();
    assert.match(mismatch,/ops\.aeth:2:9:.*type mismatch: expected f64, got bool/);
    await page.click("#jump");
    assert(await page.locator("#source").evaluate(t=>t.value.slice(t.selectionStart).startsWith("false")));
    await page.fill("#source",original);
    await page.click("#add");await page.fill("#path","../no.aeth");await page.press("#path","Enter");
    await wait(page,"error");
    assert.equal(await page.locator("#files button").count(),2);
    await page.fill("#path","bias.aeth");await page.press("#path","Enter");
    await page.fill("#source","pub fn offset()->f64 {3.0}");
    await page.locator("#files button").first().click();
    await page.fill("#source","use ops::square;\nuse bias::offset;\nfn distance2(x:f64,y:f64)->f64{square(x)+square(y)+offset()}");
    await run("172");
    await page.locator("#files button").last().click();await page.click("#remove");await run("","error");
    assert.match(await page.locator("#message").textContent(),/module missing/);
    await page.fill("#source",'<b id="input-must-stay-inert">draft</b>');
    await run("","error");
    assert.equal(await page.locator("#input-must-stay-inert").count(),0);
    await page.selectOption("#preset","loop");await run("210");
    await page.fill("#limit","1");await run("","error");
    assert.match(await page.locator("#message").textContent(),/BUDGET/);
    await page.fill("#limit","100000");
    await page.fill("#source","fn triangle(n:i32)->i32{loop{} n}");
    await page.click("#check");await wait(page,"checked");
    await run("","error");
    assert.match(await page.locator("#message").textContent(),/step limit/);
    await page.evaluate(()=>{
      document.getElementById("run").click();
      document.getElementById("stop").click();
    });
    await wait(page,"cancelled");
    await page.selectOption("#preset","kernel");await page.click("#check");await wait(page,"checked");
    assert.equal(live.size,1);
    assert(await page.locator("#limit").isDisabled());
    await run("50.000%");
    assert.equal(live.size,2);
    assert.equal(await page.locator("#gates code").count(),2);
    const metrics=await page.locator("#metrics").innerText();
    assert.match(metrics,/scalar.*FP32/);
    if(engine==="chromium" && process.env.MINIMAL==="1"){
      await page.selectOption("#backend","webgpu");await run("","error");
      context.gpuRefusal=await page.locator("#message").textContent();
      assert.match(context.gpuRefusal,/NO_GPU/);
      await page.selectOption("#backend","scalar");await run("50.000%");
    }
    await page.locator("#angle").evaluate(e=>{e.value="0";e.dispatchEvent(new Event("input"));});
    await run("0.000%");
    await page.selectOption("#backend","simd");
    await page.fill("#args","[3.141592653589793]");await run("100.000%");
    assert.match(await page.locator("#metrics").innerText(),/simd.*FP32/);
    const widths=[];
    for(const width of [320,390,768,1280]){
      await page.setViewportSize({width,height:830});
      const size=await page.evaluate(()=>[innerWidth,document.documentElement.scrollWidth]);
      assert.equal(size[0],size[1],"overflow "+size);widths.push(size);
      if(width===390 && engine==="chromium")await page.screenshot({path:path.join(root,"mobile.png"),fullPage:true});
    }
    await close();
    await run("100.000%");assert.equal(live.size,2);
    await close();
    assert(opened.every(v=>v==="blob"));
    await page.reload();
    assert.equal(await page.locator("#preset").inputValue(),"multi");
    assert.equal(await page.locator("#limit").inputValue(),"100000");
    assert.equal(await page.locator("#backend").inputValue(),"scalar");
    assert.match(await page.locator("#source").inputValue(),/fn distance2/);
    assert.equal(await page.locator("#files button").count(),2);
    assert.equal(await page.locator("#args").inputValue(),"[3, 4]");
    assert.equal(live.size,0);
    return {context,opened,widths,diagnosis,metrics,requests:h.events.requests,
      drafts:[25,169,171,172,210],kernelPercent:[50,0,100],workersAfterClose:live.size};
  }finally{await h.finish();}
}

async function isolation({needGpu,pair}) {
  const {createAether,decodePlayground}=await import("./aether.js");
  const MB=1048576,editor={module:"playground",backend:"scalar",budget:32*MB,timeout:5000,queueLimit:1};
  const seen={};
  let checks=0;
  function check(ok,reason){if(!ok)throw Error(reason);checks++;}
  async function denied(p,code) {
    try{await p;}catch(e){
      check(e.code===code,"expected "+code+" received "+e.code+" "+e.message);
      seen[code]=(seen[code]||0)+1;return;
    }
    throw Error("expected rejection "+code);
  }
  const task=(x=7)=>({version:1,entry:"main.aeth",function:"f",limit:100000,args:[x],files:[
    {path:"main.aeth",source:"use utils::twice; fn f(x:i32)->i32{twice(x)}"},
    {path:"utils.aeth",source:"pub fn twice(x:i32)->i32{x*2}"}]});
  const run=(app,job,opts={})=>app.call(job,{op:1,...opts});
  const value=r=>decodePlayground(r.output).value;
  for(const host of [{files:[new Uint8Array(2)]},{log(){}},{clock:{step:1}},{random:true},
                     {present(){}},{write(){}},{request(){}}])
    await denied(createAether({...editor,host}),"CAPABILITY");
  await denied(createAether({...editor,budget:33*MB}),"CAPABILITY");
  await denied(createAether({...editor,timeout:5001}),"CAPABILITY");
  await denied(createAether({...editor,worker:false}),"NO_WORKER");
  await denied(createAether({...editor,backend:"webgpu"}),"NO_GPU");
  await denied(createAether({...editor,backend:"threads",threads:2}),"NO_THREADS");
  const a=await createAether(editor),b=await createAether(editor);
  let gpu=null;
  try{
    const before=a.diagnostics();
    check(!before.isolated && !before.gpu && !before.children && before.wasm.length===1 &&
      before.wasm[0].variant==="scalar" && before.wasm[0].imports.join(",")==="strtod","frontend capabilities");
    await denied(run(a,task(),{timeout:5001}),"TIMEOUT");
    await denied(run(a,task(),{capacity:65537}),"BUDGET");
    await denied(run(a,task(),{previous:new Uint8Array(32)}),"BUDGET");
    await denied(run(a,"x".repeat(8193)),"BUDGET");
    await denied(run(a,new Uint8Array([0xff])),"INVALID");
    await denied(run(a,task(Infinity)),"INVALID");
    await denied(a.simulate(task()),"UNSUPPORTED");
    await denied(a.probe(),"UNSUPPORTED");
    const j=task(),first=run(a,j);
    j.args[0]=100;j.files[1].source="pub fn twice(x:i32)->i32{x*3}";
    const queued=run(a,task(6)),busy=denied(run(a,task()),"BUSY");
    const q=denied(queued,"CANCELLED");
    check(a.cancel(queued.id) && !a.cancel(queued.id),"queue cancellation");
    await Promise.all([busy,q]);
    check(value(await first)===14 && value(await run(b,j))===300,"private input and module graph");
    const missing=task();missing.files.pop();
    await denied(run(b,missing).then(value),"COMPILE");
    check(value(await run(a,task()))===14,"no persistent VFS mutation");
    const slow={...task(),files:[{path:"main.aeth",source:"fn f(n:i32)->i32{loop{} n}"}]};
    const signal=new AbortController(),interrupted=run(a,slow,{signal:signal.signal});
    const cancelled=denied(interrupted,"CANCELLED");
    check(a.diagnostics().running===interrupted.id,"dispatch before abort");
    signal.abort();await cancelled;
    const retired=a.diagnostics().generation;
    check(retired>before.generation && !a.cancel(interrupted.id),"active cancellation retires worker");
    // A terminated worker must be rebuilt. The deadline includes that wait.
    await denied(run(a,slow,{timeout:1}),"TIMEOUT");
    check(value(await run(a,task(11)))===22,"post-timeout restart");
    check(a.diagnostics().generation>retired && a.diagnostics().tick===0,"generation and clock");
    const budget=await run(a,slow);
    await denied(Promise.resolve().then(()=>value(budget)),"BUDGET");
    check(value(await run(b,task(4)))===8,"other compiler survives cancellation");
    if(needGpu) {
      const workspace={...task(0.35),function:"kernel",files:[{path:"main.aeth",
        source:"fn kernel(a:f64){let q:QReg=qreg(2);init(q);ry(q[0],a);cx(q[0],q[1]);suspend();reset(q);qfree(q);}"}]};
      const input=decodePlayground((await run(a,workspace)).output);
      const sim=await createAether({test:true,backend:"webgpu",allowFallback:false,threads:1});
      try {
        const t={version:1,requires:"state",program:input.program,precision:32,batch:1,axis:1,shots:4096,
          seed:731,budget:32*MB,work:1048576,output:"checkpoint"};
        const beginning=await sim.step(t),rev=a.diagnostics().generation;
        const saved=sim.snapshot();
        check(beginning.metrics.selected==="webgpu" && !beginning.metrics.fallback &&
          Math.abs(beginning.p1-Math.sin(.175)**2)<1e-6,"hardware program");
        const adapter=sim.diagnostics().gpu;
        check(adapter && !adapter.isFallbackAdapter,"software adapter");
        await denied(sim.step(t,{fault:"loss"}),"DEVICE_LOST");
        check(sim.diagnostics().tick===1 && sim.snapshot().every((x,i)=>x===saved[i]),"loss rollback");
        check(value(await run(a,task()))===14 && a.diagnostics().generation===rev,"compiler lost with GPU");
        const cpu=await sim.simulate(t,{backend:"scalar",tick:1,previous:saved});
        const retry=await sim.step(t,{fault:"loss",allowFallback:true});
        check(retry.metrics.fallback && retry.metrics.selected!=="webgpu" && sim.diagnostics().tick===2 &&
          retry.counts.join()===cpu.counts.join() && retry.p1===cpu.p1,"single CPU commit");
        const again=await sim.step(t);
        check(again.metrics.selected==="webgpu" && !again.metrics.fallback && sim.diagnostics().tick===3,"reopen");
        gpu={vendor:adapter.vendor,architecture:adapter.architecture,isFallback:adapter.isFallbackAdapter,
          first:beginning.p1,restored:retry.p1,reopened:again.p1,afterLoss:"rollback",ticks:3};
      }finally{await sim.dispose();}
    }
    const cpu=await createAether({backend:"scalar",simd:false,webgpu:false,threads:1,budget:64*MB});
    let mixed;
    try{
      const estimate=await cpu.inspect(pair);
      check(estimate.mode===8 && estimate.stateBytes===4608 && estimate.peak<pair.budget,"routed budget");
      await denied(cpu.simulate({...pair,bond:1}),"BUDGET");
      const wide=await cpu.simulate(pair);
      check(wide.metrics.selected==="scalar" && !wide.metrics.fallback &&
        wide.mode===8 && wide.counts.join()==="121,0,0,135","31-wire logical readout");
      const density={version:1,requires:"density",batch:1,axis:0,precision:64,output:"summary",
        shots:1,seed:731,work:536870912,budget:64*MB,noise:[{name:"amplitude_damping",q:0,probability:.5}],
        program:{qubits:10,gates:[{op:"h",q:[0]},{op:"cx",q:[0,9]}]}};
      await denied(cpu.inspect({...density,budget:16*MB}),"BUDGET");
      const noisy=await cpu.simulate(density);
      check(noisy.metrics.selected==="scalar" && !noisy.metrics.fallback && noisy.mode===5 &&
        noisy.probabilities.length===1024 && noisy.probabilities.every((v,i)=>Math.abs(v-
          (i===0 ? .5 : i===512||i===513 ? .25 : 0))<1e-12),"10-wire channel");
      check(!cpu.diagnostics().gpu && !noisy.metrics.wasmLive && noisy.metrics.wasmPeak<=noisy.metrics.peakBound,
        "no device or retained allocations");
      mixed={counts:wide.counts,route:wide.metrics,density:noisy.metrics};
    }finally{await cpu.dispose();}
    const memory=a.diagnostics().wasm[0];
    check(!memory.live && memory.peak<=32*MB,"allocation budget");
    await Promise.all([a.dispose(),b.dispose()]);
    check(a.diagnostics().closed && !a.diagnostics().wasm.length && !b.diagnostics().queued,"close");
    await denied(run(a,task()),"CLOSED");
    return {checks,seen,imports:before.wasm[0].imports,memory,retired,gpu,mixed};
  }finally{await Promise.all([a.dispose(),b.dispose()]);}
}

async function hosted(browser,engine) {
  const site=await serve(path.join(root,"site")),plain=await serve(path.join(root,"plain"));
  try{
    const visit=await host(browser,plain.origin);
    try{
      await visit.page.goto(plain.origin+"/_empty");
      assert.equal(await visit.page.evaluate(async()=>{
        const api=await import("./aether.js");
        try{await api.createAether({module:"playground"});}catch(e){return e.code;}
      }),"LOAD");
      assert(!plain.hits.includes("/playground.wasm"));
    }finally{await visit.finish();}
    const h=await host(browser,site.origin);
    try{
      const messages=[];
      h.page.on("request",r=>{if(r.method()!=="GET"||r.postData())messages.push(r.method());});
      await h.page.goto(site.origin+"/");
      assert(!site.hits.includes("/playground.wasm") && !site.hits.includes("/scalar.wasm"));
      await h.page.click("#check");await wait(h.page,"checked");
      assert(site.hits.includes("/playground.wasm") && !site.hits.includes("/scalar.wasm"));
      await h.page.click("#close");
      await h.page.goto(site.origin+"/_empty");
      const result=await h.page.evaluate(isolation,{needGpu:requireGpu.includes(engine),
        pair:require("../../examples/web/routed-bell.json")});
      assert.deepEqual(messages,[]);
      return {...result,requests:site.hits,visitor:plain.hits};
    }finally{await h.finish();}
  }finally{site.close();plain.close();}
}
(async()=>{
  const results=await matrix(async(browser,engine)=>{
    const offlineRun=await offline(browser,engine);
    const isolated=await hosted(browser,engine);
    const row={offline:offlineRun,isolated};
    write(path.join(root,engine+".json"),row);
    return row;
  });
  write(path.join(root,"browser.json"),results);
})().catch(e=>{console.error(e);process.exitCode=1;});
