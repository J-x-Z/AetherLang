// A fixed CPU-side lifecycle fixture. No adapter is queried, no WGSL executes.
import assert from "node:assert/strict";
export const setFault=value=>{fault=value;};
export const startMap=Promise.withResolvers(),finishMap=Promise.withResolvers();
export const stats={devices:0,closed:0,live:0,maps:0,scopes:0,submits:0,readbacks:0};
let fault;
function device(){
  stats.devices++;
  let lose,uncaptured,closed=false;
  const lost=new Promise(resolve=>{lose=()=>resolve({message:"mock device lost"});});
  const noop=()=>{};
  function buffer({size}){
    let live=true,mapped=false;
    stats.live++;
    return {
      destroy(){assert(live&&!mapped);live=false;stats.live--;},
      async mapAsync(){
        assert(live&&!mapped);
        // Queue the device.lost handler before the map continuation.
        if(fault==="map-loss"||fault==="map-reject"){
          lose();
          if(fault==="map-reject")throw new DOMException("mapping aborted","OperationError");
        }
        if(fault==="close" || fault==="close-reject"){
          startMap.resolve();
          await finishMap.promise;
          if(fault==="close-reject")throw new DOMException("closed","OperationError");
          if(!live)return;
        }
        if(fault==="map-null"){lose();throw null;}
        if(fault==="map-undefined")throw undefined;
        if(fault==="map-noise"){
          lose();await Promise.resolve();
          uncaptured({error:{message:"secondary allocation error"}});
          throw new DOMException("map aborted","OperationError");
        }
        if(fault==="map-only")throw new DOMException("mapping error","OperationError");
        mapped=true;stats.maps++;
      },
      unmap(){assert(live&&mapped);mapped=false;stats.maps--;},
      getMappedRange(){
        assert(live&&mapped);
        stats.readbacks++;
        // The probe uses a balanced summary. Test requests continue Bell
        // with a single X on wire 0, giving support on indices 1 and 2.
        assert([8,40].includes(size));
        const view=new Float32Array(size/4);
        view[0]=view[1]=.5;
        if(size===40)view[4]=view[6]=Math.SQRT1_2;
        return view.buffer;
      }
    };
  }
  return {lost,addEventListener:(_,handler)=>uncaptured=handler,destroy(){if(!closed){closed=true;stats.closed++;lose();}},
    limits:{maxComputeInvocationsPerWorkgroup:256,maxComputeWorkgroupSizeX:256,
      maxComputeWorkgroupStorageSize:16384,maxStorageBuffersPerShaderStage:8,
      maxDynamicUniformBuffersPerPipelineLayout:8,minUniformBufferOffsetAlignment:256,
      maxStorageBufferBindingSize:1<<26,maxBufferSize:1<<27,maxComputeWorkgroupsPerDimension:65535},
    createShaderModule:()=>({}),createBindGroupLayout:noop,createPipelineLayout:noop,
    createComputePipelineAsync:async()=>{if(fault==="init-null")throw null;return {};},createBindGroup:noop,createBuffer:buffer,
    pushErrorScope(){stats.scopes++;},async popErrorScope(){stats.scopes--;return null;},
    createCommandEncoder:()=>({finish:noop,copyBufferToBuffer:noop,
      beginComputePass:()=>({setPipeline:noop,setBindGroup:noop,dispatchWorkgroups:noop,end:noop})}),
    queue:{writeBuffer:noop,submit(){stats.submits++;},async onSubmittedWorkDone(){
      if(fault==="queue-reject"){lose();throw new DOMException("device lost","OperationError");}
    }}};
}
globalThis.GPUShaderStage={COMPUTE:4};
globalThis.GPUBufferUsage={STORAGE:128,COPY_DST:8,COPY_SRC:4,MAP_READ:1,UNIFORM:64};
globalThis.GPUMapMode={READ:1};
Object.defineProperty(globalThis,"navigator",{value:{gpu:{requestAdapter:async()=>({
  info:{description:"JS lifecycle mock"},requestDevice:async()=>device()
})}}});
