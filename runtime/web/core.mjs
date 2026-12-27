// AW1. Shared by the browser Worker, the no-DOM harness and native tests.
// Never cache a typed view across a Wasm invocation that can grow memory.
export const MB = 1048576;
export const MAX_BYTES = 512 * MB;
export const clock = () => performance.now();
export function failure(code, message, details) {
  return Object.assign(new Error(message), {code, details});
}
export function ensure(condition, code, message) {
  if (!condition) throw failure(code, message);
}
export function integer(x, label, max = 0xffffffff) {
  ensure(Number.isSafeInteger(x) && x >= 0 && x <= max, "INVALID", label + " is out of range");
  return x;
}
export const utf8 = new TextEncoder();
export const chars = new TextDecoder("utf-8", {fatal:true});
export function bytes(x) {
  if (x == null) return new Uint8Array();
  if (x instanceof ArrayBuffer) return new Uint8Array(x);
  if (ArrayBuffer.isView(x)) return new Uint8Array(x.buffer,x.byteOffset,x.byteLength);
  if (typeof x === "string") return utf8.encode(x);
  return utf8.encode(JSON.stringify(x, (_, v) => {
    if (typeof v === "number" && !Number.isFinite(v)) throw failure("INVALID","nonfinite JSON number");
    return v;
  }));
}
export function numericCode(code) {
  const names = {1:"INVALID",2:"ALLOCATION",3:"BUDGET",19:"NUMERIC",20:"JSON_SYNTAX",
    21:"BUDGET",22:"JSON_DUPLICATE",23:"JSON_TYPE",24:"JSON_RANGE",25:"UNSUPPORTED",
    401:"INVALID",402:"BUDGET",403:"VERSION",404:"UNSUPPORTED",405:"CORRUPT",406:"NUMERIC",
    407:"STALE",408:"CLOSED"};
  if (code) throw failure(names[code] || "APPLICATION","Aether execution failed ("+code+")", {status:code});
}
export function simdAvailable() {
  // () -> v128, i32.const 0, i8x16.splat
  return WebAssembly.validate(Uint8Array.of(0,97,115,109,1,0,0,0,1,5,1,96,0,1,123,
    3,2,1,0,10,8,1,6,0,65,0,253,15,11));
}

export async function openModule(source, {budget=256*MB, host={}}={}) {
  integer(budget,"memory budget",MAX_BYTES);
  ensure(budget>=2*MB && budget%65536===0, "BUDGET","expected a page-aligned budget of at least 2 MiB");
  let api, events, eventBytes, seed, tick, seq = 0;
  function span(ptr,len) {
    ptr >>>= 0; len >>>= 0;
    const buffer = api.memory.buffer;
    ensure(ptr && ptr<=buffer.byteLength && len<=buffer.byteLength-ptr,"BOUNDS","invalid host memory span");
    return new Uint8Array(buffer,ptr,len);
  }
  function post(type,p,n) {
    eventBytes += n>>>0;
    ensure(events.length<256 && eventBytes<=MB,"BUDGET","host event quota exceeded");
    const data = span(p,n);
    events.push({type,data:type==="log" ? chars.decode(data) : data.slice()});
    return n;
  }
  const env = Object.create(null);
  for (const name of ["sin","cos","exp","log","pow","atan2","tanh"]) env[name] = Math[name];
  // json.aeth validates grammar and exact end position; this only supplies
  // correctly rounded decimal -> binary64 conversion to its C ABI.
  env.strtod = (p, end) => {
    const encoded = span(p, Math.min(4096,api.memory.buffer.byteLength-(p>>>0)));
    // Short fixed-point literals need no string or regexp. With at most
    // 15 digits the integer numerator and power of ten are exact in f64.
    // Round only the final division and preserve the sign of zero.
    const negative=encoded[0]===45;
    let i=negative||encoded[0]===43?1:0, digits=0, value=0, scale=1, fraction=false;
    while(i<encoded.length){
      const c=encoded[i];
      if(c>=48 && c<=57){
        if(++digits<=15){
          value=value*10+(c-48);
          if(fraction)scale*=10;
        }
      }else if(c===46 && !fraction)fraction=true;
      else break;
      i++;
    }
    if(!digits)i=0;
    else if(digits<=15 && encoded[i]!==69 && encoded[i]!==101){
      value=(negative?-value:value)/scale;
    }else{
      // Longer mantissas and exponents still use the engine's decimal
      // conversion. An incomplete exponent is outside the matched prefix.
      if(encoded[i]===69 || encoded[i]===101){
        let j=i+1;
        if(encoded[j]===43 || encoded[j]===45)j++;
        while(encoded[j]>=48 && encoded[j]<=57)i=++j;
      }
      value=Number(chars.decode(encoded.subarray(0,i)));
    }
    if(end) {
      const slot=span(end,4);
      new DataView(slot.buffer,slot.byteOffset,4).setUint32(0,p+i,true);
    }
    return value;
  };
  if (host.log) env.aw_log=(p,n)=>post("log",p,n);
  if (host.write) env.aw_write=(p,n)=>post("write",p,n);
  if (host.present) env.aw_present=(p,n)=>post("present",p,n);
  if (host.request) env.aw_request=(p,n)=>post("request",p,n);
  if (host.files) env.aw_read=(id,p,cap)=>{
    const data=host.files[id>>>0];
    if(!(data instanceof Uint8Array) || data.length>(cap>>>0))return -1;
    span(p,data.length).set(data);return data.length;
  };
  if (host.clock) {
    ensure(Number.isFinite(host.clock.step) && host.clock.step>0,"INVALID","invalid fixed timestep");
    env.aw_now=()=>tick*host.clock.step;
  }
  if (host.random) env.aw_random=()=>seed=(Math.imul(seed,1664525)+1013904223)>>>0;
  const imports={env};
  const t=clock();
  let instance, module, streamed=false, mime=null, downloadMs=0;
  if(typeof Response!=="undefined" && source instanceof Response) {
    ensure(source.ok,"LOAD","HTTP "+source.status+" loading "+source.url);
    mime=source.headers.get("content-type");
    if(mime?.trim().toLowerCase()==="application/wasm" && WebAssembly.instantiateStreaming) {
      ({instance,module}=await WebAssembly.instantiateStreaming(source,imports));
      streamed=true;
    } else {
      source=await source.arrayBuffer();
      downloadMs=clock()-t;
    }
  }
  if (!instance) {
    if(source instanceof WebAssembly.Module) {
      module=source;instance=await WebAssembly.instantiate(module,imports);
    } else ({module,instance}=await WebAssembly.instantiate(source,imports));
  }
  const built=clock();
  api=instance.exports;
  ensure(api.aw_abi()===1,"VERSION","unsupported Aether ABI");
  numericCode(api.aw_init(1,budget));
  const meta={streamed,mime,downloadMs,instantiateMs:built-t-downloadMs,initMs:clock()-built,
    imports:WebAssembly.Module.imports(module).map(i=>i.name)};
  return {
    meta, module,
    memory:()=>({pages:api.memory.buffer.byteLength/65536,live:api.aw_live(),peak:api.aw_peak()}),
    close(){numericCode(api.aw_close());},
    invoke(input,{op=0,previous,capacity=65536,seed:initial=42,tick:step=0,first=0,items=0}={}) {
      const raw=bytes(input), prior=bytes(previous);
      integer(op,"operation"); integer(capacity,"capacity",MAX_BYTES);
      integer(first,"first");integer(items,"items");
      tick=integer(step,"tick");seed=integer(initial,"seed");
      const id=integer(++seq,"call ID");
      ensure(raw.length<=MB && prior.length<=budget,"BUDGET","input exceeds the memory budget");
      numericCode(api.aw_begin(id,raw.length,prior.length,capacity));
      events=[];eventBytes=0;
      let called=false;
      try {
        span(api.aw_input(id),raw.length).set(raw);
        span(api.aw_prior(id),prior.length).set(prior);
        called=true;
        numericCode(api.aw_execute(id,op,seed,tick,first,items));
        const ptr=api.aw_output(id), n=api.aw_written(id), saved=api.aw_saved(id);
        ensure(n+saved<=capacity,"BOUNDS","output beyond allocation");
        return {output:span(ptr,n).slice(),checkpoint:span(ptr+n,saved).slice(),events};
      } finally {
        // A trap can leave the Wasm stack in use. The supervisor retires
        // that instance. No later request executes on a poisoned stack.
        const state=called?api.aw_release(id):api.aw_cancel(id);
        if(state) throw failure("TRAP","execution trapped; discard the instance");
        ensure(api.aw_live()===0,"LEAK","application left live allocations");
      }
    }
  };
}

export function inspect(core,input,opts={}) {
  const r=core.invoke(input,{op:3,capacity:80,first:opts.first,items:opts.items});
  const a=new Uint32Array(r.output.buffer);
  ensure(a.length===20 && a[0]===0x31505741,"VERSION","expected AWP1 metadata");
  return {qubits:a[1],batch:a[2],depth:a[3],mode:a[4],precision:a[5],shots:a[6],seed:a[7],
    first:a[8],output:a[9],axis:a[10],peak:a[11],work:a[12],stateBytes:a[13],reply:a[14],saved:a[15],budget:a[16],gpuPeak:a[17],controlled:a[18],rotations:a[19]};
}

export function decode(output) {
  ensure(output.byteLength>=64 && output.byteLength%8===0,"CORRUPT","invalid simulation result length");
  const h=new Float64Array(output.buffer,output.byteOffset,8);
  ensure(h[0]===1,"VERSION","unexpected result schema");
  const [,mode,qubits,batch,axis,shots,seed,precision]=h;
  const result={mode,qubits,batch,axis,shots,seed,precision};
  if(mode!==0) {
    result[mode===5?"probabilities":"counts"]=Array.from(new Float64Array(output.buffer,output.byteOffset+64));
    return result;
  }
  const values=new Float64Array(output.buffer,output.byteOffset+64,6*batch);
  result.rows=Array.from({length:batch},(_,i)=>{
    const [p0,p1,z,n0,n1,norm]=values.subarray(6*i,6*i+6);
    return {p0,p1,z,counts:[n0,n1],norm};
  });
  Object.assign(result,result.rows[0]);
  const start=64+48*batch;
  if(output.byteLength>start) {
    const T=precision===32?Float32Array:Float64Array;
    result.amplitudes=new T(output.buffer,output.byteOffset+start);
    ensure(result.amplitudes.length===batch*2**(qubits+1),"CORRUPT","state length mismatch");
  }
  return result;
}
