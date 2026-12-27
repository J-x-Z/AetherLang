// Same task as drift.cjs. Run with explicit CPU precision from the start.
// Do not convert a partial FP32 trajectory to FP64 or replay a failed step.
import {host,sha} from "./host.mjs";
import workloads from "../../web/workloads.cjs";
import fs from "node:fs";
import assert from "node:assert/strict";
const [out,...dirs]=process.argv.slice(2);
assert(out && dirs.length && dirs.length<=2);
const task={...workloads.build(16),output:"checkpoint",shots:128};
const report={task,versions:[]};

async function replay(api,backend,precision) {
  const engine=await api.createAether({backend,webgpu:false,allowFallback:false});
  const history=[],spec={...task,precision};
  const bytes=precision/8*(2**task.program.qubits)*2;
  const result={backend,precision,history};
  try {
    for(let tick=1;tick<=200;tick++) {
      let response;
      try {
        response=await engine.step(spec);
      } catch(e) {
        if(precision!==32||e.code!=="NUMERIC"||!history.length)throw e;
        assert.equal(engine.diagnostics().tick,tick-1);
        assert.equal(sha(engine.snapshot()),history.at(-1).sha256);
        result.rejected={attempt:tick,code:e.code,rollback:true};
        engine.reset();
        const first=await engine.step(spec);
        assert.equal(first.metrics.selected,backend);
        assert(!first.metrics.fallback);
        assert.equal(sha(engine.snapshot()),history[0].sha256);
        result.rejected.reopen=true;
        break;
      }
      assert.equal(response.metrics.selected,backend);
      assert(!response.metrics.fallback);
      assert.equal(engine.diagnostics().tick,tick);
      const b=engine.snapshot();
      assert.equal(b.byteLength,32+bytes+32);
      assert.equal(sha(b.subarray(0,-32)),Buffer.from(b.subarray(-32)).toString("hex"));
      const T=precision===32?Float32Array:Float64Array;
      const a=new T(b.buffer,b.byteOffset+32,bytes/T.BYTES_PER_ELEMENT);
      let norm=0;
      for(const x of a)norm+=x*x;
      assert(Math.abs(norm-1) <= (precision===32?1e-5:1e-12));
      assert(Number.isFinite(response.norm));
      history.push({tick,norm,reported:response.norm,sha256:sha(b)});
    }
    result.maxNormError=Math.max(...history.map(v=>Math.abs(v.norm-1)));
    if(precision===64)assert.equal(history.length,200);
    return result;
  } finally {
    await engine.dispose();
    const d=engine.diagnostics();
    assert(d.closed&&!d.queued&&!d.stateBytes);
  }
}

for(const dir of dirs){
  const api=await host(dir);
  const results=[];
  try{
    for(const p of [32,64]){
      for(const b of ["scalar","simd"]){
        const r=await replay(api,b,p);
        results.push(r);
        console.log(p,b,r.history.length,r.maxNormError,r.rejected?.code??"ok");
      }
      assert.deepEqual(results.at(-2).history,results.at(-1).history);
    }
  } finally {await api.done();}
  report.versions.push({identity:api.pkg.id,results});
}
fs.writeFileSync(out,JSON.stringify(report,null,2)+"\n",{flag:"wx"});
if(dirs.length===2)assert.deepEqual(report.versions[0].results,report.versions[1].results);
