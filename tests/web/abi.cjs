const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const dir = process.argv[2];
function open(name, kind="scalar") {
  const mod = new WebAssembly.Module(fs.readFileSync(path.join(dir,name,kind+".wasm")));
  assert.deepEqual(WebAssembly.Module.imports(mod), []);
  const api = new WebAssembly.Instance(mod, {}).exports;
  assert.equal(api.aw_abi(),1);
  assert.equal(api.aw_init(2,16<<20),403);
  assert.equal(api.aw_init(1,4096),402);
  assert.equal(api.aw_init(1,16<<20),0);
  assert.equal(api.aw_init(1,16<<20),408);
  return api;
}
for (const kind of ["scalar","simd"]) {
  const a=open("layout",kind), b=open("layout",kind);
  assert.equal(a.aw_begin(0,0,0,1),407);
  assert.equal(a.aw_begin(1,2**31,0,1),402);
  assert.equal(a.aw_begin(1,0,0xffffffff,32),402);
  assert.equal(a.aw_begin(1,0,0,16<<20),402);
  assert.equal(a.aw_begin(1,32,0,64),0);
  assert.equal(a.aw_begin(2,4,0,64),407);
  assert.equal(a.aw_cancel(2),407);assert.equal(a.aw_cancel(1),0);
  assert.equal(a.aw_execute(1),407);assert.equal(a.aw_begin(1,1,0,1),407);
  assert.equal(a.aw_begin(2,2,0,64),0);
  assert.notEqual(a.aw_execute(2),0);
  assert.equal(a.aw_output(2),0);assert.equal(a.aw_release(2),0);
  assert.equal(a.aw_begin(3,4,0,8),0);assert.equal(a.aw_execute(3),402);
  assert.equal(a.aw_release(3),0);
  const stale=a.memory.buffer;
  assert.equal(b.aw_begin(1,4,0,64),0);
  new Uint8Array(b.memory.buffer,b.aw_input(1),4).set([1,9,9,9]);
  for(let id=4;id<=303;id++){
    assert.equal(a.aw_begin(id,4,0,id===4?4<<20:64),0);
    assert.equal(a.aw_prior(id)%16,0);
    assert.equal(a.aw_input(id+1),0);
    new Uint8Array(a.memory.buffer,a.aw_input(id),4).set([1,2,3,4]);
    assert.equal(a.aw_execute(id),0);
    assert.equal(a.aw_cancel(id),407);
    assert.equal(a.aw_written(id),64);
    const words=new BigUint64Array(a.memory.buffer,a.aw_output(id),8);
    assert.deepEqual([...words],[4n,12n,4n,4n,9n,23n,2n,(1n<<64n)-3n]);
    assert.equal(a.aw_release(id),0);assert.equal(a.aw_release(id),407);
    assert.equal(a.aw_live(),0);
  }
  assert.notEqual(a.memory.buffer,stale);
  assert.equal(b.aw_execute(1),0);
  assert.equal(new BigUint64Array(b.memory.buffer,b.aw_output(1),8)[4],27n);
  assert.equal(b.aw_release(1),0);assert.equal(b.aw_close(),0);
  assert.equal(a.aw_close(),0);assert.equal(a.aw_begin(304,0,0,1),408);
  const cfg=open("config",kind);
  const config=path.join(dir,"config"), ok=fs.readFileSync(path.join(config,"in"));
  const expected=fs.readFileSync(path.join(config,"out"));
  const broken=Buffer.concat([ok,Buffer.from("enabled=false\n")]);
  const invalid=Buffer.from(ok);invalid[0]=255;
  // Non-ASCII bytes and signed values outside JS's lossless Number range.
  // A failed replacement or a short response must not leak the parsed table.
  let seq=0;
  for(const [src,capacity,code] of [[ok,expected.length,0],[broken,64,401],[invalid,64,401],
                                   [ok,expected.length-1,402],[ok,64,0]]){
    const id=++seq;
    assert.equal(cfg.aw_begin(id,src.length,0,capacity),0);
    new Uint8Array(cfg.memory.buffer,cfg.aw_input(id),src.length).set(src);
    assert.equal(cfg.aw_execute(id),code);
    if(code)assert.equal(cfg.aw_output(id),0);
    else {
      assert.equal(cfg.aw_written(id),expected.length);
      assert.deepEqual(Buffer.from(cfg.memory.buffer,cfg.aw_output(id),expected.length),expected);
    }
    assert.equal(cfg.aw_release(id),0);
    assert.equal(cfg.aw_live(),0);
  }
  assert.equal(cfg.aw_close(),0);
  const f=open("fit",kind);
  for(let i=1;i<=60;i++) {
    const slope=i%7-2, bias=0.125*i;
    assert.equal(f.aw_begin(i,48,0,32),0);
    new Float64Array(f.memory.buffer,f.aw_input(i),6).set([-2,-1,0,1,2].map(x=>slope*x+bias).concat(64));
    assert.equal(f.aw_execute(i),0);
    const [w,y,error,steps]=new Float64Array(f.memory.buffer,f.aw_output(i),4);
    assert(Math.abs(slope-w)<1e-12&&Math.abs(y-bias)<1e-7&&error<1e-14&&steps===64);
    assert.equal(f.aw_release(i),0);assert.equal(f.aw_live(),0);
  }
  let id=60;
  for(const value of [NaN,Infinity,-Infinity,-1,1.5,129,1e29]) {
    assert.equal(f.aw_begin(++id,48,0,32),0);
    new Float64Array(f.memory.buffer,f.aw_input(id),6).set([1,2,3,4,5,value]);
    assert.equal(f.aw_execute(id),401);
    assert.equal(f.aw_release(id),0);assert.equal(f.aw_live(),0);
  }
  assert.equal(f.aw_close(),0);
}
console.log("AW1 scalar + SIMD: layout, UTF-8 TOML, 64-bit values, growth, 600 calls, 120 fits, limits, stale tickets and isolation passed");
