// Measurement workloads. The simulator and operators live in Aether.
const fs=require("node:fs"),path=require("node:path");
const assert=require("node:assert/strict");
const {spawnSync}=require("node:child_process");
const sizes=[6,8,10,12,14,16,18,20,22];
const MB=2**20;
function build(n,batch=1,depth=0){
  // Every basis component is nonzero. Include high/low control in both
  // directions, a swap, phase and interference, outside Bell calibration.
  const gates=Array.from({length:n},(_,i)=>({op:i%2?"rx":"ry",q:[i],angle:1.18+(i*13%17)*.038}));
  gates.push({op:"rz",q:[n-1],angle:.412},{op:"cx",q:[n-1,0]},{op:"cz",q:[1,n-2]},
    {op:"swap",q:[n-1,2]},{op:"cx",q:[0,n-1]},{op:"h",q:[n-1]},
    {op:"ry",q:[n-1],angle:-.219});
  for(let j=0;gates.length<depth;j++){
    const i=(j*5+1)%n;
    gates.push(j%4===3?{op:j%8===3?"cx":"cz",q:[i,n-1-i]}:
      {op:["rx","rz","ry"][j%4],q:[i],angle:(j%19-9)*.237});
  }
  return {version:1,requires:"state",precision:32,axis:n-1,batch,shots:16384,seed:5131,output:"summary",
    budget:256*MB,work:536870912,program:{qubits:n,gates}};
}
function estimate(task){
  const {program:{qubits:n,gates},batch,precision,budget,output,shots}=task;
  const raw=2**n*batch*precision/4;
  const fixed=8*MB+64*Buffer.byteLength(JSON.stringify(task))+32768*batch;
  const work=2**n*batch*(gates.length+2)+shots*batch;
  const cpu=fixed+raw*({summary:1,amplitudes:3,checkpoint:6}[output]);
  const device=precision===32?fixed+raw*({summary:2,amplitudes:6,checkpoint:8}[output]):0;
  const twoWorkers=batch>1?cpu+8*MB:0;
  assert(work<=task.work && Math.max(cpu,twoWorkers,device)<=budget,"planned run exceeds task budget");
  return {raw,cpu,device,twoWorkers,work,budget};
}
function native(root,dir,task,repeats=1){
  const {raw}=estimate(task);
  const input=path.join(dir,"task.json"),dest=path.join(dir,"reference.bin");
  fs.writeFileSync(input,JSON.stringify(task));
  const cap=64+48*task.batch+(task.output==="summary"?0:raw);
  const proc=spawnSync(path.join(root,"native/lab"),[input,"-",dest,"-",0,42,0,0,0,cap,task.budget,repeats],{encoding:"utf8"});
  assert.equal(proc.status,0,"native "+task.program.qubits+"q: "+proc.stderr);
  const stats=JSON.parse(proc.stderr);
  assert.equal(stats.written,cap);
  const fd=fs.openSync(dest,"r"),head=Buffer.alloc(64+48*task.batch);
  assert.equal(fs.readSync(fd,head),head.length);fs.closeSync(fd);
  const rows=Array.from({length:task.batch},(_,i)=>{
    const [p0,p1,z,c0,c1,norm]=Array.from({length:6},(_,j)=>head.readDoubleLE(64+48*i+j*8));
    return {p0,p1,z,counts:[c0,c1],norm};
  });
  return {stats,rows};
}
function quantile(values){
  const s=values.slice().sort((a,b)=>a-b);
  const at=q=>s[Math.ceil(s.length*q)-1];
  return {n:s.length,p50:at(.5),p95:at(.95),max:s.at(-1),mean:s.reduce((a,b)=>a+b,0)/s.length};
}
module.exports={sizes,MB,build,estimate,native,quantile};
