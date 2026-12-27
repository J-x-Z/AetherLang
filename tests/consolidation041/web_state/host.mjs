// Launch the SDK's Worker protocol in real, isolated Node worker_threads.
// Hold a completed reply on demand to deterministically deliver a stale result.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import {pathToFileURL} from "node:url";
import {Worker as NodeWorker} from "node:worker_threads";
import {createHash} from "node:crypto";
export const sha=a=>createHash("sha256").update(a).digest("hex");
Object.defineProperty(globalThis,"performance",{value:{now:()=>0}});
export function bundle(folder){
  const root=pathToFileURL(path.resolve(folder)+path.sep);
  const url=name=>new URL(name,root);
  const read=name=>fs.readFileSync(url(name));
  const m=JSON.parse(read("manifest.json"));
  assert.equal(m.schema,"aether.web/1");
  assert.equal(m.abi,1);
  assert.equal(m.profile,"quantum");
  for(const file of ["core.mjs","worker.mjs","aether.js","gpu.mjs",
    "statevector.wgsl","scalar.wasm","simd.wasm"]){
    const data=read(file);
    assert.equal(data.length,m.files[file].bytes);
    assert.equal(sha(data),m.files[file].sha256);
  }
  return {url,read,id:{version:m.version,manifest:sha(read("manifest.json")),
    gpu:sha(read("gpu.mjs")),worker:sha(read("worker.mjs")),
    scalar:sha(read("scalar.wasm")),simd:sha(read("simd.wasm"))}};
}
export async function host(folder){
  const pkg=bundle(folder);
  const wait=[],threads=[];
  // The SDK loads only the verified, local manifest in this process.
  globalThis.fetch=async url=>{
    assert.equal(url.href,pkg.url("manifest.json").href);
    return {ok:true,json:async()=>JSON.parse(pkg.read("manifest.json"))};
  };
  globalThis.Worker=class {
    constructor(entry){
      assert.equal(entry.href,pkg.url("worker.mjs").href);
      this.thread=new NodeWorker(new URL("./worker-host.mjs",import.meta.url),
          {workerData:{entry:entry.href}});
      threads.push(this);
      this.thread.on("error",e=>this.onerror(e));
      this.thread.on("messageerror",e=>this.onmessageerror(e));
      this.thread.on("message",packet=>{
        const {mockStats,...data}=packet;
        this.stats=mockStats;
        const receive=this.onmessage;
        const deliver=()=>receive({data});
        if(this.held && data.id>0){
          const done=this.held;this.held=null;
          done({deliver,data});return;
        }
        deliver();
      });
    }
    hold(){
      assert(!this.held);
      return new Promise(resolve=>this.held=resolve);
    }
    postMessage(data,transfer){this.thread.postMessage(data,transfer);}
    terminate(){wait.push(this.thread.terminate());}
  };
  const {createAether}=await import(pkg.url("aether.js"));
  return {pkg,createAether,threads,done:()=>Promise.all(wait)};
}
export const bell={version:1,requires:"state",precision:32,shots:257,seed:731,batch:1,
  axis:0,output:"checkpoint",budget:32*1048576,work:536870912,
  program:{qubits:2,gates:[{op:"h",q:[0]},{op:"cx",q:[0,1]}]}};
export const flip={...bell,program:{qubits:2,gates:[{op:"x",q:[0]}]}};
