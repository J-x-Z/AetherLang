// Own child process and private profile. CDP uses anonymous pipes, no
// debugging port. Browser automation libraries can force focus emulation,
// which invalidates a document.visibilityState test.
const {spawn}=require("node:child_process");
const fs=require("node:fs");
const path=require("node:path");
const os=require("node:os");
const {once}=require("node:events");
const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));

async function isolated(origin) {
  const {chromium}=require(require.resolve("playwright",{paths:[process.env.PWROOT||process.cwd()]}));
  const profile=fs.mkdtempSync(path.join(os.tmpdir(),"aw-soak-"));
  const chrome=spawn(process.env.BROWSER_BINARY||chromium.executablePath(),[
    "--user-data-dir="+profile,"--remote-debugging-pipe","--no-first-run","--no-default-browser-check",
    "--disable-extensions","--disable-sync","--disable-background-networking","--disable-component-update",
    "--password-store=basic","--use-mock-keychain","--disable-field-trial-config","--disable-breakpad",
    "--disable-component-extensions-with-background-pages","--no-proxy-server","--disable-default-apps","--disable-search-engine-choice-screen",
    "--disable-domain-reliability","--disable-popup-blocking","--enable-gpu","--mute-audio",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1","--window-size=880,750",
    ...(process.env.HEADED?["--window-position=-2500,-2000","--no-focus-on-open"]:["--headless"]),
    "about:blank"
  ],{stdio:["ignore","ignore",process.env.WEB_DEBUG?"inherit":"ignore","pipe","pipe"]});
  let serial=0,input="";
  const active=new Map(),errors=[],external=[];
  const exit=once(chrome,"exit");
  function fail(error){
    for(const [id,item] of active){
      clearTimeout(item.timer);
      item.reject(error);
    }
    active.clear();
  }
  chrome.on("error",fail);chrome.on("exit",()=>fail(Error("browser exited")));
  chrome.stdio[3].on("error",fail);
  chrome.stdio[4].setEncoding("utf8").on("data",part=>{
    input+=part;
    for(let end;(end=input.indexOf("\0"))>=0;){
      const packet=JSON.parse(input.slice(0,end));input=input.slice(end+1);
      if(process.env.WEB_DEBUG && (packet.id || packet.method?.startsWith("Page.") ||
         packet.method?.startsWith("Inspector.") || packet.method==="Network.loadingFailed"))
        console.log((packet.id||packet.method),JSON.stringify(packet).slice(0,150));
      const item=active.get(packet.id);
      if(item){
        clearTimeout(item.timer);active.delete(packet.id);
        if(packet.error)item.reject(Error(packet.error.message));
        else item.resolve(packet.result);
      }else if(packet.method==="Runtime.exceptionThrown"){
        const ex=packet.params.exceptionDetails;
        errors.push(ex.exception?.description||ex.text);
      }else if(packet.method==="Network.requestWillBeSent"){
        const url=new URL(packet.params.request.url);
        if(url.protocol.startsWith("http") && url.origin!==origin)external.push(url.href);
      }
    }
  });
  function send(method,params={},sessionId){
    return new Promise((resolve,reject)=>{
      const id=++serial;
      const timer=setTimeout(()=>{active.delete(id);reject(Error("CDP timeout: "+method));},method==="Browser.close"?1800:method==="Page.navigate"?4500:30000);
      active.set(id,{resolve,reject,timer});
      chrome.stdio[3].write(JSON.stringify({id,method,params,sessionId})+"\0");
    });
  }
  async function close(){
    if(chrome.exitCode===null && chrome.signalCode===null)await send("Browser.close").catch(()=>chrome.kill());
    const force=setTimeout(()=>chrome.kill(),2500);
    try{await exit;}finally{
      clearTimeout(force);fs.rmSync(profile,{recursive:true,force:true,maxRetries:2});
    }
  }
  try{
    const version=await send("Browser.getVersion");
    let handle;
    for(let i=0;i<60 && !handle;i++){
      handle=(await send("Target.getTargets")).targetInfos.find(t=>t.type==="page");
      if(!handle)await wait(50);
    }
    if(!handle)throw Error("no initial page");
    const targetId=handle.targetId;
    const {sessionId}=await send("Target.attachToTarget",{targetId,flatten:true});
    const call=(method,params)=>send(method,params,sessionId);
    const evaluate=async(fn,...args)=>{
      const expression="("+fn.toString()+")(..."+JSON.stringify(args)+")";
      const {result,exceptionDetails}=await call("Runtime.evaluate",{expression,awaitPromise:true,returnByValue:true});
      if(exceptionDetails)throw Error(exceptionDetails.exception?.description||exceptionDetails.text);
      return result.value;
    };
    for(const d of ["Page","Runtime","Network","Performance"])await call(d+".enable");
    await call("Page.navigate",{url:origin+"/"});
    for(let i=0;i<100;i++){
      if(await evaluate(()=>!!document.getElementById("ticks") && +document.getElementById("ticks").textContent>0).catch(()=>false))break;
      if(i===99)throw Error("Mote page did not start: "+await evaluate(()=>document.body.innerText.slice(0,350)));
      await wait(100);
    }
    const second=await send("Target.createTarget",{url:origin+"/_empty",background:true,newWindow:false});
    async function show(front){
      await send("Target.activateTarget",{targetId:front?targetId:second.targetId});
      for(let n=0;n<25;n++){
        const state=await evaluate(()=>document.visibilityState);
        if(state===(front?"visible":"hidden"))return state;
        await wait(40);
      }
      throw Error("browser did not signal real tab visibility");
    }
    return {version,send,call,evaluate,show,close,errors,external,pid:chrome.pid};
  }catch(e){await close();throw e;}
}
module.exports={isolated,wait};
