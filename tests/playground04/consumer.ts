// Type-check against the generated SDK alongside tests/web/consumer.ts.
import {createAether,decodePlayground,type PlaygroundRequest,type PlaygroundResponse,type Task} from "./aether.js";

export async function runScalar(manifest:URL, signal:AbortSignal):Promise<number>{
  const editor=await createAether({manifest,module:"playground",backend:"scalar",threads:1});
  const job:PlaygroundRequest={version:1,entry:"main.aeth",function:"distance2",args:[3,4],limit:1000,files:[
    {path:"main.aeth",source:"use ops::square; fn distance2(x:f64,y:f64)->f64{square(x)+square(y)}"},
    {path:"ops.aeth",source:"pub fn square(x:f64)->f64{x*x}"}
  ]};
  try{
    const checked:PlaygroundResponse=decodePlayground((await editor.call(job,{op:2,signal})).output);
    if(checked.kind!=="pure" || !checked.checkedOnly || checked.value!==null)throw Error("missing type check");
    const result=decodePlayground((await editor.call(job,{op:1,signal})).output);
    if(result.kind!=="pure" || result.checkedOnly || result.type!=="f64")throw Error("expected f64");
    return result.value;
  }finally{await editor.dispose();}
}

export function kernel(input:Uint8Array):Task["program"]{
  const r=decodePlayground(input);
  if(r.kind!=="kernel")throw Error("expected a kernel");
  return r.program;
}
