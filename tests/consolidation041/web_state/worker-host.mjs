// Node-only host for the distribution's actual worker.mjs. No browser or GPU.
// The mock only supplies lifecycle events and fixed, well-formed readbacks.
// It never executes shader code. A constant clock keeps this test untimed.
import {parentPort,workerData} from "node:worker_threads";
import {readFileSync} from "node:fs";
import assert from "node:assert/strict";
Object.defineProperty(globalThis,"performance",{value:{now:()=>0}});
globalThis.self=globalThis;
globalThis.fetch=async url=>{
  assert.equal(url.protocol,"file:");
  assert.equal(new URL(".",url).href,new URL(".",workerData.entry).href);
  const file=Uint8Array.from(readFileSync(url));
  file.ok=true;
  return file;
};
import {stats,setFault} from "./mock-gpu.mjs";
Object.defineProperty(globalThis,"postMessage",{value:(packet,transfer)=>
  parentPort.postMessage({...packet,mockStats:{...stats}},transfer)});
await import(workerData.entry);
parentPort.on("message",data=>{
  setFault(data.opts?.fault);
  self.onmessage({data}).catch(e=>{throw e;});
});
