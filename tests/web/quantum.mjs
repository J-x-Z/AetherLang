// Run with node tests/web/quantum.mjs <bundle> <native-reference> [results.json].
import assert from "node:assert/strict";
import fs from "node:fs";
import {createHash} from "node:crypto";
import path from "node:path";
import os from "node:os";
import {spawnSync} from "node:child_process";
import {pathToFileURL} from "node:url";
const [dir, native, report]=process.argv.slice(2);
const {openModule,bytes,inspect,decode}=await import(pathToFileURL(path.resolve(dir,"core.mjs")));
const scratch=fs.mkdtempSync(path.join(os.tmpdir(),"aw1-"));
const baseline=JSON.parse(fs.readFileSync("examples/web/bell.json"));
const nativeFeedback=JSON.parse(fs.readFileSync("examples/math/native.json"));
const file=name=>path.join(scratch,name);
const stats={native:0,web:0,negative:0,variants:[],mixed:[]};
const close=(x,y,tol=1e-12)=>assert.ok(Math.abs(x-y)<=tol,"expected "+y+" got "+x);
function ref(input,previous,tick=0,expect=true,op=0){
  fs.writeFileSync(file("in"),bytes(input));
  if(previous)fs.writeFileSync(file("prior"),previous);
  const p=spawnSync(native,[file("in"),previous?file("prior"):"-",file("out"),file("save"),op,42,tick,0,0,1<<20],{encoding:"utf8"});
  assert.equal(p.status,expect?0:1,p.stderr);
  stats.native++;
  if(!expect)return p.stderr;
  return {output:Uint8Array.from(fs.readFileSync(file("out"))),checkpoint:Uint8Array.from(fs.readFileSync(file("save")))};
}
function diff(a,b,tol){
  assert.equal(a.length,b.length);
  for(let k=0;k<a.length;k++)close(a[k],b[k],tol);
}
// Independent integer oracle for the counter contract. For exactly half
// probability the sign bit determines the outcome, without a simulator.
function word(seed,counter){
  let x=(seed+Math.imul(counter+1,0x9e3779b9))>>>0;
  x=Math.imul(x^(x>>>16),0x7feb352d);
  x=Math.imul(x^(x>>>15),0x846ca68b);
  return (x^(x>>>16))>>>0;
}
function half(seed,tick,shots){
  const key=seed^word(0,0)^word(0,tick);
  let one=0;
  for(let i=0;i<shots;i++)one+=word(key,i)>>>31;
  return [shots-one,one];
}
const flip=(q,op="x")=>({op,q:[q]});
const ctrl=(a,b,op="cx")=>({op,q:[a,b]});
const angle=(op,x,q=0)=>({op,q:[q],angle:x});
try {
for(const variant of ["scalar","simd"]){
  const core=await openModule(fs.readFileSync(path.join(dir,variant+".wasm")));
  const perform=(spec,opts={})=>{
    const raw=bytes(spec);
    const info=inspect(core,raw,opts);
    const result=core.invoke(raw,{capacity:info.reply+info.saved,...opts});
    assert.equal(core.memory().live,0);
    stats.web++;
    return result;
  };
  const test=(spec,opts={})=>{
    const {output}=perform(spec,opts),expected=ref(spec,opts.previous,opts.tick);
    const a=decode(output),b=decode(expected.output);
    if(a.mode) diff(a.counts||a.probabilities,b.counts||b.probabilities);
    else {
      assert.equal(a.rows.length,b.rows.length);
      a.rows.forEach((row,i)=>{
        close(row.z,b.rows[i].z,spec.precision===64?1e-12:1e-6);
        assert.deepEqual(row.counts,b.rows[i].counts);
      });
      if (a.amplitudes)diff(a.amplitudes,b.amplitudes,a.precision===64?1e-12:1e-6);
    }
    return a;
  };
  for(const precision of [32,64]){
    const s={...baseline,precision};
    const gates=ops=>({...s,program:{qubits:2,gates:ops}});
    const eps=precision===32?2e-7:1e-12;
    const b=test(s);
    diff(b.amplitudes,[Math.SQRT1_2,0,0,0,0,0,Math.SQRT1_2,0],eps);
    close(b.p0,.5,eps);
    // Hoeffding at alpha = 10^-6 against the independent Bell probability.
    close(b.counts[1]/s.shots,.5,Math.sqrt(Math.log(2e6)/(2*s.shots)));
    const ghz=test({...s,program:{qubits:6,gates:[flip(5,"h"),ctrl(5,0),ctrl(5,2),ctrl(0,1),ctrl(1,3),ctrl(2,4)]}});
    for(let i=0;i<128;i++)close(ghz.amplitudes[i],i===0||i===126?Math.SQRT1_2:0,eps);
    const interferometer=test(gates([flip(0,"h"),angle("rz",.632),flip(0,"h")]));
    close(interferometer.p1,Math.sin(.316)**2,eps);
    const inverse=test(gates([angle("rx",.4),angle("ry",.7),ctrl(0,1,"swap"),ctrl(0,1,"swap"),angle("ry",-.7),angle("rx",-.4)]));
    close(inverse.p0,1,eps);
    // CZ changes just one relative sign. Basis probabilities alone cannot
    // distinguish it from the identity or infer a global phase.
    const a=test(gates([flip(0,"h"),flip(1,"h"),ctrl(0,1,"cz")]));
    diff(a.amplitudes,[.5,0,.5,0,.5,0,-.5,0],eps);
    const y=test(gates([flip(0,"y"),flip(0,"z")]));
    diff(y.amplitudes,[0,0,0,-1,0,0,0,0],eps);
    const batch={...s,batch:5,output:"summary"};
    const all=test(batch);
    const split=[...decode(perform(batch,{items:2,first:0}).output).rows,
                 ...decode(perform(batch,{items:3,first:2}).output).rows];
    assert.deepEqual(split,all.rows);
    const cp={...s,output:"checkpoint"};
    const first=ref(cp);
    assert.deepEqual([...new Uint32Array(first.checkpoint.buffer,0,8)],
      [0x31535641,1,cp.program.qubits,cp.batch,precision,cp.seed,1,first.checkpoint.length-64]);
    // A valid transport digest alone cannot authorize an unknown AVS1
    // version, a foreign checkpoint family, or non-normalized amplitudes.
    for(const [offset,word] of [[0,0x31535141],[4,0],[4,2],[28,0],[32,null]]){
      const bad=first.checkpoint.slice();
      if(word===null)bad.fill(0,32,bad.length-32);
      else new DataView(bad.buffer).setUint32(offset,word,true);
      bad.set(createHash("sha256").update(bad.subarray(0,-32)).digest(),bad.length-32);
      const status=word===null?406:405;
      for(const op of offset===4?[0,4,5,...(precision===32?[1]:[])]:[4]){
        assert.throws(()=>perform(cp,{op,previous:bad,tick:1}),{code:status===405?"CORRUPT":"NUMERIC"});
        assert.deepEqual(JSON.parse(ref(cp,bad,1,false,op)),{code:status,written:0,saved:0});
        assert.equal(core.memory().live,0);
        stats.negative++;
      }
    }
    const phaseOnly={...cp,program:{qubits:2,gates:[flip(1,"z")]}};
    const next={previous:first.checkpoint,tick:1};
    const draw=perform(phaseOnly,next);
    assert.deepEqual(decode(first.output).counts,half(cp.seed,0,cp.shots));
    assert.deepEqual(decode(draw.output).counts,half(cp.seed,1,cp.shots));
    assert.notDeepEqual(decode(draw.output).counts,decode(first.output).counts);
    assert.deepEqual(draw.output,ref(phaseOnly,first.checkpoint,1).output);
    assert.deepEqual(draw.output,perform(phaseOnly,next).output);
    assert.deepEqual(draw.checkpoint,perform(phaseOnly,next).checkpoint);
    const observe=(task,checkpoint)=>{
      const web=perform(task,{previous:checkpoint,tick:1,op:5}).output;
      const native=ref(task,checkpoint,1,true,5).output;
      diff(new Float64Array(web.buffer),new Float64Array(native.buffer),eps);
      return new Float64Array(web.buffer);
    };
    diff(observe(cp,first.checkpoint),[0,0,0,.5,.5,0,0,.5],eps);
    for(const [ops,axis,expected] of [
      [[flip(0,"h")],0,[1,0,0,1,.5,0,.5,0]],
      [[angle("rx",-Math.PI/2,1)],1,[0,1,0,1,.5,0,.5,0]],
      [[flip(0)],1,[0,0,1,1,0,1,0,0]]
    ]){
      const task={...cp,axis,program:{qubits:2,gates:ops}};
      diff(observe(task,perform(task).checkpoint),expected,eps);
    }
    const solo={...cp,program:{qubits:1,gates:[flip(0)]}};
    diff(observe(solo,perform(solo).checkpoint),[0,0,-1,1,0,0,0,1],eps);
    assert.throws(()=>perform(cp,{op:5}),{code:"INVALID"});
    const second=perform(cp,{previous:first.checkpoint,tick:1});
    const third=ref(cp,second.checkpoint,2);
    const other=perform(cp,{previous:second.checkpoint,tick:2});
    diff(decode(third.output).counts,decode(other.output).counts,0);
    assert.deepEqual(third.checkpoint,other.checkpoint);
    for(const wrong of [first.checkpoint.slice(1),Uint8Array.from(first.checkpoint,(x,i)=>i===32?x^1:x)]){
      assert.throws(()=>perform(cp,{previous:wrong,tick:1}),{code:"CORRUPT"});
      ref(cp,wrong,1,false);
    }
    assert.throws(()=>perform(cp,{previous:first.checkpoint,tick:2}),{code:"CORRUPT"});
    assert.throws(()=>perform({...cp,seed:2},{previous:first.checkpoint,tick:1}),{code:"CORRUPT"});
  }
  const f={...baseline,requires:"feedback",precision:64,output:"summary",program:nativeFeedback.program};
  assert.deepEqual(test(f).counts,[2098,1998,0,0]);
  const mz=(i,bit)=>({op:"mz",q:[i],bit});
  for(const requires of ["feedback","stabilizer","sparse","mps"]){
    const o=test({...f,requires,shots:256,program:{...baseline.program,bits:2,gates:[...baseline.program.gates,mz(0,0),mz(1,1)]}});
    assert.deepEqual(o.counts,[121,0,0,135]);
  }
  assert.throws(()=>perform({...f,requires:"stabilizer"}),{code:"UNSUPPORTED"});
  for(const [pre,expected] of [[0,[64,0]],[1,[0,64]]]){
    // Both end in |0>. Only the mid-circuit classical bit can distinguish them.
    const gates=[...(pre?[flip(0)]:[]),mz(0,0),flip(0,"reset")];
    assert.deepEqual(test({...f,shots:64,program:{qubits:1,bits:1,gates}}).counts,expected);
  }
  const density=test({...f,requires:"density",program:baseline.program,noise:[{name:"amplitude_damping",q:0,probability:.5}]});
  diff(density.probabilities,[.5,0,.25,.25]);
  // Stable wire IDs across SWAP routing, classical readout and feedback.
  // Each histogram shot starts a new trajectory with counter zero.
  const pair=(n,feedback=false)=>({...f,requires:"mps-routed",bond:2,shots:256,
    program:{qubits:n,bits:2,gates:[flip(0,"h"),ctrl(0,n-1),mz(0,0),
      ...(feedback?[{...flip(n-1),when:[0,1]}]:[]),mz(n-1,1)]}});
  const damped=n=>({...f,requires:"density",program:{qubits:n,gates:[flip(0,"h"),ctrl(0,n-1)]},
    noise:[{name:"amplitude_damping",q:0,probability:.5}]});
  const rejects=(spec,code)=>{
    assert.throws(()=>perform(spec),{code});
    ref(spec,null,0,false);
    assert.equal(core.memory().live,0);
    stats.negative++;
  };
  let high=0;
  for(let i=0;i<256;i++)high+=word(f.seed+i,0)>>>31;
  for(const n of [2,5,16,22,31]){
    const spec=pair(n);
    const meta=inspect(core,bytes(spec));
    assert.equal(meta.mode,8);
    assert.equal(meta.stateBytes,32*(n+5)*4);
    assert.ok(meta.peak<16*1024*1024);
    assert.deepEqual(test(spec).counts,[256-high,0,0,high]);
    assert.deepEqual(test(pair(n,true)).counts,[256-high,high,0,0]);
    stats.mixed.push({variant,n,mode:meta.mode,peak:meta.peak,work:meta.work,high});
  }
  for(const n of [8,9,10]){
    const spec=damped(n),meta=inspect(core,bytes(spec));
    const probabilities=Array(2**n).fill(0);
    probabilities[0]=.5;
    probabilities[2**(n-1)]=probabilities[2**(n-1)+1]=.25;
    assert.equal(meta.stateBytes,32*4**n);
    diff(test(spec).probabilities,probabilities,1e-12);
    stats.mixed.push({variant,n,mode:meta.mode,peak:meta.peak,work:meta.work});
  }
  for(const spec of [pair(31),damped(10)]){
    const meta=inspect(core,bytes(spec));
    rejects({...spec,work:meta.work-1},"BUDGET");
    // Input byte length contributes to the JSON allowance. Measure with
    // the final decimal width, then check the exact one-byte boundary.
    const exact=inspect(core,bytes({...spec,budget:meta.peak})).peak;
    assert.equal(inspect(core,bytes({...spec,budget:exact})).peak,exact);
    rejects({...spec,budget:exact-1},"BUDGET");
  }
  for(const bond of [0,1,0xffffffff])rejects({...pair(5),bond},"BUDGET");
  rejects({...pair(31),shots:1048576},"BUDGET");
  rejects({...pair(5),precision:32},"UNSUPPORTED");
  rejects({...pair(5),noise:[]},"INVALID");
  rejects(damped(11),"BUDGET");
  rejects(damped(22),"BUDGET");
  const legacy={...pair(5),requires:"mps"};delete legacy.bond;
  rejects(legacy,"UNSUPPORTED");
  assert.deepEqual(test(pair(5)).counts,[256-high,0,0,high]);
  for(const bad of ["{",Uint8Array.of(0xff),JSON.stringify(baseline).slice(0,-1),
    '{"version":1,"version":1}',{...baseline,version:2},{...baseline,batch:4294967296},
    {...baseline,axis:2},{...baseline,shots:0},{...baseline,work:1},{...baseline,budget:1024},
    {...baseline,precision:16},{...baseline,requires:"qpu"},{...baseline,unknown:true},
    ...[ [ctrl(1,1)], [ctrl(0,2)], [flip(0,"unavailable")], [angle("rx","missing")],
         [{...flip(0),when:[0,1]}], Array(255).fill(flip(1)) ].map(gates=>({...baseline,program:{qubits:2,gates}})),
    {...baseline,program:{qubits:23,gates:[]}}, {...baseline,program:{qubits:22,gates:[]},batch:1024}]){
    assert.throws(()=>perform(bad),e=>!!e.code && e.code!=="TRAP" && e.code!=="LEAK");
    assert.equal(core.memory().live,0);
    stats.negative++;
  }
  assert.throws(()=>perform(baseline,{op:2,previous:new Float32Array([NaN,.3])}),{code:"CORRUPT"});
  const invalid=new Float32Array(10); invalid[0]=NaN;
  assert.throws(()=>perform(baseline,{op:2,previous:invalid}),{code:"NUMERIC"});
  test(baseline);
  stats.variants.push({variant,...core.memory()});
  core.close();
}
} finally {fs.rmSync(scratch,{recursive:true,force:true});}
console.log(JSON.stringify(stats));
if(report)fs.writeFileSync(report,JSON.stringify(stats,null,2)+"\n");
