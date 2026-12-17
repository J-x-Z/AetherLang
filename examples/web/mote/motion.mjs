// One committed observation per fixed step. Time never comes from requestAnimationFrame.
// Only circuit parameters enter the input log. Camera and presentation are local.
export const MOTION_VERSION=1;
export const MOTION_HZ=12;
export function createMotion(app,decodeKernel,{seed=731,precision=64,backend="auto"}={}) {
  let drive,task,steps=0,busy=false;
  const events=[];
  async function select(value) {
    if(drive===value && task)return;
    const response=await app.call(Float64Array.of(value),{op:10,capacity:256,backend:backend==="webgpu"?"scalar":backend});
    const {program}=decodeKernel(response.output);
    drive=value;
    task={version:1,requires:"state",precision,batch:1,axis:0,seed,shots:128,output:"checkpoint",
      budget:32*1048576,work:100000,program};
  }
  return {
    async advance(value){
      if(busy)throw Error("a step is pending");
      busy=true;
      try{
        await select(value);
        const r=await app.step(task,{backend});
        if(!events.length || events.at(-1).drive!==value)events.push({at:steps,drive:value});
        steps++;
        const pose=await app.call(Float64Array.of(r.z),{op:11,capacity:48,backend:backend==="webgpu"?"scalar":backend});
        const [width,radius,tint,spread,lift,light]=new Float64Array(pose.output.buffer);
        return {step:steps,width,radius,tint,spread,lift,light,theta:task.program.gates[0].angle,
          z:r.z,p1:r.p1,counts:r.counts,norm:r.norm,backend:r.metrics.selected,
          elapsedMs:r.metrics.totalMs+pose.metrics.totalMs};
      } finally {busy=false;}
    },
    log(){return {version:MOTION_VERSION,seed,precision,hz:MOTION_HZ,steps,events:structuredClone(events)};},
    checkpoint(){return {history:this.log(),state:app.snapshot()};},
    async synchronize({history,state}) {
      if(busy)throw Error("a step is pending");
      if(history.version!==MOTION_VERSION || history.seed!==seed || history.hz!==MOTION_HZ ||
         history.precision!==precision || history.steps<1 || !history.events.length ||
         history.events[0].at!==0 || history.events.some((ev,i)=>!Number.isInteger(ev.at) ||
           ev.at<0 || ev.at>=history.steps || (i && ev.at<=history.events[i-1].at) ||
           !Number.isFinite(ev.drive) || ev.drive<0 || ev.drive>1) ||
         state.byteLength<64 || new DataView(state.buffer,state.byteOffset).getUint32(24,true)!==history.steps)
        throw Error("incompatible Mote history or state");
      busy=true;
      try {
        await select(history.events.at(-1).drive);
        steps=await app.restore(state,task);
        events.length=0;for(const e of history.events)events.push({...e});
        return steps;
      }finally{busy=false;}
    },
    reset(){if(busy)throw Error("a step is pending");app.reset();steps=0;events.length=0;},
    get steps(){return steps;},
    get busy(){return busy;},
  };
}
