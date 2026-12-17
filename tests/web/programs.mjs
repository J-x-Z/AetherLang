// Replay unmodified applications with no browser, WASI or privileged imports.
import {readFileSync} from "node:fs";
import {join} from "node:path";
import assert from "node:assert/strict";
import {openModule} from "../../runtime/web/core.mjs";

const [root,...programs]=process.argv.slice(2);
assert(programs.length>0);
for(const variant of ["scalar","simd"]) {
  const load=name=>openModule(readFileSync(join(root,name,variant+".wasm")));
  for(const name of programs) {
    const app=await load(name);
    for(let n=0;n<3;n++) {
      const {output,checkpoint}=app.invoke(null,{capacity:4});
      assert.equal(output.length,4);
      assert.equal(new DataView(output.buffer).getInt32(0,true),0,name+" on "+variant);
      assert.equal(checkpoint.length,0);
      assert.equal(app.memory().live,0,name+" retained a guest allocation");
    }
    app.close();
  }
  // In particular, equal zeros take the sign of the second argument.
  const app=await load("adjacent");
  assert.deepEqual(app.meta.imports,[]);
  const tiny=Number.MIN_VALUE, high=Number.MAX_VALUE, step=Number.EPSILON;
  for(const [x,y,expected] of [
    [0,-0,-0],[-0,0,0],[3,3,3],[0,-1,-tiny],[-0,1,tiny],
    [-tiny,1,-0],[tiny,-1,0],[1,2,1+step],[1,-1,1-step/2],
    [-1,0,-1+step/2],[-1,-2,-1-step],[high,Infinity,Infinity],
    [-high,-Infinity,-Infinity],[-Infinity,0,-high],[Infinity,0,high],
    [NaN,0,NaN],[1,NaN,NaN],
  ]){
    const r=app.invoke(Float64Array.of(x,y),{capacity:8});
    assert.equal(new Float64Array(r.output.buffer)[0],expected);
    assert.equal(app.memory().live,0);
  }
  app.close();
}
console.log("Native + Wasm scalar/SIMD: fixed steps, panels, viewport clipping and adjacent doubles passed");
