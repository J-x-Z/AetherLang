import {createAether,decodeKernel} from "./aether.js";
import {sphere,wires,histogram,correlation} from "./visuals.mjs";

const $=id=>document.getElementById(id);
const query=new URLSearchParams(location.search),base=query.has("baseline");
const MiB=1048576,quota=Number(query.get("budget")||"256");
const budget=Number.isInteger(quota)&&quota>=16&&quota<=256?quota*MiB:256*MiB;
const label={scalar:"CPU 标量",simd:"CPU SIMD",webgpu:"WebGPU",threads:"Worker"};
const degrees=x=>x*Math.PI/180;
const options=document.querySelectorAll("[data-tab]");
let app,compiler,editorReady,mode="guided",last,controller,serial=0,timer=0,disposed=false;
const ms=n=>Number.isFinite(n)?n.toFixed(2)+" ms":"—";
const size=n=>n>=MiB?(n/MiB).toFixed(2)+" MiB":n>=1024?(n/1024).toFixed(1)+" KiB":n+" B";
function message(id,msg){
  $(id).textContent=msg||"";$(id).hidden=!msg;
}
function problems(e){
  const explanation={
    BUDGET:"超出内存、输入或运算预算。请检查线路规模和采样数。",
    CORRUPT:"快照损坏，或量子位数、批量、种子、精度不匹配。",
    PRECISION:"当前 WebGPU 路径需要 FP32 和纯态线路。可切换至 CPU，或明确选择 FP32。",
    NO_GPU:"没有可用的 WebGPU 计算适配器。请选择 CPU 或自动模式。",
    NO_SIMD:"当前模块未启用 SIMD，请选择 CPU 标量。",
    VERSION:"任务或快照版本不兼容。",
    INVALID:"请检查任务字段、参数范围、量子位编号和门格式。",
    JSON_SYNTAX:"请检查 JSON 的引号、分隔符和 UTF-8 编码。",
    JSON_DUPLICATE:"同一个对象里不能重复使用字段名。",
    JSON_TYPE:"字段类型不匹配，请对照 AWT1 样例。",
    JSON_RANGE:"数值超出可表示的范围。",
    UNSUPPORTED:"该操作或能力不在此任务支持的范围内。",
    TIMEOUT:"本次执行超时，已终止相应 Worker。",
    TRAP:"执行超出隔离实例能力。请减少源码嵌套或检查输入。"
  };
  const field=e.details?.status;
  message("problem",(e.code?e.code+(field?" "+field:"")+" · ":"")+(explanation[e.code]||e.message));
  $("status").textContent="未提交本次结果";
}
function selection(){
  return {backend:$("backend").value,precision:Number($("precision").value)};
}
function controlState(){
  const busy=!!controller;
  const valid=!!last?.snapshot;
  document.body.setAttribute("aria-busy",String(busy));
  $("run").disabled=!app||busy;
  $("cancel").disabled=!busy;
  $("export").disabled=!last||busy;
  $("compare").disabled=!app||busy||base;
  $("next").disabled=busy||!valid;
  $("restore").disabled=busy||!app;
  $("save").disabled=busy||!valid;
}
function stop(announce=true){
  ++serial;clearTimeout(timer);
  if(controller)controller.abort();
  controller=null;
  if(announce)$("status").textContent="已取消";
  controlState();
}
function inputChanged(auto=true){
  stop(false);
  last=null;controlState();
  $("status").textContent="输入已更改";
  if(auto&&app)timer=setTimeout(()=>perform("run"),90);
}
function setMode(id){
  if(id===mode)return;
  if(id==="portable" && !$("json").value){
    try{$("json").value=JSON.stringify(last?.task||guided(),null,2);}catch{}
  }
  mode=id;
  for(const button of options){
    button.setAttribute("aria-pressed",String(button.dataset.tab===mode));
    $(button.dataset.tab).hidden=button.dataset.tab!==mode;
  }
  $("params").hidden=id==="portable";$("precision").disabled=id==="portable";
  inputChanged(id==="guided");
  message("problem");message("notice");
}
function taskFor(program){
  const seed=$("seed").valueAsNumber,shots=$("shots").valueAsNumber;
  if(!Number.isSafeInteger(shots)||shots<1||shots>1048576)throw Error("采样数应为 1 至 1,048,576 的整数。");
  if(!Number.isSafeInteger(seed)||seed<0||seed>4294967295)throw Error("随机种子应为 0 至 4,294,967,295 的整数。");
  return {version:1,requires:"state",precision:selection().precision,axis:0,batch:1,
    shots,seed,budget,work:536870912,output:"checkpoint",program};
}
function guided(){
  const qubits=Number($("qubits").value);
  const theta=degrees(+$("theta").value),phi=degrees(+$("phi").value);
  const gates=[{op:"ry",q:[0],angle:theta},{op:"rz",q:[0],angle:phi},{op:"h",q:[0]}];
  if($("entangle").checked)for(let j=1;j<qubits;j++)gates.push({op:"cx",q:[0,j]});
  return taskFor({qubits,gates});
}
function check(signal){if(signal.aborted||disposed)throw Object.assign(Error("取消"),{code:"CANCELLED"});}
async function readTask(signal){
  if(mode==="guided")return guided();
  if(mode==="portable"){
    const text=$("json").value;
    // Validate the original bytes before JSON.parse can erase duplicate keys.
    await app.run("inspect",text,{signal});check(signal);
    const t=JSON.parse(text);
    $("precision").value=String(t.precision);
    return text;
  }
  if(!compiler){
    if(!editorReady){
      editorReady=createAether({module:"playground",backend:"scalar",budget:32*MiB,
        webgpu:false,threads:1,simd:false,timeout:3000,queueLimit:0}).catch(e=>{editorReady=null;throw e;});
    }
    compiler=await editorReady;
    if(disposed)await compiler.dispose();
  }
  check(signal);
  const response=await compiler.call($("source").value,{signal,timeout:2000});
  check(signal);
  const {program}=decodeKernel(response.output);
  return taskFor(program);
}
function report(rows,metrics,info){
  const d=app.diagnostics();
  const memory=d.wasm.reduce((x,w)=>x+w.pages*65536,0);
  const items=[
    ["后端",label[metrics.selected]+" · "+metrics.reason],
    ["任务",rows.task.requires+" / FP"+rows.task.precision+" / "+rows.task.output],
    ["就绪时间",ms(d.readyMs)],["请求往返",ms(metrics.totalMs)],
    ["计算预算",info.work.toLocaleString("zh-CN")+" 单位"],["预估峰值上界",size(info.peak)],
    ["WASM 线性内存",size(memory)],["WASM 活跃分配",size(metrics.wasmLive)],
    ["调度",metrics.fallback?"已回退":"直接执行"],["Worker",d.isolated?"跨源隔离":"无跨源隔离"],
    ["加载",d.wasm.some(m=>m.streamed)?"流式":"字节"],["编辑器",compiler?"本地 QISA 编译器":"未加载"],
  ];
  if(metrics.selected==="webgpu")items.push(
    ["GPU",d.gpu.vendor+" "+(d.gpu.architecture||"")],["派发 / 提交",metrics.dispatches+" / "+metrics.submits],
    ["上传 / 读回",size(metrics.uploadBytes)+" / "+size(metrics.readbackBytes)],
    ["提交 / 等待 / 映射",[metrics.submitMs,metrics.queueWaitMs,metrics.mapMs].map(ms).join(" / ")]);
  const el=$("diagnostics");el.replaceChildren();
  for(const [key,value] of items){
    const item=document.createElement("div"),dt=document.createElement("dt"),dd=document.createElement("dd");
    dt.textContent=key;dd.textContent=value;item.append(dt,dd);el.append(item);
  }
  $("cost").textContent=label[metrics.selected]+" · "+ms(metrics.totalMs)+" · "+size(info.peak);
}
function present(record,expected,info){
  const {task,result,read,tick}=record;
  const metrics=result?.metrics||read.metrics;
  const state=read?.rows[0];
  const values=result?.counts||result?.probabilities;
  const p=result?.p1??(state?state.joint[2]+state.joint[3]:null);
  $("probLabel").textContent=p!==null?"模拟概率 P(1)":result.probabilities?"基态概率 P(0…0)":"零结果频率";
  const number=p??values[0]/(result.probabilities?1:task.shots);
  $("probability").textContent=(100*number).toFixed(4)+"%";
  $("expected").textContent=expected===null?"—":(expected*100).toFixed(4)+"%";
  $("delta").textContent=expected===null?"—":Math.abs(expected-p).toExponential(2);
  $("backendName").textContent=label[metrics.selected]+" · FP"+task.precision;
  $("tick").textContent=record.snapshot?"第 "+tick+" 步 · "+size(record.snapshot.length):"任务未请求快照";
  sphere(state,task.axis);wires(task);correlation(state,task);
  histogram(values||[state.joint[0]+state.joint[1],p],task.shots,result?task.requires:"restored");
  report(record,metrics,info);
  $("status").textContent=result?"本地运行完成":"已恢复快照";
  last=record;
}
async function perform(action,data){
  if(!app || disposed)return;
  stop(false);
  const id=serial,control=new AbortController(),signal=control.signal;
  controller=control;
  controlState();message("problem");message("notice");
  $("status").textContent=action==="restore"?"恢复中":mode==="editor"?"本地编译中":"计算中";
  try{
    const raw=action==="next"?last.raw:await readTask(signal);
    check(signal);
    const info=await app.run("inspect",raw,{signal});check(signal);
    const task=typeof raw==="string"?JSON.parse(raw):raw;
    let result=null,read=null,checkpoint=null,expected=null,comparison="";
    let tick=action==="next"?last.tick:0;
    if(action==="restore"){
      if(task.output!=="checkpoint")throw Error("请使用与快照匹配的 checkpoint 任务。");
      checkpoint=data;
      read=await app.observe(checkpoint,raw,{signal});
      check(signal);tick=await app.restore(checkpoint,raw,{signal});
    }else{
      const opts={backend:selection().backend,signal,tick};
      if(action==="next")opts.previous=last.snapshot;
      if(action==="compare"){
        if(task.precision!==32||task.requires!=="state")throw Error("对照要求 FP32 纯态任务，请明确选择精度和任务。");
        const cpu=await app.simulate(raw,{signal,backend:"scalar"});check(signal);
        result=await app.simulate(raw,{signal,backend:"webgpu",allowFallback:false});
        const gap=Math.max(...result.rows.map((row,i)=>Math.abs(row.p1-cpu.rows[i].p1)));
        comparison="CPU "+ms(cpu.metrics.totalMs)+" · GPU "+ms(result.metrics.totalMs)+
          " · 最大 |ΔP(1)| = "+gap.toExponential(3);
      }else result=await app.simulate(raw,opts);
      check(signal);
      if(tick===0 && mode==="guided"){
        const [ry,rz]=task.program.gates;
        const exact=await app.call(Float64Array.of(ry.angle,rz.angle),{op:10,capacity:8,signal});
        expected=new Float64Array(exact.output.buffer)[0];
      }
      if(result.checkpoint?.length){
        checkpoint=result.checkpoint;
        read=await app.observe(checkpoint,raw,{signal});
        tick=read.tick;
      }
    }
    check(signal);
    present({raw,task,result,read,tick,snapshot:checkpoint},expected,info);
    if(comparison)message("notice",comparison);
  }catch(e){
    if(id===serial&&!signal.aborted)problems(e);
  }finally{if(id===serial){controller=null;controlState();}}
}
function saveFile(bytes,type,name){
  const url=URL.createObjectURL(new Blob([bytes],{type}));
  const link=document.createElement("a");
  link.href=url;link.download=name;document.body.append(link);link.click();link.remove();
  setTimeout(()=>URL.revokeObjectURL(url),30000);
}
async function importFile(input,kind){
  const file=input.files?.[0];if(!file)return;
  input.value="";
  try{
    if(file.size>(kind==="task"?65536:budget/2))throw Error("文件超过当前内存限额。");
    const data=new Uint8Array(await file.arrayBuffer());
    if(kind==="task"){
      setMode("portable");$("json").value=new TextDecoder("utf-8",{fatal:true}).decode(data);
      inputChanged(false);await perform("run");
    }else await perform("restore",data);
  }catch(e){problems(e);}
}
for(const el of options)el.onclick=()=>setMode(el.dataset.tab);
for(const id of ["theta","phi","qubits","shots","seed","entangle","backend","precision"]){
  $(id).addEventListener("input",()=>{
    $("thetaVal").value=$("theta").value+"°";$("phiVal").value=$("phi").value+"°";
    $("qVal").value=$("qubits").value;inputChanged(mode==="guided"||id==="backend");
  });
}
for(const id of ["source","json"])$(id).oninput=()=>inputChanged(false);
$("run").onclick=()=>perform("run");
$("compare").onclick=()=>perform("compare");
$("next").onclick=()=>perform("next");
$("cancel").onclick=()=>stop();
$("save").onclick=()=>saveFile(last.snapshot,"application/octet-stream","aether-"+last.tick+".avs");
$("export").onclick=()=>saveFile(typeof last.raw==="string"?last.raw:JSON.stringify(last.task,null,2),
  "application/json","aether-task.json");
$("import").onclick=()=>$("taskFile").click();
$("restore").onclick=()=>$("stateFile").click();
$("taskFile").onchange=()=>importFile($("taskFile"),"task");
$("stateFile").onchange=()=>importFile($("stateFile"),"state");
addEventListener("pagehide",e=>{
  if(e.persisted)return;
  disposed=true;stop(false);app?.dispose();compiler?.dispose();
});
if(base){
  for(const o of $("backend").options)if(["simd","webgpu"].includes(o.value))o.disabled=true;
  $("compare").title="基线模式关闭 WebGPU";
}
controlState();
try{
  app=await createAether({budget,webgpu:!base,simd:!base,threads:false});
  if(disposed)await app.dispose();else await perform("run");
}catch(e){problems(e);}
