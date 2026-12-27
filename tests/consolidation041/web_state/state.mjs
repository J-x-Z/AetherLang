// Lifecycle and deterministic completion ordering, no browser or accelerator.
// node state.mjs public/lab out.json
import {host,bell,flip,sha} from "./host.mjs";
import assert from "node:assert/strict";
import fs from "node:fs";
import {createHash} from "node:crypto";
const [dir,out]=process.argv.slice(2);
const {pkg,createAether,threads,done}=await host(dir);
const {openModule,decode}=await import(pkg.url("core.mjs"));
const oracle=await openModule(pkg.read("scalar.wasm"));
const report={package:pkg.id,node:process.version,
  scope:"Actual AW1 Wasm and SDK/worker.mjs via Node Worker threads, local files, fixed clock, WebGPU disabled",cases:[]};
function snapshot(previous,change){
  const copy=previous.slice();
  change(new DataView(copy.buffer),copy);
  copy.set(createHash("sha256").update(copy.subarray(0,-32)).digest(),copy.length-32);
  return copy;
}
async function run(backend,precision){
  const a=await createAether({backend,webgpu:false});
  const actor=threads.at(-1);
  const b=await createAether({backend:backend==="scalar"?"simd":"scalar",webgpu:false});
  const base={...bell,precision,batch:2};
  const other={...base,seed:base.seed+1};
  const next={...base,program:flip.program};
  const row={backend,precision,errors:{},late:0};
  // Bind identical per-instance ticket numbers to independent state and streams.
  try{
    const aa=a.step(base),bb=b.step(other);
    assert.equal(aa.id,bb.id);
    await Promise.all([aa,bb]);
    const first=a.snapshot(),peer=b.snapshot();
    const fromCPU=oracle.invoke(base),peerCPU=oracle.invoke(other);
    assert.deepEqual(first,fromCPU.checkpoint);
    assert.deepEqual(peer,peerCPU.checkpoint);
    assert.notDeepEqual(first,peer);
    const extent=2*4*(precision/4);
    assert.deepEqual([...new Uint32Array(first.buffer,0,8)],[0x31535641,1,2,2,precision,base.seed,1,extent]);
    assert.equal(sha(first.subarray(0,-32)),Buffer.from(first.subarray(-32)).toString("hex"));
    function stable(){
      assert.deepEqual(a.snapshot(),first);assert.equal(a.diagnostics().tick,1);
      assert.deepEqual(b.snapshot(),peer);assert.equal(b.diagnostics().tick,1);
    }
    const copy=a.snapshot();copy.fill(0);stable();
    const cases={
      family:[snapshot(first,v=>v.setUint32(0,0x31535141,true))],
      zeroVersion:[snapshot(first,v=>v.setUint32(4,0,true))],
      futureVersion:[snapshot(first,v=>v.setUint32(4,2,true))],
      rowCount:[snapshot(first,v=>v.setUint32(12,1,true))],
      width:[snapshot(first,v=>v.setUint32(8,3,true))],
      precision:[snapshot(first,v=>v.setUint32(16,precision===32?64:32,true))],
      bytes:[snapshot(first,v=>v.setUint32(28,extent+8,true))],
      peerSeed:[peer],
      sameSizeOtherShape:[first,"CORRUPT",{...base,batch:1,program:{...base.program,qubits:3}}],
      emptySecondRow:[snapshot(first,(_,b)=>b.fill(0,32+extent/2,b.length-32)),"NUMERIC"],
      nanSecondRow:[snapshot(first,v=>v["setFloat"+precision](32+extent/2,NaN,true)),"NUMERIC"],
      digest:[first.map((x,i)=>i===32?x^1:x)],short:[first.slice(0,-1)]
    };
    for(const [name,[bad,code="CORRUPT",task=base]] of Object.entries(cases)){
      for(const method of ["restore","observe"]){
        await assert.rejects(async()=>a[method](bad,task),{code});
        stable();
      }
      row.errors[name]=code;
    }
    await assert.rejects(a.step({...base,version:2}),{code:"VERSION"});stable();
    await assert.rejects(a.simulate(next,{previous:first,tick:2}),{code:"CORRUPT"});stable();
    assert.equal((await a.observe(first,next)).rows.length,2);stable();
    // A signed-off final clock value may be observed/restored. Never wrap.
    const max=snapshot(first,v=>v.setUint32(24,0xffffffff,true));
    assert.equal(await a.restore(max,base),0xffffffff);
    await assert.rejects(a.step(next),{code:"BUDGET"});
    assert.deepEqual(a.snapshot(),max);assert.equal(a.diagnostics().tick,0xffffffff);
    assert.equal(await a.restore(first,base),1);stable();
    // Hold a *real completed* reply in the transport. Cancel a queued restore,
    // then cancel in-flight and let an already queued successor run on a
    // new Worker. Deliver the old reply while the successor is still pending.
    const held=actor.hold(),old=a.step(base);
    const queued=a.restore(first,base);
    const restored=assert.rejects(queued,{code:"CANCELLED"});
    const fresh=a.step(next);
    assert(a.cancel(queued.id));assert(!a.cancel(queued.id));
    await restored;
    const retired=await held;
    assert.equal(retired.data.id,old.id);assert(retired.data.value.checkpoint.length>0);
    assert.throws(()=>a.reset(),{code:"BUSY"});
    const cancelled=assert.rejects(old,{code:"CANCELLED"});
    assert(a.cancel(old.id));assert(!a.cancel(old.id));
    const replacement=threads.at(-1);
    assert.notEqual(replacement,actor);
    const held2=replacement.hold();
    await cancelled;stable();
    const accepted=await held2;
    assert.equal(accepted.data.id,fresh.id);
    assert.notDeepEqual(retired.data.value.checkpoint,accepted.data.value.checkpoint);
    const prior=a.diagnostics();
    retired.deliver();stable();
    assert.equal(a.diagnostics().running,fresh.id);
    assert.equal(a.diagnostics().completed,prior.completed);
    assert.equal(a.diagnostics().discarded,prior.discarded+1);
    accepted.deliver();
    const reply=await fresh;
    const expected=oracle.invoke(next,{tick:1,previous:first});
    assert.deepEqual(reply.rows,decode(expected.output).rows);
    assert.deepEqual(a.snapshot(),expected.checkpoint);
    assert.equal(a.diagnostics().tick,2);
    assert(!a.cancel(fresh.id));
    assert.deepEqual(b.snapshot(),peer);
    row.late=a.diagnostics().discarded;
    // Observe and then explicitly transfer a copy to a peer running the
    // other engine. The queued restore must own the bytes before resolve.
    const detached=a.snapshot();
    const transaction=b.restore(detached,next);
    detached.fill(0);
    assert.equal(await transaction,2);
    assert.deepEqual(b.snapshot(),a.snapshot());
    const stop=replacement.hold(),controller=new AbortController();
    const item=a.step(base,{signal:controller.signal}),result=assert.rejects(item,{code:"CANCELLED"});
    const late=await stop;
    controller.abort();await result;late.deliver();
    assert.equal(a.diagnostics().discarded,row.late+1);
    assert.deepEqual(a.snapshot(),expected.checkpoint);
    const after=await Promise.all([a.step(base),b.step(base)]);
    assert.deepEqual(after[0].rows,after[1].rows);assert.deepEqual(a.snapshot(),b.snapshot());
    assert.deepEqual(a.snapshot(),oracle.invoke(base,{tick:2,previous:expected.checkpoint}).checkpoint);
    const final=a.snapshot();
    const waiting=threads.at(-1).hold();
    const paused=a.step(next),waiting2=a.step(base);
    const rejected=Promise.all([paused,waiting2].map(p=>assert.rejects(p,{code:"CANCELLED"})));
    const deferred=await waiting;
    a.pause();await rejected;deferred.deliver();
    await assert.rejects(a.step(base),{code:"PAUSED"});
    assert.deepEqual(a.snapshot(),final);
    a.resume();
    const recovered=await a.step(next);
    const ref=oracle.invoke(next,{tick:3,previous:final});
    assert.deepEqual(recovered.rows,decode(ref.output).rows);
    assert.deepEqual(a.snapshot(),ref.checkpoint);
    assert.deepEqual(b.snapshot(),final);
    row.late=a.diagnostics().discarded;
    row.ticks=[a.diagnostics().tick,b.diagnostics().tick];
    row.end=sha(a.snapshot());row.peer=sha(b.snapshot());
    assert.deepEqual(row.ticks,[4,3]);
    assert.equal(row.late,3);
    assert([a,b].every(x=>x.diagnostics().wasm.every(m=>!m.live)));
    row.gpuAccess=false;
    report.cases.push(row);
  }finally{
    await Promise.all([a.dispose(),b.dispose()]);
    for(const app of [a,b]){
      const d=app.diagnostics();assert(d.closed&&!d.queued&&!d.wasm.length&&!d.stateBytes);
    }
  }
}
for(const bits of [32,64])for(const role of ["scalar","simd"])await run(role,bits);
await done();
assert(threads.every(t=>t.stats.devices===0));
assert.equal(oracle.memory().live,0);oracle.close();
report.threads=threads.length;
report.staleRejected=report.cases.reduce((n,r)=>n+r.late,0);
report.badCheckpointCalls=report.cases.reduce((n,r)=>n+2*Object.keys(r.errors).length,0);
fs.writeFileSync(out,JSON.stringify(report,null,2)+"\n");
console.log(report.cases.length,"pairs,",report.staleRejected,"late replies,",report.badCheckpointCalls,"invalid checkpoint calls");
