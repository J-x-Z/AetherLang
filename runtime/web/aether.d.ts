export type Backend = "auto" | "scalar" | "simd" | "threads" | "webgpu";
export type Payload = ArrayBuffer | ArrayBufferView | string | object | null;
export type Ticket<T> = Promise<T> & { readonly id: number };
export type Gate = {op: "x"|"y"|"z"|"h"|"cx"|"cz"|"swap"|"rx"|"ry"|"rz"|"mz"|"reset";
  q: number[]; angle?: number|string; bit?: number; when?: [number,0|1]};
export interface Task {
  version: 1; requires: "state"|"feedback"|"density"|"stabilizer"|"mps"|"mps-routed"|"sparse";
  /** Required only for mps-routed. Exact mode refuses overflow. */
  bond?:number;
  precision: 32|64; axis:number; batch:number; shots:number; seed:number; work:number; budget:number;
  output:"summary"|"amplitudes"|"checkpoint";
  program:{qubits:number; bits?:number; parameters?:Record<string,number>; gates:Gate[]};
  noise?:{name:"amplitude_damping"|"phase_damping";q:number;probability:number}[];
}
export interface Capabilities {
  files?:Array<Uint8Array>; clock?:{step:number}; random?:boolean;
  log?:(line:string,id:number)=>void; write?:(data:Uint8Array,id:number)=>void;
  present?:(data:Uint8Array,id:number)=>void; request?:(data:Uint8Array,id:number)=>void;
}
export interface Settings {
  manifest?: URL|string; root?: URL|string; backend?:Backend; allowFallback?:boolean;
  simd?:boolean; threads?:number|boolean; webgpu?:boolean; worker?:true; seed?:number;
  timeout?:number; queueLimit?:number; budget?:number; host?:Capabilities; module?:"application"|"playground";
}
export interface RequestOptions {
  backend?:Backend; allowFallback?:boolean; timeout?:number; signal?:AbortSignal; seed?:number;
  op?:number; capacity?:number; previous?:ArrayBuffer|Uint8Array; tick?:number; reuse?:number; latencyMs?:number;
}
export interface Metrics {
  ticket:number; elapsedMs:number; totalMs:number; requested:Backend; selected:Exclude<Backend,"auto">;
  reason:string; fallback:boolean; wasmPeak:number; wasmLive:number; peakBound?:number;
  submits?:number; dispatches?:number; readbackBytes?:number; uploadBytes?:number; lanes?:number;
  queueWaitMs?:number; submitMs?:number; mapMs?:number; copyMs?:number; resident?:boolean; deviceBytes?:number;
}
export interface Diagnostics {
  readyMs:number; manifestMs:number; variant:"scalar"|"simd"; last:Metrics|null; completed:number;
  queued:number; running:number|null; paused:boolean; closed:boolean; tick:number; stateBytes:number;
  gpu:Record<string,unknown>|null; unavailable?:string|null; children:number; generation:number;
  wasm:Array<{variant:string;streamed:boolean;peak:number;live:number;pages:number;imports:string[]}>;
}
export interface Observation { p0:number; p1:number; z:number; norm:number; counts:[number,number] }
export interface Simulation {
  metrics:Metrics; mode:number; qubits:number; axis:number; batch:number; shots:number; seed:number;
  precision:32|64; p0?:number; p1?:number; z?:number; norm?:number; rows?:Observation[];
  counts?:number[]; probabilities?:number[]; amplitudes?:Float32Array|Float64Array; checkpoint?:Uint8Array;
}
export interface ReducedState {
  x:number; y:number; z:number; purity:number; joint:[number,number,number,number];
}
export interface RawResult {output:Uint8Array; checkpoint:Uint8Array; metrics:Metrics}
export type Description = Record<string,number>;
export interface Aether {
  readonly manifest:Record<string,unknown>;
  call(input:Payload,options?:RequestOptions):Ticket<RawResult>;
  run(action:"call"|"run",input:Payload,options?:RequestOptions):Ticket<RawResult>;
  run(action:"simulate",input:Payload,options?:RequestOptions):Ticket<Simulation>;
  run(action:"inspect",input:Payload,options?:RequestOptions):Ticket<Description>;
  simulate(input:Payload,options?:RequestOptions):Ticket<Simulation>;
  inspect(input:Payload):Ticket<Description>;
  step(input:Payload,options?:RequestOptions):Ticket<Simulation>;
  snapshot():Uint8Array;
  observe(snapshot:Uint8Array|ArrayBuffer,task:Payload,opts?:RequestOptions):Ticket<{tick:number;metrics:Metrics;rows:ReducedState[]}>;
  restore(snapshot:Uint8Array|ArrayBuffer,task:Payload,opts?:RequestOptions):Ticket<number>;
  reset():void; pause():void; resume():void; cancel(id:number):boolean; dispose():Promise<void>;
  diagnostics():Diagnostics;
  probe():Ticket<Record<string,unknown>>; calibrate():Ticket<Record<string,unknown>>;
}
export function createAether(options?:Settings):Promise<Aether>;
export function decodeKernel(output:Uint8Array):{program:Task["program"];lines:number[]};
export interface PlaygroundRequest {
  version:1; entry:string; function:string; args:(number|boolean)[];
  files:{path:string;source:string}[]; limit:number;
}
export type PlaygroundResponse =
  | {kind:"kernel";program:Task["program"];lines:number[]}
  | ({kind:"pure";steps:number;modules:number;functions:number} & (
      | {type:"i32"|"f64"|"bool";checkedOnly:true;value:null}
      | {type:"i32"|"f64";checkedOnly:false;value:number}
      | {type:"bool";checkedOnly:false;value:boolean}));
export function decodePlayground(output:Uint8Array):PlaygroundResponse;
export function defineAetherElement(tag?:string):void;
