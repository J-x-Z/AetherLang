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

// Script the two promises independently. The device reports loss before
// the completion callback. No hardware, actual map or shader is involved.
globalThis.GPUShaderStage={COMPUTE:4};
globalThis.GPUMapMode={READ:1};
globalThis.GPUBufferUsage={STORAGE:128,COPY_DST:8,COPY_SRC:4,UNIFORM:64,MAP_READ:1};
const packed=new Uint8Array(64);
new Uint32Array(packed.buffer).set([0x31505741,1,1,0,1,1,1,42,0,0,0,0,0,16]);
async function lifecycle(kind,code){
  let gpu,lose,notify,live=0,mapped=0,scopes=0;
  const failed=new DOMException("map failed","OperationError");
  const noop=()=>{};
  const device={
    lost:new Promise(resolve=>lose=()=>resolve({message:"test loss"})),
    addEventListener:(_,fn)=>notify=fn,destroy:lose,
    limits:{maxComputeInvocationsPerWorkgroup:64,maxComputeWorkgroupSizeX:64,
      maxComputeWorkgroupStorageSize:512,maxStorageBuffersPerShaderStage:3,
      maxDynamicUniformBuffersPerPipelineLayout:1,minUniformBufferOffsetAlignment:256,
      maxBufferSize:4096,maxStorageBufferBindingSize:4096,maxComputeWorkgroupsPerDimension:1},
    createShaderModule:()=>({}),createPipelineLayout:noop,createBindGroupLayout:noop,
    createComputePipelineAsync:async()=>{if(kind==="init")throw null;},
    createBindGroup:noop,
    pushErrorScope(){scopes++;},async popErrorScope(){scopes--;return null;},
    createCommandEncoder:()=>({finish:noop,copyBufferToBuffer:noop,
      beginComputePass:()=>({setPipeline:noop,setBindGroup:noop,dispatchWorkgroups:noop,end:noop})}),
    queue:{writeBuffer:noop,submit:noop,async onSubmittedWorkDone(){
      if(kind==="queue"){lose();throw failed;}
    }},
    createBuffer(){
      live++;
      return {destroy(){live--;},unmap(){mapped--;},getMappedRange(){assert.fail("late readback");},
        async mapAsync(){
          if(kind==="close"||kind==="close-reject"){
            gpu.close();
            if(kind==="close-reject")throw failed;
            return;
          }
          if(kind==="other")throw failed;
          if(kind==="undefined")throw undefined;
          lose();
          if(kind==="noise"){await Promise.resolve();notify({error:{message:"secondary"}});}
          if(kind==="null")throw null;
          if(kind!=="mapped")throw failed;
          mapped++;
        }};
    }};
  navigator.gpu.requestAdapter=async()=>({requestDevice:async()=>device});
  await assert.rejects(async()=>{
    gpu=await openGpu("");
    await gpu.run(packed,{budget:16<<20,previous:new Uint8Array()});
  },e=>code?e?.code===code:e===failed,kind);
  if(gpu){
    assert.equal(gpu.diagnostics().liveBuffers,0);
    gpu.close();
  }
  assert.deepEqual([live,mapped,scopes],[0,0,0]);
}
for(const kind of ["queue","rejected","mapped","noise","null"])await lifecycle(kind,"DEVICE_LOST");
for(const kind of ["close","close-reject"])await lifecycle(kind,"CLOSED");
await lifecycle("other");
await lifecycle("undefined","EXECUTION");
await lifecycle("init","SHADER");
console.log("Mock queue/map loss, close, cleanup and unrelated rejection passed");
