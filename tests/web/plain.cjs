const {serve,host,matrix}=require("./harness.cjs");
const {spawnSync}=require("node:child_process");
const {pathToFileURL}=require("node:url");
const fs=require("node:fs"),path=require("node:path"),assert=require("node:assert/strict");
const dir=path.resolve(process.argv[2]);
(async()=>{
  const native=spawnSync(path.join(dir,"fold-native"));
  assert.equal(native.status,66);
  const manifest=JSON.parse(fs.readFileSync(path.join(dir,"fold/manifest.json")));
  assert.equal(manifest.entry,"main");
  assert(!manifest.simd&&!manifest.webgpu&&!manifest.playground);
  assert.deepEqual(Object.keys(manifest.files).filter(f=>/\.wasm$|\.wgsl$/.test(f)),["scalar.wasm"]);
  const server=await serve(path.join(dir,"fold"));
  try{
    await matrix(async browser=>{
      for(const offline of [true,false]){
        const h=await host(browser,offline?null:server.origin);
        if(offline)await h.ctx.setOffline(true);
        await h.page.goto(offline?pathToFileURL(path.join(dir,"fold.html")).href:server.origin+"/");
        await h.page.click("#run",{timeout:8000});
        await h.page.waitForFunction(()=>document.querySelector("#result").textContent==="Exit code 66",
          null,{timeout:4000});
        await h.finish();
      }
    });
  }finally{server.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
