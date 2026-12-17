// Local static test origin. No upload routes, stateful API or compute service.
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const launchers = require(require.resolve("playwright", {paths:[process.env.PWROOT||process.cwd()]}));
const types={html:"text/html;charset=utf-8",mjs:"text/javascript",js:"text/javascript",
  json:"application/json",css:"text/css",wasm:"application/wasm",wgsl:"text/plain",svg:"image/svg+xml"};

async function serve(dir,{tls,mime=true,csp=true,reference}={}) {
  const root=fs.realpathSync(dir);
  const server=tls?require("node:https").createServer({
    key:fs.readFileSync(path.join(tls,"key.pem")),cert:fs.readFileSync(path.join(tls,"cert.pem"))
  }):require("node:http").createServer();
  const hits=[];
  server.on("request",(req,res)=>{
    try {
      const route=decodeURIComponent(new URL(req.url,"http://localhost").pathname);
      hits.push(route);
      if(reference && route==="/__reference.bin"){
        res.writeHead(200,{"content-type":"application/octet-stream","cache-control":"no-store"});
        return fs.createReadStream(reference).on("error",()=>res.destroy()).pipe(res);
      }
      if (route==="/favicon.ico")return res.writeHead(204).end();
      if (route==="/_empty" || route==="/lab/_empty" || route==="/mote/_empty")return res.writeHead(200,{"content-type":"text/html"}).end("<!doctype html><title>Test host</title>");
      const file=fs.realpathSync(path.resolve(root,"."+route+(route.endsWith("/")?"index.html":"")));
      if(!file.startsWith(root+path.sep)||!fs.statSync(file).isFile())throw Error();
      let type=types[path.extname(file).slice(1)]||"application/octet-stream";
      if(!mime && type==="application/wasm")type="application/octet-stream";
      const headers={"content-type":type,"cache-control":"no-store","x-content-type-options":"nosniff"};
      if(csp && !file.endsWith(".html.inline"))
        headers["content-security-policy"]="default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self'; style-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'";
      res.writeHead(200,headers);
      fs.createReadStream(file).on("error",()=>res.destroy()).pipe(res);
    }catch{res.writeHead(404).end("Not found");}
  });
  await new Promise((ok,err)=>server.on("error",err).listen(0,"127.0.0.1",ok));
  return {origin:(tls?"https":"http")+"://127.0.0.1:"+server.address().port,hits,
    close(){server.close();server.closeAllConnections();}};
}

async function launch(name) {
  const args={headless:!process.env.HEADED};
  if(name==="chromium")Object.assign(args,{channel:"chromium",args:process.env.MINIMAL==="1"?
    ["--disable-gpu","--disable-webgl","--disable-features=WebGPU",
     "--host-resolver-rules=MAP aether-plain.test 127.0.0.1","--proxy-bypass-list=aether-plain.test"]:["--enable-gpu"]});
  // Opt in only for a dedicated Linux hardware run. Never affect the
  // default-browser measurement or the deliberately GPU-free CI run.
  if(name==="chromium" && process.platform==="linux" && process.env.WEB_TEST_VULKAN==="1" &&
     process.env.MINIMAL!=="1"){
    args.args.push("--enable-features=Vulkan","--use-angle=vulkan","--use-vulkan=native","--disable-vulkan-surface");
  }
  if(name==="firefox" && process.env.FIREFOX_TEST_HOME)
    args.env={...process.env,HOME:process.env.FIREFOX_TEST_HOME,CFFIXED_USER_HOME:process.env.FIREFOX_TEST_HOME};
  if(process.env.BROWSER_BINARY)args.executablePath=process.env.BROWSER_BINARY;
  return launchers[name].launch(args);
}
async function matrix(fn,defaultEngines="chromium,firefox,webkit") {
  const results=[];
  for(const name of (process.env.ENGINES||defaultEngines).split(",")){
    const b=await launch(name);
    try {
      const row=await fn(b,name);
      results.push({engine:name,version:b.version(),...row});
      console.log(name,b.version(),"PASS");
    }finally{await b.close();}
  }
  return results;
}
async function host(browser,origin,options={}) {
  const ctx=await browser.newContext({ignoreHTTPSErrors:true,...options});
  const events={external:[],errors:[],requests:[]};
  await ctx.route("**/*",route=>{
    const url=new URL(route.request().url());
    if(["file:","blob:","data:"].includes(url.protocol) || url.origin===origin){
      events.requests.push(url.pathname);return route.continue();
    }
    events.external.push(url.href);return route.abort();
  });
  const page=await ctx.newPage();
  page.on("pageerror",e=>{events.errors.push(String(e));console.error("pageerror",e.message);});
  if(process.env.WEB_DEBUG)page.on("console",m=>console.error(m.type(),m.text().slice(0,500)));
  return {page,events,ctx,async finish(){
    await ctx.close();
    assert.deepEqual(events.external,[]);
    assert.deepEqual(events.errors,[]);
  }};
}
function write(file,data){
  if(file)fs.writeFileSync(file,JSON.stringify(data,null,2)+"\n");
  else console.log(JSON.stringify(data));
}
module.exports={serve,matrix,host,launch,write};
