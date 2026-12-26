"""Web part of tests/bb84.py. Uses the existing AW1 build, no server or downloads."""
import hashlib
import json
from pathlib import Path
import sys


def web(run, compiler, out, controls, browsers):
    source = Path("examples/education/bb84_web.aeth")
    page = out/"bb84.html"
    build = json.loads(run(sys.executable, "-B", "scripts/aether-web.py", source, "--compiler", compiler,
                           "--ui", source.parent/"bb84", "--scalar-only", "--out-dir", out/"web",
                           "--single-file", "-o", page, measure=True))
    (out/"controls.json").write_text(json.dumps(controls)+"\n")
    report = json.loads(run("node", "--input-type=module", "-", out, *browsers, text=OFFLINE))
    report["html_sha256"] = hashlib.sha256(page.read_bytes()).hexdigest()
    report["build"] = build
    return report


OFFLINE = r"""
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import {createRequire} from "node:module";
import {pathToFileURL} from "node:url";
const [root,...engines]=process.argv.slice(2);
const read=name=>fs.readFileSync(path.join(root,name));
const url=name=>pathToFileURL(path.join(root,name)).href;
const reference=JSON.parse(read("aggregate.json"));
const controls=JSON.parse(read("controls.json"));
const {openModule}=await import(url("web/core.mjs"));
const module=await openModule(read("web/scalar.wasm"),{budget:8388608});
assert.deepEqual(module.meta.imports,[]);
const report={node:process.version,imports:module.meta.imports,oracleCases:0,
  rejections:0,maxError:0,offline:[],timedMaximumMs:[]};
function verify(name) {
  const sample=reference[name];
  const input=Float64Array.from(controls[name]);
  const want=sample.total.concat(...sample.rounds);
  const result=module.invoke(input,{capacity:want.length*8});
  assert.equal(result.output.byteLength,want.length*8);
  assert.equal(result.checkpoint.byteLength,0);
  assert.deepEqual(result.events,[]);
  const actual=new Float64Array(result.output.buffer,result.output.byteOffset,want.length);
  for (let i=0;i<want.length;i++) {
    const delta=Math.abs(actual[i]-want[i]);
    report.maxError=Math.max(delta,report.maxError);
    assert.ok(delta<=(i%18>=13 && i%18<=16 ? 3e-15 : 0), name+" "+i);
  }
  assert.equal(module.memory().live,0);
}
for(const name of Object.keys(controls)) {verify(name);report.oracleCases++;}
const input=Float64Array.from(controls.default);
function deny(data,options={},code="INVALID") {
  assert.throws(()=>module.invoke(data,options),e=>e.code===code);
  assert.equal(module.memory().live,0);
  report.rejections++;
}
for(const [i,bad] of [[0,NaN],[1,Infinity],[2,-Infinity],[3,-1],[4,0],[5,2**32],[0,512.5],
                      [1,33],[2,10001],[3,10001],[4,10001],[5,1.5]]){
  const copy=input.slice();
  copy[i]=bad;
  deny(copy);
}
deny(input.slice(0,5));
deny(input,{previous:new Uint8Array(1)});
deny(input,{op:1});
deny(input,{capacity:8*18*13-1},"BUDGET");
verify("default");
for(let i=0;i<3;i++){
  const before=performance.now();
  module.invoke(Float64Array.from(controls.maximum),{capacity:8*18*33});
  report.timedMaximumMs.push(performance.now()-before);
}
report.memory=module.memory();
module.close();

const require=createRequire(import.meta.url);
const pw=engines.length?require(require.resolve("playwright",{paths:[process.env.PWROOT||process.cwd()]})):null;
const pct=p=>p>0 && p<1e-4?"<0.01%":p<1 && p>.9999?">99.99%":(100*p).toFixed(2)+"%";
const count=n=>n.toLocaleString("en-US");
const interval=r=>r[13]===-1?"缺测":pct(r[14])+" – "+pct(r[15]);

for (const engine of engines) {
  const home=path.join(root,"browser-"+engine);
  fs.mkdirSync(home,{recursive:true});
  const browser=await pw[engine].launch({headless:true,timeout:75000,
    args:engine==="chromium"?["--disable-gpu","--disable-webgl","--disable-features=WebGPU"]:[],
    env:{...process.env,HOME:home,CFFIXED_USER_HOME:home}});
  try{
    const ctx=await browser.newContext({offline:true,viewport:{width:1280,height:1000},
      reducedMotion:"no-preference",locale:"zh-CN"});
    const external=[],errors=[],workers=new Set();
    await ctx.route("**/*",route=>{
      const dest=new URL(route.request().url());
      if(["file:","blob:","data:"].includes(dest.protocol))return route.continue();
      external.push(dest.protocol);
      return route.abort();
    });
    const page=await ctx.newPage();
    page.setDefaultTimeout(12000);
    page.on("pageerror",e=>errors.push(e.message));
    page.on("console",m=>{if(m.type()==="error")errors.push(m.text().slice(0,200));});
    page.on("worker",worker=>{workers.add(worker);worker.once("close",()=>workers.delete(worker));});
    await page.goto(url("bb84.html"));
    async function wait(phase) {
      await page.waitForFunction(v=>["error",v].includes(document.body.dataset.phase),phase);
      assert.equal(await page.locator("body").getAttribute("data-phase"),phase,
                   await page.locator("#status").textContent());
    }
    const row={engine,version:browser.version(),cases:[],widths:[],external,errors};
    row.environment=await page.evaluate(()=>({protocol:location.protocol,isolated:crossOriginIsolated,
      network:navigator.onLine,wasm:typeof WebAssembly==="object"}));
    assert.equal(row.environment.protocol,"file:");
    assert.equal(row.environment.isolated,false);
    assert.equal(row.environment.network,false);
    assert.equal(row.environment.wasm,true);
    async function check(name) {
      await wait("ready");
      const observed=await page.evaluate(()=>{
        const ids=["qber","expected","interval","engine","coverage","cost","sent","matched","tested",
                   "z0","z1","xp","xm","zz","zx","xz","xx"];
        return {labels:Object.fromEntries(ids.map(id=>[id,document.getElementById(id).textContent])),
          readings:document.querySelectorAll(".reading").length,
          rows:Array.from(document.querySelectorAll("#rows tr"),r=>Array.from(r.cells,c=>c.textContent))};
      });
      const {labels,readings,rows}=observed,{total:t,rounds}=reference[name];
      assert.match(labels.engine,/WASM.*FP64.*Worker/);
      assert.equal(labels.qber,t[13]<0?"缺测":pct(t[13]));
      assert.equal(labels.expected,pct(t[16]));
      assert.equal(labels.interval,interval(t));
      assert.equal(labels.sent,count(controls[name][0]*controls[name][1])+" 次");
      assert.equal(labels.matched,count(t[4]+t[7])+" 同基");
      assert.equal(labels.tested,count(t[9]+t[10])+" 次");
      ["z0","z1","xp","xm","zz","zx","xz","xx"].forEach((id,i)=>assert.equal(labels[id],count(t[i])));
      assert.equal(readings,rounds.filter(r=>r[13]>=0).length);
      assert.equal(rows.length,rounds.length);
      assert.ok(labels.coverage.includes(t[17]+" / "+readings));
      rounds.forEach((r,i)=>{
        assert.deepEqual(rows[i],[String(i+1),count(r[4]+r[7]),count(r[9]+r[10]),count(r[11]+r[12]),
                                  r[13]<0?"缺测":pct(r[13]),interval(r)]);
      });
      row.cases.push({name,readings,qber:labels.qber,time:labels.cost});
    }
    async function config(name) {
      await page.evaluate(c=>{
        const ids=["pulses","rounds","px","pz","sample","seed"];
        ids.forEach((id,i)=>document.getElementById(id).value= i>=2 && i<=4?c[i]/100:c[i]);
        document.getElementById("sample").dispatchEvent(new Event("input"));
      },controls[name]);
      await check(name);
    }
    async function layout(w) {
      await page.setViewportSize({width:w,height:w<800?780:1000});
      await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
      const dimensions=await page.evaluate(()=>{
        const box=document.querySelector("#graph").getBoundingClientRect();
        const clipped=Array.from(document.querySelectorAll(".summary strong,.section-title,.counts,#states,aside"))
          .filter(node=>node.scrollWidth>node.clientWidth+2 && node.clientWidth>0).map(n=>n.id||n.className);
        return {width:innerWidth,page:document.documentElement.scrollWidth,graph:box.width,clipped};
      });
      assert.ok(dimensions.page<=w+1 && dimensions.graph>175,JSON.stringify(dimensions));
      assert.deepEqual(dimensions.clipped,[]);
      row.widths.push(dimensions);
    }
    await check("default");
    assert.equal(await page.locator("#still").isChecked(),false);
    await page.locator("#still").check();
    assert.equal(await page.locator(".reading").first().evaluate(n=>getComputedStyle(n).animationName),"none");
    await layout(1280);
    await page.screenshot({path:path.join(root,engine+"-desktop.png"),fullPage:true,animations:"disabled"});
    await layout(390);
    await page.screenshot({path:path.join(root,engine+"-mobile.png"),fullPage:true,animations:"disabled"});
    await page.click("#ideal");await check("ideal");
    await page.click("#xOnly");await check("xOnly");
    await page.click("#both");await check("default");
    await page.fill("#seed","9999999999");await wait("invalid");
    assert.equal(await page.locator("#measurements").isVisible(),false);
    await page.fill("#seed","731");await check("default");
    await config("emptyRound");
    await config("zOnly");
    await config("maximum");
    await layout(320);
    await page.click("#detail summary");
    assert.equal(await page.locator("#rows").isVisible(),true);
    await layout(810);
    await layout(1024);
    await config("high");
    await layout(320);
    await page.click("#reset");await check("default");
    // An expensive obsolete call cannot replace the latest settings.
    await page.evaluate(()=>{
      document.getElementById("pulses").value=32768;
      document.getElementById("rounds").value=32;
      document.getElementById("rounds").dispatchEvent(new Event("input"));
      document.getElementById("reset").click();
    });
    await check("default");
    row.liveWorkers=workers.size;
    assert.equal(row.liveWorkers,1);
    await page.click("#power");await wait("closed");
    assert.equal(await page.locator("#lab").isVisible(),false);
    for(let i=0;i<50 && workers.size;i++)await new Promise(r=>setTimeout(r,40));
    assert.equal(workers.size,0);
    row.closedWorkers=row.liveWorkers;
    await page.click("#power");await check("default");
    await page.emulateMedia({reducedMotion:"reduce"});
    await page.reload();
    await check("default");
    assert.equal(await page.locator("#still").isChecked(),true);
    await ctx.close();
    assert.deepEqual(external,[]);
    assert.deepEqual(errors,[]);
    report.offline.push(row);
  }finally{await browser.close();}
}
console.log(JSON.stringify(report));
"""
