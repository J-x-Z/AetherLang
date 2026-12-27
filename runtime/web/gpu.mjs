// Persistent WebGPU statevector executor. Kernels and CPU share AWP1.
// Every submit is followed by validation before the owner may publish it.
import {clock, ensure, failure} from "./core.mjs";

function identical(a,b) {
  return !!a && a.length===b.length && b.every((v,i)=>v===a[i]);
}
export async function openGpu(shader, {inject, allowSoftware=false}={}) {
  const init=clock();
  ensure(globalThis.navigator?.gpu && inject!=="adapter","NO_GPU","WebGPU is unavailable");
  // Cold Linux GPU processes can return null once before exposing a
  // physical adapter. Retry only that pre-device result, with identical
  // options. Never replay a rejected request or any submitted work.
  let adapter=await navigator.gpu.requestAdapter();
  const adapterRequests=adapter===null?2:1;
  if(adapter===null)adapter=await navigator.gpu.requestAdapter();
  ensure(adapter,"NO_GPU","no WebGPU adapter");
  const {vendor,architecture,description,isFallbackAdapter}=adapter.info||{};
  ensure(allowSoftware || !isFallbackAdapter,"NO_GPU","software adapter declined");
  const device=await adapter.requestDevice();
  const limits=device.limits;
  let problem=null, current=null, closed=false, previousPlan=null, previousDigest=null;
  let submitted=0, allocations=0;
  device.lost.then(info=>{if(!closed)problem=failure("DEVICE_LOST",info.message||"WebGPU device lost");});
  device.addEventListener("uncapturederror",e=>{
    if(problem?.code!=="DEVICE_LOST")problem=failure("DEVICE",e.error.message);
  });
  const check=()=>{if(closed)throw failure("CLOSED","device closed"); if(problem)throw problem;};
  function release(){
    if (current) for(const buffer of current.buffers)buffer.destroy();
    current=null;previousPlan=null;previousDigest=null;
  }
  function close(){if(!closed){closed=true;release();device.destroy();}}
  const stride=Math.max(256,limits.minUniformBufferOffsetAlignment);
  let bgl, pipelines;
  try {
    ensure(limits.maxComputeInvocationsPerWorkgroup>=64 && limits.maxComputeWorkgroupSizeX>=64 &&
      limits.maxComputeWorkgroupStorageSize>=512 && limits.maxStorageBuffersPerShaderStage>=3 &&
      limits.maxDynamicUniformBuffersPerPipelineLayout>=1,"GPU_LIMIT","insufficient WebGPU workgroup or binding limits");
    const module=device.createShaderModule({code:inject==="shader"?"invalid wgsl":shader,label:"Aether AWP1"});
    if (module.getCompilationInfo) {
      const info=await module.getCompilationInfo();
      const errors=info.messages.filter(m=>m.type==="error");
      ensure(!errors.length,"SHADER",errors.map(m=>m.lineNum+":"+m.linePos+" "+m.message).join("\n"));
    }
    bgl=device.createBindGroupLayout({entries:["read-only-storage","storage","storage","uniform"].map((type,i)=>({
      binding:i,visibility:GPUShaderStage.COMPUTE,buffer:{type,hasDynamicOffset:i===3}
    }))});
    const layout=device.createPipelineLayout({bindGroupLayouts:[bgl]});
    pipelines=await Promise.all(["initialize","gate","probability"].map(entryPoint=>
        device.createComputePipelineAsync({layout,compute:{module,entryPoint}})));
    check();
  } catch(e) {close();throw failure(e?.code||"SHADER","WebGPU initialization: "+(e?.message??e));}
  const setupMs=clock()-init;
  const cache=(param,states,part,read,gates,budget)=>{
    const table=stride*Math.max(1,gates);
    const total=table+states+part+param+read;
    ensure(total+2*MBGPU<=budget && [param,states,part].every(x=>x>0 &&
      x<=limits.maxStorageBufferBindingSize && x<=limits.maxBufferSize) && read<=limits.maxBufferSize &&
      table<=limits.maxBufferSize,"GPU_LIMIT","WebGPU binding or memory budget exceeded");
    if (current && current.sizes.every((v,i)=>v===[param,states,part,read,table][i]))return 0;
    release();
    const B=GPUBufferUsage;
    const buffers=[];
    function make(size,usage) {
      const b=device.createBuffer({size,usage});buffers.push(b);allocations++;return b;
    }
    try {
      const plan=make(param,B.STORAGE|B.COPY_DST);
      const state=make(states,B.STORAGE|B.COPY_SRC|B.COPY_DST);
      const sums=make(part,B.STORAGE|B.COPY_SRC);
      const staging=make(read,B.MAP_READ|B.COPY_DST);
      const offsets=make(table,B.UNIFORM|B.COPY_DST);
      const indices=new Uint32Array(table/4);
      for(let i=0;i<gates;i++)indices[i*stride/4]=i;
      device.queue.writeBuffer(offsets,0,indices);
      const group=device.createBindGroup({layout:bgl,entries:[plan,state,sums,offsets].map((buffer,i)=>({
        binding:i,resource:i===3?{buffer,size:16}:{buffer}
      }))});
      current={buffers,plan,state,sums,staging,group,sizes:[param,states,part,read,table],total};
      return table;
    } catch(e) {for(const b of buffers)b.destroy();throw e;}
  };
  const holds=previous=>previous.length>=64 && identical(previousDigest,previous.subarray(-32));
  async function run(packed,{budget,previous,fault,split=false}={}) {
    check();
    const t0=clock();
    ensure(packed.length>=64 && packed.byteOffset%4===0,"CORRUPT","short AWP1 plan");
    const p=new Uint32Array(packed.buffer,packed.byteOffset,16);
    const n=p[1],batch=p[2],gates=p[3],groups=p[4]*batch;
    const param=64+48*gates, states=p[13], part=8*groups, read=part+(p[9]===0?0:states);
    ensure(p[0]===0x31505741 && n>=1 && n<=22 && gates<=254 && batch>=1 && batch<=1024 &&
      2**n*batch*8===states && groups>=1 && groups<=limits.maxComputeWorkgroupsPerDimension &&
      p[11]<=budget && packed.length===param &&
      (p[10]?p[10]===states && previous.length===states+64:previous.length===0),"GPU_LIMIT","invalid WebGPU plan extent");
    if(fault==="oom")throw failure("GPU_MEMORY","injected device allocation failure");
    let mapped=false, validation=true;
    device.pushErrorScope("out-of-memory");device.pushErrorScope("validation");
    try {
      let upload=cache(param,states,part,read,gates,budget);
      const {plan,state,sums,staging,group,total}=current;
      const data=packed.subarray(0,param);
      const planHit=identical(previousPlan,data);
      if(!planHit) {
        device.queue.writeBuffer(plan,0,data);
        previousPlan=data.slice();upload+=data.byteLength;
      }
      const resident=!!p[10] && holds(previous);
      previousDigest=null;
      if(p[10] && !resident) {device.queue.writeBuffer(state,0,previous.subarray(32,32+states));upload+=states;}
      const t1=clock();
      let encoder=device.createCommandEncoder(), pass, submits=0, dispatches=0, submitMs=0;
      function submit() {
        if(pass){pass.end();pass=null;}
        const command=encoder.finish();
        const started=clock();
        device.queue.submit([command]);submits++;submitted++;
        submitMs+=clock()-started;
      }
      function dispatch(kind,i=0){
        if(!pass)pass=encoder.beginComputePass();
        pass.setPipeline(pipelines[kind]);pass.setBindGroup(0,group,[stride*i]);
        pass.dispatchWorkgroups(groups);dispatches++;
        if(split || fault==="partial"){
          submit();
          if(fault==="partial")throw failure("SUBMIT","injected failure after first dispatch");
          encoder=device.createCommandEncoder();
        }
      }
      if(!p[10])dispatch(0);
      for(let i=0;i<gates;i++)dispatch(1,i);
      dispatch(2);
      if(pass){pass.end();pass=null;}
      encoder.copyBufferToBuffer(sums,0,staging,0,part);
      if(read>part)encoder.copyBufferToBuffer(state,0,staging,part,states);
      submit();
      const t2=clock();
      if(fault==="loss"){
        device.destroy();await device.lost;throw failure("DEVICE_LOST","device lost after submit");
      }
      await device.queue.onSubmittedWorkDone();
      const t3=clock();
      const [invalid,oom]=await Promise.all([device.popErrorScope(),device.popErrorScope()]);
      validation=false;
      if(invalid||oom)throw failure(oom?"GPU_MEMORY":"SUBMIT",(invalid||oom).message);
      check();
      await staging.mapAsync(GPUMapMode.READ);
      mapped=true;
      check(); // Loss can be reported while the readback is being mapped.
      const t4=clock();
      const dataOut=new Uint8Array(staging.getMappedRange()).slice();
      staging.unmap();mapped=false;
      if(fault==="numeric")new Float32Array(dataOut.buffer)[0]=NaN;
      const t5=clock();
      return {data:dataOut,metrics:{dispatches,submits,uploadBytes:upload,readbackBytes:read,
        deviceBytes:total,planHit,resident,allocations,setupMs,encodeMs:t2-t1-submitMs,
        submitMs,queueWaitMs:t3-t2,mapMs:t4-t3,copyMs:t5-t4,deviceRoundtripMs:t5-t0}};
    } catch(e) {
      if(mapped)current?.staging.unmap();
      if(validation)await Promise.allSettled([device.popErrorScope(),device.popErrorScope()]);
      release();
      // A rejected queue or map promise may carry only a DOMException.
      // Classify loss only when device.lost actually notified this owner.
      if(closed || (problem?.code==="DEVICE_LOST" && typeof e?.code!=="string"))check();
      throw e??failure("EXECUTION","WebGPU operation failed");
    }
  }
  return {run,close,holds,accept(checkpoint){previousDigest=checkpoint.length?checkpoint.slice(-32):null;},
    diagnostics:()=>({vendor,architecture,description,isFallbackAdapter,adapterRequests,setupMs,submitted,
      allocations,liveBuffers:current?.buffers.length||0,closed,loss:!!problem,
      maxBuffer:limits.maxBufferSize,maxBinding:limits.maxStorageBufferBindingSize})};
}
const MBGPU=1048576;
