// Run from the checkout root. Generate inputs without putting reference
// answers on the other machine. Compare only after pulling its outputs.
const fs=require("node:fs"),path=require("node:path"),crypto=require("node:crypto");
const {execFileSync}=require("node:child_process");
const {pathToFileURL}=require("node:url");
const assert=require("node:assert/strict");
const {build,estimate}=require(path.resolve("tests/web/workloads.cjs"));
const [mode,pkg,out]=process.argv.slice(2);
const dir=path.resolve(out);
const root=path.resolve(pkg);
const file=name=>path.join(dir,name);
const read=name=>fs.readFileSync(file(name));
const json=name=>JSON.parse(fs.readFileSync(path.join(root,name)));
const hash=buf=>crypto.createHash("sha256").update(buf).digest("hex");
const f64=list=>Buffer.from(Float64Array.from(list).buffer);
function doubles(b){
  return Array.from({length:b.length/8},(_,k)=>b.readDoubleLE(8*k));
}
async function main(){
  assert(mode==="prepare"||mode==="check");
  const bell=json("bell.json");
  const {decode}=await import(pathToFileURL(path.join(root,"public/lab/core.mjs")));
  const {decodeKernel}=await import(pathToFileURL(path.join(root,"public/mote/aether.js")));
  const rows=[];
  if(mode==="prepare"){
    fs.mkdirSync(dir);fs.mkdirSync(file("inputs"));fs.mkdirSync(file("reference"));
    const lines=["#!/bin/sh","set -eu","mkdir results"];
    function add(id,name,input,op=0){
      const source=file("inputs/"+id),destination=file("reference/"+id);
      const module=name==="editor"?"lab/playground":name+"/scalar";
      const buf=typeof input==="string"||Buffer.isBuffer(input)?input:JSON.stringify(input);
      fs.writeFileSync(source,buf);
      execFileSync(path.join(root,"native",name),[source,"-",destination,"-",String(op)],{stdio:"pipe"});
      lines.push("./aw1-host public/"+module+".wasm inputs/"+id+" results/"+id+" "+op+" >results/"+id+".json");
      rows.push({id,name,op,module,inputHash:hash(read("inputs/"+id))});
      return read("reference/"+id);
    }
    add("linear","fit",f64([-4.5,-2.5,-.5,1.5,3.5,64]));
    add("noisy","fit",f64([1,-2,-1.75,-5,-7.2,37]));
    add("editor","editor","fn kernel(){let q:QReg=qreg(3);init(q);h(q[2]);cx(q[2],q[0]);suspend();reset(q);qfree(q);}");
    add("bell","lab",bell);
    add("feedback","lab",{...bell,requires:"feedback",precision:64,output:"summary",
      program:JSON.parse(fs.readFileSync("examples/math/native.json")).program});
    add("damping","lab",{...bell,requires:"density",precision:64,output:"summary",
      noise:[{name:"amplitude_damping",q:0,probability:.5}]});
    const drive=add("drive","mote",f64([.63]),10);
    const state=add("evolve","mote",{...bell,precision:64,output:"summary",program:decodeKernel(drive).program});
    add("pose","mote",f64([decode(state).z]),11);
    for(const n of [16,22]){
      const task={...build(n),budget:96*1048576};
      const bounds=estimate(task);
      add("q"+n,"lab",task);
      const ref=file("reference/double"+n);
      fs.writeFileSync(ref+".json",JSON.stringify({...task,precision:64}));
      execFileSync(path.join(root,"native/lab"),[ref+".json","-",ref,"-"],{stdio:"pipe"});
      rows.at(-1).bounds=bounds;
    }
    // FP64 output, the reference workspace and the host copy together
    // cannot fit under the 96 MiB cap. Reject before allocating the vector.
    fs.writeFileSync(file("inputs/limit"),JSON.stringify({...build(22),precision:64,output:"amplitudes"}));
    lines.push("rc=0","./aw1-host public/lab/scalar.wasm inputs/limit results/limit 0 >results/limit.json || rc=$?",
      'test "$rc" = 1 && test ! -e results/limit');
    fs.writeFileSync(file("inputs/run.sh"),lines.join("\n")+"\n");
    fs.writeFileSync(file("cases.json"),JSON.stringify(rows));
    return;
  }
  for(const item of JSON.parse(read("cases.json"))){
    const {id,name}=item;
    const file1=read("reference/"+id),file2=read("results/"+id);
    const execution=JSON.parse(read("results/"+id+".json"));
    assert.equal(execution.code,0);
    assert.equal(file1.length,file2.length);
    const exact=file1.equals(file2);
    if(!exact){
      assert(name!=="editor" && id!=="drive",id);
      const x=doubles(file1),y=doubles(file2);
      x.forEach((v,i)=>assert(Math.abs(v-y[i])<=1e-12,id+" mismatch at "+i));
    }
    if(id.startsWith("q")){
      const fp64=decode(read("reference/double"+id.slice(1)));
      const fp32=decode(file2);
      const errors=Object.fromEntries(["norm","p0","p1","z"].map(k=>[k,Math.abs(fp64[k]-fp32[k])]));
      assert(Object.values(errors).every(e=>e<=5e-6),id+" precision");
      assert.deepEqual(fp64.counts,fp32.counts);
      item.fp64Errors=errors;
    }
    rows.push({...item,exact,execution,resultHash:hash(file2)});
  }
  const limit=JSON.parse(read("results/limit.json"));
  assert.equal(limit.code,402);
  assert.equal(limit.output+limit.saved,0);
  assert(!fs.existsSync(file("results/limit")) && limit.peak<8*1048576);
  fs.writeFileSync(file("standalone.json"),JSON.stringify({rows,limit},null,2)+"\n");
  console.log(rows.length,"independent AW1 checks,",rows.filter(v=>v.exact).length,"byte-identical");
}
main().catch(e=>{console.error(e);process.exitCode=1;});
