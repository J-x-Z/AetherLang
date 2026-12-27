// No GPU is accessed. Test the shipped JS scheduler, Worker and GPU lifecycle
// with a device-shaped stub, real scalar Wasm and a fixed map payload.
import assert from "node:assert/strict";
import fs from "node:fs";
import {host,bell,flip,sha} from "./host.mjs";
const [folder,file]=process.argv.slice(2);
const {pkg,threads,done,createAether}=await host(folder);
const report={package:pkg.id,node:process.version,
  scope:"Node Workers and real AW1 scalar Wasm, mock GPU object and fixed valid readbacks. No hardware or shader execution.",cases:[]};
const forced={backend:"webgpu"};
const {openModule,decode}=await import(pkg.url("core.mjs"));
const cpu=await openModule(pkg.read("scalar.wasm"));
const first=cpu.invoke(bell).checkpoint;
const expected=cpu.invoke(flip,{previous:first,tick:1});
cpu.close();
async function trial(fault,allowFallback,granted=false){
  const app=await createAether({test:true,backend:"scalar",host:granted?{log:()=>{}}:{}});
  const row={fault,allowFallback,granted};
  try{
    await app.step(bell);
    assert.deepEqual(app.snapshot(),first);
    const ready=await app.probe();
    assert.equal(ready.gpu.description,"JS lifecycle mock");
    const actor=threads.at(-1);
    const before=actor.stats.readbacks;
    const result=await app.step(flip,{...forced,allowFallback,fault}).then(r=>r,e=>({error:e.code}));
    const diag=app.diagnostics();
    const snapshot=app.snapshot();
    const fallback=allowFallback&&!granted&&!["numeric","map-only","map-undefined"].includes(fault);
    row.actual=result.error||result.metrics.selected;
    row.expected=fallback?"scalar":({partial:"SUBMIT",oom:"GPU_MEMORY",numeric:"NUMERIC","map-only":"EXECUTION","map-undefined":"EXECUTION"}[fault]||"DEVICE_LOST");
    row.tick=diag.tick;row.completed=diag.completed;
    row.readbacks=actor.stats.readbacks-before;
    row.mockStats=actor.stats;
    row.checkpoint=sha(snapshot);
    row.fallback=result.metrics?.fallback??false;
    row.reason=result.metrics?.reason;
    const want=fallback?expected.checkpoint:first;
    row.pass=row.actual===row.expected && row.tick===(fallback?2:1) && row.completed===row.tick &&
      row.fallback===fallback && sha(want)===sha(snapshot) && !diag.gpu &&
      actor.stats.live===0 && actor.stats.maps===0 && actor.stats.scopes===0 && actor.stats.closed===1;
    if(row.pass && fallback){
      assert.deepEqual(result.counts,decode(expected.output).counts);
      assert.match(row.reason,/^DEVICE_LOST:/);
    }
    if(row.pass){
      // Rebind a prior checkpoint after a clean reopen. Use fresh real
      // Wasm post-processing while testing lifecycle only, not WGSL.
      const reply=await app.simulate(flip,{...forced,tick:1,previous:first});
      assert.equal(reply.metrics.selected,"webgpu");
      assert.equal(reply.metrics.resident,false);
      assert(reply.metrics.uploadBytes>=first.length-64);
      assert.deepEqual(reply.checkpoint,expected.checkpoint);
      assert.deepEqual(app.snapshot(),snapshot);
      row.reopened=true;
    }
    report.cases.push(row);
  }finally{
    await app.dispose();
    const s=threads.at(-1).stats;
    assert.equal(s.devices,s.closed);
    assert.equal(s.live+s.maps+s.scopes,0);
  }
}
for(const fault of ["partial","oom","numeric","loss","map-loss","map-reject","queue-reject","map-only"]){
  await trial(fault,fault==="numeric");
  if(["loss","map-loss","map-reject","queue-reject"].includes(fault))await trial(fault,true);
}
await trial("loss",true,true);
await trial("map-loss",true,true);
await trial("map-only",true);
await trial("map-null",true);
await trial("map-undefined",true);
await trial("map-noise",true);
await done();
report.passed=report.cases.filter(r=>r.pass).length;
report.failed=report.cases.length-report.passed;
fs.writeFileSync(file,JSON.stringify(report,null,2)+"\n");
for(const c of report.cases) console.log(c.fault,c.allowFallback,c.granted,c.expected,c.actual,c.tick,c.pass);
assert.equal(report.failed,0,"WebGPU lifecycle contract mismatch");
