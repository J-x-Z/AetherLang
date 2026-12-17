// Exercise the actual adapter boundary before creating a GPUDevice.
// A system can have a usable GPU even if the first cold request yields null.
import assert from "node:assert/strict";
import {openGpu} from "../../runtime/web/gpu.mjs";

const startDevice=new Error("device request reached");
const adapter={info:{isFallbackAdapter:false},requestDevice:async()=>{throw startDevice}};
async function attempt(replies,expected,requests){
  let count=0;
  const requestAdapter=async (...args)=>{
    assert.deepEqual(args,[]);
    const value=replies[count++];
    if(value instanceof Error)throw value;
    return value;
  };
  Object.defineProperty(globalThis,"navigator",{value:{gpu:{requestAdapter}},configurable:true});
  await assert.rejects(openGpu("",{}),e=>e===expected||e.code===expected);
  assert.equal(count,requests);
}
await attempt([adapter],startDevice,1);
await attempt([null,adapter],startDevice,2);
await attempt([null,null,adapter],"NO_GPU",2);
await attempt([{info:{isFallbackAdapter:true}},adapter],"NO_GPU",1);
const denied=new Error("denied");
await attempt([denied,adapter],denied,1);
console.log("Adapter acquisition: immediate, transient null, unavailable, software, rejected request passed");
