import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import {createRequire} from "node:module";
import {pathToFileURL} from "node:url";
const [root,...engines]=process.argv.slice(2);
const read=name=>fs.readFileSync(path.join(root,name));
const url=name=>pathToFileURL(path.join(root,name)).href;
const {reference,limit,async: protectedRuns=[]}=JSON.parse(read("reference.json"));
const {openModule}=await import(url("web/core.mjs"));
const app=await openModule(read("web/scalar.wasm"),{budget:16*1048576});
const report={node:process.version,imports:app.meta.imports,maxAbs:0,cases:0,rejected:0,offline:[]};
function compare(values,ref){
  for(const [i,v] of values.entries()){
    const e=Math.abs(v-ref[i]);
    assert(e<=limit,"index "+i+" delta "+e);
    report.maxAbs=Math.max(e,report.maxAbs);
  }
}
function call(i){
  const input=read(i+".in");
  const result=app.invoke(input,{op:reference[i].op,capacity:240});
  assert.equal(result.output.length,240);assert.equal(result.checkpoint.length,0);
  const values=new Float64Array(result.output.buffer,result.output.byteOffset,30);
  compare(values,reference[i].native);
  if (i===0 && !report.protectedDeltas) {
    report.protectedDeltas=protectedRuns.map(r=>Math.abs(r.probability-values[1]));
    assert(report.protectedDeltas.every(e=>e<=limit));
  }
  assert.equal(app.memory().live,0);
  report.cases++;
}
for(let i=0;i<reference.length;i++)call(i);
function reject(input,options={}){
  assert.throws(()=>app.invoke(input,{capacity:240,...options}),e=>typeof e.code==="string"&&e.code!=="TRAP");
  assert.equal(app.memory().live,0);report.rejected++;
}
for(const [i,x] of [[0,NaN],[1,Infinity],[0,-4.01],[2,0],[2,4097],[2,1.5],[3,-.1],[3,.51],[4,0],[4,2**32],[4,1.5]]){
  const copy=read("0.in");copy.writeDoubleLE(x,8*i);reject(copy);
}
for(const off of [40,44,48,48+40,48+392,48+392+40,48+392+320]){
  const copy=read("0.in");copy[off]^=1;reject(copy);
}
reject(read("0.in").subarray(0,47));
reject(read("0.in"),{op:1});reject(read("0.in"),{op:3});
reject(read("0.in"),{op:2,capacity:239});reject(read("0.in"),{op:2,previous:Uint8Array.of(1)});
reject(read("0.in").subarray(0,47),{op:2});reject(read("0.in"),{capacity:239});reject(read("0.in"),{previous:Uint8Array.of(1)});
for(let i=0;i<256;i++)call(i%reference.length);
report.memory=app.memory();
app.close();
const require=createRequire(import.meta.url);
const pw=engines.length?require(require.resolve("playwright",{paths:[process.env.PWROOT||process.cwd()]})):null;
for(const engine of engines){
  const home=path.join(root,"home-"+engine);
  fs.mkdirSync(home,{recursive:true});
  const browser=await pw[engine].launch({headless:true,timeout:45000,
    args:engine==="chromium"?["--disable-gpu","--disable-webgl","--disable-features=WebGPU"]:[],
    env:{...process.env,HOME:home,CFFIXED_USER_HOME:home}});
  try{
    const ctx=await browser.newContext({offline:true,viewport:{width:1240,height:1000},locale:"zh-CN",
        reducedMotion:"reduce"});
    const page=await ctx.newPage();
    const errors=[],net=[],workers=[];
    page.on("worker",w=>workers.push(w.url().split(":")[0]));
    page.on("pageerror",e=>errors.push(e.message.slice(0,120)));
    page.on("request",req=>{if(/^https?:/.test(req.url()))net.push(req.url().split(":")[0]);});
    await page.addInitScript(()=>{Object.defineProperty(navigator,"gpu",{value:undefined,configurable:true});});
    await page.goto(url("compare.html"));
    const result=()=>page.locator("#results").evaluate(e=>JSON.parse(e.dataset.values));
    const ready=()=>page.waitForSelector("#results[data-values]",{timeout:8000});
    await ready();
    assert.equal(await page.evaluate(()=>crossOriginIsolated),false);
    assert.match(await page.innerText("#backend"),/标量/);
    compare(await result(),reference[0].native);
    await page.screenshot({path:path.join(root,engine+"-desktop.png"),fullPage:true});
    await page.click("#reroll");
    await page.waitForFunction(()=>document.querySelector("#cost").textContent.includes("12。"));
    compare(await result(),reference[1].native);
    await page.click("#reset");
    for(const entry of reference.slice(2)){
      if(entry.op===2&&entry.args[4]===12){
        await page.click("#reroll");
        await page.waitForFunction(()=>document.querySelector("#cost").textContent.includes("12。"));
        compare(await result(),entry.native);
        await page.click("#reset");
        continue;
      }
      await page.evaluate(([x,y,n,flip,,measurement])=>{
        for(const [id,v] of Object.entries({x,y,shots:n,flip:Math.round(flip*100),measurement})){
          const el=document.getElementById(id);el.value=v;el.dispatchEvent(new Event("input"));
        }
      },[...entry.args,entry.op]);
      await page.waitForFunction(([n,p,op,seed])=>{
        const s=document.querySelector("#results").dataset.values;
        return s&&JSON.parse(s)[4]===n&&JSON.parse(s)[7]===p&&
          document.querySelector("#unit").textContent===(op?"四位比特串":"单比特样本")&&
          document.querySelector("#cost").textContent.includes(seed+"。");
      },[entry.native[4],entry.native[7],entry.op,entry.args[4]]);
      compare(await result(),entry.native);
    }
    const plot=await page.locator("#scatter").boundingBox();
    await page.mouse.move(plot.x+plot.width*.6,plot.y+plot.height*.4);
    await page.mouse.down();
    for(let j=0;j<12;j++)await page.mouse.move(plot.x+plot.width*(.2+.02*j),plot.y+plot.height*.3);
    await page.mouse.up();
    assert.notEqual(await page.inputValue("#x"),"1");
    await page.click("#reset");
    await page.waitForFunction(()=>document.querySelector("#draws").textContent==="1024");
    assert.equal(await page.inputValue("#measurement"),"0");
    await page.setViewportSize({width:390,height:844});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
    await page.screenshot({path:path.join(root,engine+"-narrow.png"),fullPage:true});
    const webCrypto=await page.evaluate(()=>Boolean(globalThis.crypto?.subtle));
    await page.locator("summary").click();
    if(webCrypto){
      // Ephemeral, non-persisted key bytes never cross the browser boundary.
      const provide=async damage=>page.evaluate(async ({payload,damage})=>{
        const raw=crypto.getRandomValues(new Uint8Array(32)),iv=crypto.getRandomValues(new Uint8Array(12));
        const key=await crypto.subtle.importKey("raw",raw,"AES-GCM",false,["encrypt"]);
        const sealed=new Uint8Array(await crypto.subtle.encrypt({name:"AES-GCM",iv},key,Uint8Array.from(atob(payload),c=>c.charCodeAt(0))));
        if(damage)sealed[sealed.length-1]^=1;
        for(const [id,buf] of Object.entries({keyFile:raw,ivFile:iv,cipherFile:sealed})){
          const dt=new DataTransfer();
          dt.items.add(new File([buf],"test.bin"));
          document.getElementById(id).files=dt.files;
        }
        raw.fill(0);
        document.getElementById("open").requestSubmit();
      },{payload:read("0.in").subarray(48+392).toString("base64"),damage});
      await provide(false);
      await page.waitForFunction(()=>document.getElementById("source").textContent==="本机测试权重");
      compare(await result(),reference[0].native);
      await provide(true);
      await page.waitForFunction(()=>document.querySelector("#local").textContent.includes("未加载"));
      assert.equal(await page.getAttribute("#results","data-values"),null);
      assert.equal(await page.inputValue("#keyFile"),"");
      await page.click("#reset");await ready();compare(await result(),reference[0].native);
    }else assert(await page.isDisabled("#unlock"));
    await page.goto("about:blank");
    assert.deepEqual(net,[]);assert.deepEqual(errors,[]);
    assert.deepEqual(workers,["blob"]);
    report.offline.push({engine,version:browser.version(),net,workers,webCrypto,widths:[1240,390]});
    await ctx.close();
  }finally{await browser.close();}
}
console.log(JSON.stringify(report));
