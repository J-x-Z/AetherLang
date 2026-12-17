// Same published bytes for all origins and browser engines.
// node tests/web/ui.cjs <package> [results.json] [directory with key.pem and cert.pem]
const {serve,matrix,host,write}=require("./harness.cjs");
const {pathToFileURL}=require("node:url");
const {execFileSync}=require("node:child_process");
const fs=require("node:fs"),path=require("node:path"),os=require("node:os");
const assert=require("node:assert/strict");
const [dir,out,tls]=process.argv.slice(2);
const root=path.resolve(dir);
const scratch=fs.mkdtempSync(path.join(os.tmpdir(),"aw-ui-"));
const quick=process.env.MINIMAL==="1";
const num=x=>Number(x.replace("%","").replace(",",""));
const exact=(x,y,epsilon=1e-6)=>assert(Math.abs(x-y)<epsilon,x+" vs "+y);
const text=(p,id)=>p.locator("#"+id).textContent();
async function until(p,id,substring){
  await p.waitForFunction(([key,part])=>document.getElementById(key).textContent.includes(part),[id,substring]);
}
async function input(p,id,value){
  await p.locator("#"+id).evaluate((el,value)=>{
    el.value=String(value);el.dispatchEvent(new Event("input",{bubbles:true}));
  },value);
}
async function download(p,id){
  const [d]=await Promise.all([p.waitForEvent("download",{timeout:5500}),p.click("#"+id)]);
  const data=fs.readFileSync(await d.path());await d.delete();
  return data;
}
async function fit(p){
  await until(p,"slope","1.81956");
  const initial=await text(p,"slope");
  await p.click("#exact");await input(p,"steps",64);
  await until(p,"bias","-0.50000");
  exact(+await text(p,"slope"),2);
  const src=path.join(scratch,"fit.bin"),dest=src+".out";
  fs.writeFileSync(src,Buffer.from(Float64Array.of(-4.5,-2.5,-.5,1.5,3.5,64).buffer));
  execFileSync(path.join(root,"native/fit"),[src,"-",dest,"-"],{stdio:"pipe"});
  const native=fs.readFileSync(dest);
  exact(+await text(p,"bias"),native.readDoubleLE(8));
  exact(+await text(p,"error"),native.readDoubleLE(16));
  await p.locator("#y1").fill("bad");await p.waitForSelector("#problem");
  await p.click("#down");await p.waitForFunction(()=>Number(document.getElementById("slope").textContent)<0);
  await p.locator(".point").first().press("ArrowUp");
  assert.equal(await p.inputValue("#y0"),"4.3");
  await p.click("#reset");await until(p,"slope",initial);
  return {initial,negative:true,matchNative:true,backend:await text(p,"engine")};
}
async function lab(p,mode,engine){
  const ready=()=>until(p,"status","本地运行完成");
  await ready();
  const init=num(await text(p,"probability"));
  exact(init/100,(1-Math.sin(68*Math.PI/180)*Math.cos(124*Math.PI/180))/2,2e-6);
  const stats={initial:init,backend:await text(p,"backendName")};
  await input(p,"theta",90);await input(p,"phi",0);await ready();
  exact(num(await text(p,"probability")),0,.001);
  await input(p,"phi",90);
  await input(p,"seed",137);await input(p,"shots",1000);
  await ready();exact(num(await text(p,"probability")),50,.002);
  const counts=await p.locator("#bars b").allTextContents();
  assert.equal(counts.map(Number).reduce((s,n)=>s+n,0),1000);
  stats.counts=counts;
  await until(p,"purity","0.5000");
  await p.click("#entangle");await ready();await until(p,"purity","1.0000");
  await p.click("#entangle");await ready();
  await p.evaluate(()=>{document.getElementById("run").click();document.getElementById("cancel").click();});
  await until(p,"status","已取消");
  await p.click("#run");await ready();
  await p.click('[data-tab="editor"]');
  await p.click("#run");await ready();
  await until(p,"correlation","11  50.00%");
  await p.locator("#source").fill("fn kernel() {\n let q:QReg=qreg(2); init(q);\n x(q[8]); suspend(); reset(q); qfree(q); }");
  await p.click("#run");await p.waitForSelector("#problem");
  assert.match(await text(p,"problem"),/editor\.aeth:3:\d+/);
  await p.locator("#source").fill("fn kernel(){let q:QReg=qreg(2); init(q); ry(q[0],0.75); cx(q[0],q[1]); suspend(); reset(q); qfree(q);}");
  await p.click("#run");await ready();
  const changed=await text(p,"probability");
  exact(num(changed)/100,Math.sin(.375)**2,2e-6);
  stats.compiled=changed;
  if(mode==="http" && !quick){
    const task=await download(p,"export"),checkpoint=await download(p,"save");
    const parsed=JSON.parse(task);
    assert.equal(parsed.program.gates[0].angle,.75);
    assert.equal(checkpoint.readUInt32LE(0),0x31535641);
    await p.click("#next");await until(p,"tick","第 2 步");
    const second=await text(p,"probability");
    await p.setInputFiles("#stateFile",{name:"first.avs",mimeType:"application/octet-stream",buffer:checkpoint});
    await until(p,"status","已恢复快照");
    assert.equal(await text(p,"probability"),changed);
    await until(p,"statNote","不消耗随机数");
    await p.click("#next");await until(p,"tick","第 2 步");
    assert.equal(await text(p,"probability"),second);
    const corrupt=Buffer.from(checkpoint);corrupt[32]^=2;
    await p.setInputFiles("#stateFile",{name:"bad.avs",mimeType:"application/octet-stream",buffer:corrupt});
    await until(p,"problem","CORRUPT");
    assert.equal(await text(p,"probability"),second);
    await p.setInputFiles("#taskFile",{name:"first.json",mimeType:"application/json",buffer:task});
    await ready();assert.equal(await text(p,"probability"),changed);
    stats.roundTrip={taskBytes:task.length,stateBytes:checkpoint.length,second,rollback:true};
  }
  await p.click('[data-tab="portable"]');
  const sample=JSON.parse(fs.readFileSync(path.join(root,"bell.json")));
  await p.locator("#json").fill('{"version":1,'+JSON.stringify(sample).slice(1));
  await p.click("#run");await p.waitForSelector("#problem");
  await until(p,"problem","JSON_DUPLICATE");
  await p.locator("#json").fill(JSON.stringify({...sample,budget:1024}));
  await p.click("#run");await until(p,"problem","BUDGET");
  await p.locator("#json").fill(JSON.stringify(sample));
  await p.click("#run");await ready();exact(num(await text(p,"probability")),50,.002);
  if(mode==="https"&&!quick && (process.env.REQUIRE_GPU||"").split(",").includes(engine)){
    await p.click("#compare");await p.waitForSelector("#notice");await until(p,"backendName","WebGPU");
    stats.compare=await text(p,"notice");
  }
  return stats;
}
async function mote(p,where){
  const ticks=()=>p.evaluate(()=>[+document.querySelector("#ticks").textContent,+document.querySelector("#stage").dataset.frame]);
  await p.waitForFunction(()=>+document.getElementById("ticks").textContent>=3);
  const init=await ticks();
  await p.click("#freeze");
  await p.waitForTimeout(150);
  const stopped=await ticks();await p.waitForTimeout(220);
  const active=await ticks();
  assert.equal(active[0],stopped[0]);assert(active[1]>stopped[1]);
  exact(num(await text(p,"radius")),.4-.1*num(await text(p,"z")),.00006);
  await p.click("#lock");await input(p,"drive",80);await p.click("#freeze");
  await until(p,"angle","0.284");
  await p.locator("#stage").tap({position:{x:124,y:140}});await until(p,"shape","月兔");
  await p.locator("#stage").press("Enter");await until(p,"shape","星鳐");
  await p.click("#low");
  await p.setViewportSize({width:844,height:390});await p.waitForTimeout(310);
  assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await p.setViewportSize({width:390,height:844});await p.waitForTimeout(240);
  await p.click("#pause");await p.waitForTimeout(180);const a=await ticks();await p.waitForTimeout(200);
  assert.deepEqual(await ticks(),a);await p.click("#pause");await p.waitForTimeout(290);
  assert((await ticks())[0]>a[0]);
  const rendered=await text(p,"render");
  if(where==="file")assert.equal(rendered,"Canvas 2D");
  return {backend:await text(p,"compute"),rendered,init,stopped,active,paused:a,touch:true,orientation:true};
}
(async()=>{
  const http=await serve(path.join(root,"public"));
  const https=tls?await serve(path.join(root,"public"),{tls}):null;
  const modes=quick?["http"]:["http","file","file-default",...(https?["https"]:[])];
  try{
    const report=await matrix(async(browser,engine)=>{
      const checks=[];
      // A loopback URL is potentially trustworthy even over HTTP. Keep the
      // server local but exercise an ordinary, insecure origin in CPU CI.
      const plain=quick && engine==="chromium";
      const httpOrigin=plain?http.origin.replace("127.0.0.1","aether-plain.test"):http.origin;
      for(const mode of modes){
        for(const [name,test] of Object.entries({fit,lab,mote})){
          const baseline=mode==="http"||mode==="file";
          const origin=mode.startsWith("file")?null:(mode==="http"?httpOrigin:https.origin);
          const h=await host(browser,origin,{viewport:{width:390,height:844},hasTouch:true,acceptDownloads:true});
          const p=h.page;
          p.setDefaultTimeout(10500);
          const url=!origin?pathToFileURL(path.join(root,"offline",name+".html")).href:origin+"/"+name+"/";
          if(!origin)await h.ctx.setOffline(true);
          const at=performance.now();
          try{
            await p.goto(url+(baseline?"?baseline"+(mode==="file"||quick?"&canvas":""):""));
            await p.waitForFunction(name=>{
              const id={fit:"slope",lab:"probability",mote:"ticks"}[name];
              const t=document.getElementById(id).textContent;
              return t!=="—" && t!=="0";
            },name);
            const firstResultMs=performance.now()-at;
            const nav=await p.evaluate(()=>({
              isolated:!!self.crossOriginIsolated,secure:isSecureContext,
              width:document.documentElement.scrollWidth,viewport:innerWidth,
              navMs:performance.getEntriesByType("navigation")[0]?.duration,
              timings:performance.getEntriesByType("resource").filter(r=>r.name.startsWith("http")).map(r=>({
                name:r.name.split("/").at(-1),ms:r.duration,bytes:r.encodedBodySize})),
            }));
            assert(!nav.isolated && nav.width<=nav.viewport+1,JSON.stringify(nav));
            if(plain)assert.equal(nav.secure,false,"expected an ordinary HTTP origin");
            const before=h.events.requests.slice();
            assert(!before.some(f=>f.endsWith("/playground.wasm")),"eager compiler");
            const result=await test(p,mode,engine);
            if(baseline){
              assert.match(result.backend,/标量/);
              assert(!h.events.requests.some(f=>/simd\.wasm|statevector\.wgsl|gpu\.mjs/.test(f)));
            }
            if(!origin)assert(!h.events.requests.some(f=>f.endsWith(".wasm")||f.endsWith(".mjs")));
            const resources=h.events.requests.filter(f=>f.startsWith("/"+name+"/")).map(f=>f.split("/").at(-1));
            await h.finish();
            console.log(engine,mode,name,"PASS");
            checks.push({mode,name,firstResultMs,...nav,...result,resources});
          }catch(e){
            console.error(engine,mode,name,await p.evaluate(()=>document.body.innerText.slice(-480)).catch(()=>"closed"));
            throw e;
          }
        }
      }
      const h=await host(browser,httpOrigin);
      await h.page.goto(httpOrigin+"/embed.html");
      await h.page.frameLocator("iframe").locator("#compute").filter({hasText:/WASM/}).waitFor();
      await h.finish();
      return {checks,iframe:true};
    });
    write(out,report);
  }finally{http.close();https?.close();fs.rmSync(scratch,{recursive:true,force:true});}
})().catch(e=>{console.error(e);process.exitCode=1;});
