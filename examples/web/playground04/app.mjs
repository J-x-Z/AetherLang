import {createAether,decodePlayground} from "./aether.js";

const $=id=>document.getElementById(id);
const show=(id,value)=>{$(id).textContent=value;};
const MiB=1048576;
const local=new TextEncoder();
const drafts={
  multi:{fn:"distance2",args:"[3, 4]",files:[
    {path:"main.aeth",source:`use ops::square;

// 计算二维向量的长度平方
fn distance2(x:f64, y:f64) -> f64 {
    square(x) + square(y)
}
`},
    {path:"ops.aeth",source:`pub fn square(x:f64) -> f64 {
    x * x
}
`}
  ]},
  loop:{fn:"triangle",args:"[20]",files:[
    {path:"main.aeth",source:`// 前 n 个自然数的和
fn triangle(n:i32) -> i32 {
    let mut i:i32 = 0;
    let mut sum:i32 = 0;
    while i < n {
        i += 1;
        sum += i;
    }
    sum
}
`}
  ]},
  kernel:{fn:"kernel",args:"[1.5707963267948966]",files:[
    {path:"main.aeth",source:`fn kernel(theta:f64) {
    let q:QReg = qreg(2);
    init(q);
    ry(q[0], theta);
    cx(q[0], q[1]);
    suspend();
    reset(q);
    qfree(q);
}
`}
  ]}
};
const status={idle:"等待运行",checking:"检查中",running:"运行中",success:"已完成",checked:"检查通过",
  error:"未完成",cancelled:"已停止",closed:"已释放"};
let draft=drafts.multi, file=0, compiler=null, simulator=null, active=null, mark=null, closing=false;
function phase(name,message) {
  document.body.dataset.phase=name;
  show("phase",status[name]);show("message",message);
  $("content").hidden=$("circuit").hidden=$("jump").hidden=true;
  $("metrics").replaceChildren();$("gates").replaceChildren();
  show("type","");show("value","");mark=null;
  const busy=name==="checking"||name==="running";
  $("check").disabled=busy||closing;
  $("run").hidden=busy;$("run").disabled=closing;$("stop").hidden=!busy;
  workers();
}
function workers() {
  show("workers",compiler?(simulator?"编译与模拟 Worker 已分离":"编译 Worker 已启动"):"编译器未加载");
  $("close").disabled=closing||!(compiler||simulator);
}
function numbers(){
  const text=$("source").value;
  show("numbers",Array.from({length:text.split("\n").length},(_,i)=>i+1).join("\n"));
  $("numbers").scrollTop=$("source").scrollTop;
  const before=text.slice(0,$("source").selectionStart);
  show("position", "Ln "+before.split("\n").length+" · Col "+(before.length-before.lastIndexOf("\n")));
}
function edit(index) {
  file=index;
  $("files").replaceChildren(...draft.files.map(({path},i)=>{
    const button=document.createElement("button");
    button.type="button";button.textContent=path;
    button.setAttribute("aria-pressed",String(i===file));
    button.addEventListener("click",()=>edit(i));
    return button;
  }));
  $("source").value=draft.files[file].source;
  $("source").setSelectionRange(0,0);
  $("source").scrollTop=$("source").scrollLeft=0;
  $("remove").hidden=file===0;
  $("add").disabled=draft.files.length>=8;
  $("create").hidden=true;
  $("files").children[file].scrollIntoView({block:"nearest",inline:"nearest"});
  numbers();
}
function request(){
  const args=JSON.parse($("args").value);
  if(!Array.isArray(args)||args.some(x=>typeof x!=="boolean"&&!Number.isFinite(x)))
    throw Error("位置参数需要填入数字或布尔值组成的数组。");
  const limit=$("function").value==="kernel"?100000:Number($("limit").value);
  if(!Number.isInteger(limit)||limit<1||limit>100000)throw Error("步数上限应为 1 到 100,000 的整数。");
  return {version:1,entry:"main.aeth",function:$("function").value,args,files:draft.files,limit};
}
function cancel(){
  if(!active)return;
  const last=active;active=null;last.abort();
  phase("cancelled","运行已停止，当前草稿已保留。");
}
function changed(){
  cancel();
  draft.fn=$("function").value;draft.args=$("args").value;
  $("qcontrols").hidden=draft.fn!=="kernel";
  $("limit").disabled=draft.fn==="kernel";
  let angle=false;
  try{
    const job=request(),length=local.encode(JSON.stringify(job)).length;
    show("bytes",length.toLocaleString("en-US")+" / 8,192 B");
    angle=job.args.length===1 && Number.isFinite(job.args[0]) && Math.abs(job.args[0])<=3.141593;
    if(angle)$("angle").value=String(job.args[0]);
  }catch{show("bytes","检查参数");}
  $("angle").hidden=$("angleLabel").hidden=!angle;
  phase("idle",draft.fn==="kernel"?"运行后显示末线的概率、抽样次数和实际计算后端。":"运行后显示函数返回值、类型和实际执行步数。");
}
function select(){
  draft=drafts[$("preset").value];
  $("function").value=draft.fn;$("args").value=draft.args;
  edit(0);changed();
}
function metric(name,value){
  const dt=document.createElement("dt"),dd=document.createElement("dd");
  dt.textContent=name;dd.textContent=value;$("metrics").append(dt,dd);
}
function loaded(which){
  const front=which==="compiler";
  let task=front?compiler:simulator;
  if(!task){
    task=createAether(front?{module:"playground",backend:"scalar",webgpu:false,timeout:5000,
      budget:32*MiB,threads:1,queueLimit:0}:{backend:"auto",threads:1,queueLimit:0,budget:160*MiB});
    if(front)compiler=task;else simulator=task;
    task.catch(()=>{if(compiler===task)compiler=null;if(simulator===task)simulator=null;workers();});
    workers();
  }
  return task;
}
function kernelResult(view,result){
  const gates=view.program.gates;
  show("type","P(q"+result.axis+" = 1)");
  show("value",(result.p1*100).toFixed(3)+"%");
  $("circuit").hidden=false;
  $("fill").style.width=Math.min(100,Math.max(0,result.p1*100))+"%";
  for(let i=0;i<Math.min(8,gates.length);i++){
    const g=gates[i],token=document.createElement("code");
    token.textContent=g.op.toUpperCase()+" "+g.q.map(q=>"q"+q).join(" → ");
    token.title="第 "+view.lines[i]+" 行";$("gates").append(token);
  }
  if(gates.length>8)$("gates").append("…");
  metric("线路",result.qubits+" 线 · "+gates.length+" 门");
  metric("测得 1",result.counts[1]+" / "+result.shots);
  metric("模拟后端",result.metrics.selected+" · FP"+result.precision);
}
async function execute(checkOnly){
  if(active||closing)return;
  const controller=new AbortController(),signal=controller.signal;
  active=controller;
  phase(checkOnly?"checking":"running","正在本地检查源码。");
  const start=performance.now();
  try {
    const job=structuredClone(request());
    if(local.encode(JSON.stringify(job)).length>8192)throw Error("请求超过 8,192 字节，请精简源码和参数。");
    const engine=await loaded("compiler");
    if(signal.aborted)return;
    const r=await engine.call(job,{op:checkOnly?2:1,signal});
    if(signal.aborted)return;
    const view=decodePlayground(r.output);
    if(view.kind==="kernel"&&!checkOnly){
      show("message","线路已通过检查，正在模拟。");
      const sim=await loaded("simulator");
      if(signal.aborted)return;
      const backend=$("backend").value;
      const res=await sim.simulate({version:1,precision:32,requires:"state",batch:1,
        shots:4096,axis:view.program.qubits-1,seed:731,budget:160*MiB,work:536870912,
        output:"summary",program:view.program},{backend,allowFallback:backend==="auto",signal});
      if(signal.aborted)return;
      phase("success","");kernelResult(view,res);
    } else if(checkOnly){
      phase("checked",view.kind==="kernel"?"已验证线路与量子资源的使用顺序，未开始模拟。":"已检查所有导入文件和函数，未执行入口。");
      metric("检查对象",view.kind==="kernel"?view.program.gates.length+" 门":view.modules+" 文件 · "+view.functions+" 函数");
    } else {
      phase("success","");show("type",view.type);
      show("value",String(view.value));metric("已检查",view.modules+" 文件 · "+view.functions+" 函数");
      metric("执行步数",view.steps+" / "+job.limit);
    }
    $("content").hidden=checkOnly;
    metric("本次耗时",(performance.now()-start).toFixed(1)+" ms");
    metric("编译 Worker 峰值",(r.metrics.wasmPeak/MiB).toFixed(2)+" MiB");
  }catch(error){
    if(signal.aborted)return;
    phase("error",(error.code?error.code+" · ":"")+error.message);
    if(error.details?.path){mark=error.details;$("jump").hidden=false;}
  }finally{if(active===controller)active=null;}
}
async function closeWorkers(){
  if(closing)return;
  closing=true;cancel();
  const clients=[compiler,simulator];compiler=simulator=null;
  phase("closed","正在释放资源。");
  await Promise.allSettled(clients.filter(Boolean).map(async item=>(await item).dispose()));
  closing=false;phase("closed","Worker 已释放。再次运行会创建新实例，草稿保留在本页。");
}
$("source").addEventListener("input",()=>{draft.files[file].source=$("source").value;numbers();changed();});
$("source").addEventListener("scroll",()=>{$("numbers").scrollTop=$("source").scrollTop;});
for(const name of ["keyup","click","select"])$("source").addEventListener(name,numbers);
$("preset").addEventListener("change",select);
for(const name of ["function","args","limit","backend"])$(name).addEventListener("input",changed);
$("angle").addEventListener("input",()=>{$("args").value="["+$("angle").value+"]";changed();});
$("add").addEventListener("click",()=>{$("create").hidden=false;$("path").focus();});
$("dismiss").addEventListener("click",()=>{$("create").hidden=true;});
$("create").addEventListener("submit",event=>{
  event.preventDefault();
  const path=$("path").value;cancel();
  if(!/^[A-Za-z_]\w{0,47}\.aeth$/.test(path)||draft.files.some(f=>f.path===path)||draft.files.length>=8){
    phase("error","请使用新的同级 .aeth 文件名，只含字母、数字和下划线，以字母或下划线开头。");return;
  }
  draft.files.push({path,source:""});$("path").value="";
  edit(draft.files.length-1);changed();$("source").focus();
});
$("remove").addEventListener("click",()=>{
  if(!file)return;
  draft.files.splice(file,1);edit(0);changed();
});
$("jump").addEventListener("click",()=>{
  if(!mark)return;
  const index=draft.files.findIndex(f=>f.path===mark.path);
  if(index<0)return;
  edit(index);
  const input=$("source"),lines=input.value.split("\n");
  let at=lines.slice(0,mark.line-1).reduce((s,x)=>s+x.length+1,0),column=1;
  for(const c of lines[mark.line-1]||""){
    if(column>=mark.column)break;
    column+=local.encode(c).length;at+=c.length;
  }
  input.focus();input.setSelectionRange(at,at+1);
  input.scrollTop=Math.max(0,(mark.line-3)*parseFloat(getComputedStyle(input).lineHeight));numbers();
});
$("check").addEventListener("click",()=>execute(true));
$("run").addEventListener("click",()=>execute(false));
$("stop").addEventListener("click",cancel);
$("close").addEventListener("click",closeWorkers);
addEventListener("keydown",event=>{
  if(event.key==="Enter"&&(event.ctrlKey||event.metaKey)){event.preventDefault();execute(false);}
  if(event.key==="Escape")cancel();
});
addEventListener("pagehide",closeWorkers);
// Reopen a clean workspace even when a browser restores form controls on reload.
$("preset").value="multi";
$("backend").value="scalar";
$("limit").value="100000";
select();
