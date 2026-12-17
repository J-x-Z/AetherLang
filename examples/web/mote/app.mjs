import {createAether,decodeKernel} from "./aether.js";
import {createMotion,MOTION_HZ} from "./motion.mjs";
import {createRenderer} from "./view.mjs";

const $=id=>document.getElementById(id);
const query=new URLSearchParams(location.search);
const baseline=query.has("baseline");
const now=()=>performance.now();
const period=1000/MOTION_HZ;
const reduced=matchMedia("(prefers-reduced-motion:reduce)").matches;
const clamp=(x,a,b)=>Math.max(a,Math.min(b,x));
const mix=(a,b,x)=>a+(b-a)*x;
const fields=["width","radius","tint","spread","lift","light"];
const modes=[["流滴","Droplet"],["月兔","Luna"],["星鳐","Skyray"]];
let form=0,drive=Number($("drive").value)/100,paused=false,frozen=false,fixed=false,low=reduced;
let asleep=false,visible=!document.hidden,dying=false,busy=false,ready=false,restart=false;
let app,model,renderer,last,prior,changed,held,azimuth=-.12,elevation=.107,pan=null;
let animation=0,simulation=0,wakeTimer=0,drawTimer=0,nextStep=0,lastPaint=0,visualTime=0,frames=0,smile=0;
const weights=[1,0,0];
function fail(error){
  $("problem").textContent=(error.code||"Mote")+" · "+error.message;
  $("problem").hidden=false;paused=true;schedule();
}
function label(){
  $("live").textContent=asleep?"休眠中":paused?"已暂停":frozen?"模拟冻结":ready?"运行中":"准备中";
  $("pause").title=paused?"继续":"暂停";
  $("pause").setAttribute("aria-label",$("pause").title);
  $("pause").setAttribute("aria-pressed",String(paused));
  $("freeze").setAttribute("aria-pressed",String(frozen));
  $("lock").setAttribute("aria-pressed",String(fixed));
  $("low").setAttribute("aria-pressed",String(low));
  $("wake").hidden=!asleep;
  $("hint").hidden=asleep;
  $("hint").textContent=fixed?"相机已固定 · 调整下方旋转角":"拖动旋转 · 轻点变形";
  document.body.dataset.idle=String(asleep||paused||frozen);
}
const canDraw=()=>ready&&!dying&&visible&&!paused&&!asleep;
const canSimulate=()=>canDraw()&&!frozen;
function draw(time,settle=false){
  if(!last || dying)return;
  const dt=lastPaint?clamp(time-lastPaint,0,65)*.001:0;
  lastPaint=time;
  if(canDraw())visualTime+=dt;
  for(let i=0;i<3;i++)weights[i]=mix(weights[i],Number(i===form),settle||reduced?1:1-Math.exp(-dt*9));
  const f={};
  const s=clamp((time-changed)/period,0,1);
  for(const k of fields)f[k]=mix(prior[k],last[k],settle||frozen||paused||reduced?1:s*s*(3-2*s));
  const t=reduced?0:visualTime;
  const yaw=azimuth+.095*Math.sin(t*.85),pitch=elevation+.022*Math.cos(t*1.22);
  if(!fixed)held={yaw,pitch};
  const blink=clamp(Math.abs(t%3.8-3.55)/.105,.07,1);
  Object.assign(f,{...held,t,drop:weights[0],hare:weights[1],ray:weights[2],blink,
    bob:Math.sin(t*2.03)*.043,mood:clamp((smile-time)/330,0,1),low});
  renderer.draw(f);
  if($("render").textContent!==renderer.kind)$("render").textContent=renderer.kind;
  $("stage").dataset.frame=String(++frames);
}
function nextFrame(time){
  animation=0;
  if(!canDraw())return;
  draw(time);
  if(low || reduced)drawTimer=setTimeout(()=>{
    drawTimer=0;if(canDraw())animation=requestAnimationFrame(nextFrame);
  },low?54:68);
  else animation=requestAnimationFrame(nextFrame);
}
function startSimulation(){
  if(!simulation && !busy && canSimulate())
    simulation=setTimeout(update,Math.max(0,nextStep-now()));
}
async function update(){
  simulation=0;
  if(!canSimulate()||busy)return;
  busy=true;
  nextStep=Math.max(nextStep+period,now()+period*.35);
  try{
    const sample=await model.advance(drive);
    if(dying||restart)return;
    prior=last||sample;last=sample;changed=now();
    $("z").textContent=(sample.z>=0?"+":"")+sample.z.toFixed(4);
    $("radius").textContent=sample.radius.toFixed(4);
    $("level").value=sample.radius;
    $("angle").textContent=sample.theta.toFixed(3)+" rad";
    $("compute").textContent="WASM "+(sample.backend==="simd"?"SIMD":"标量")+" · FP64";
    $("ticks").textContent=sample.step;$("ms").textContent=sample.elapsedMs.toFixed(2);
    if(!canDraw()&&visible)draw(now(),true);
    if(reduced && sample.step===1){paused=true;schedule();}
  }catch(e){
    if(!dying && e.code!=="CANCELLED" && !restart)fail(e);
  }finally{
    busy=false;
    if(restart&&!dying)reset();
    else if(canSimulate())startSimulation();
    else if(!dying)app.pause();
  }
}
function schedule(){
  label();
  clearTimeout(simulation);simulation=0;
  cancelAnimationFrame(animation);animation=0;
  clearTimeout(drawTimer);drawTimer=0;
  if(!ready || dying)return;
  if(canDraw()){
    lastPaint=0;animation=requestAnimationFrame(nextFrame);
  }else if(visible)draw(now(),true);
  if(canSimulate()){
    app.resume();nextStep=now();startSimulation();
  }else if(!busy)app.pause();
}
function activity(){
  clearTimeout(wakeTimer);
  if(dying)return;
  if(asleep){asleep=false;schedule();}
  if(visible&&!paused)wakeTimer=setTimeout(()=>{asleep=true;schedule();},45000);
}
function reset(){
  if(!ready)return;
  if(busy){restart=true;return;}
  restart=false;model.reset();last=prior=null;visualTime=0;
  azimuth=-.12;elevation=.107;fixed=frozen=paused=asleep=false;
  $("problem").hidden=true;activity();schedule();
}
function choose(index){
  form=index;smile=now()+730;
  $("shape").textContent=modes[index][0];$("english").textContent=modes[index][1].toUpperCase();
  $("index").textContent="0"+(index+1)+" / 03";
  document.body.dataset.form=String(index);
  for(const button of $("forms").children)button.setAttribute("aria-pressed",String(+button.dataset.form===index));
  activity();if(!canDraw())draw(now(),true);
}
function shift(dx,dy){
  if(fixed)return;
  azimuth=clamp(azimuth+dx*.009,-1.16,1.16);
  elevation=clamp(elevation-dy*.006,-.45,.5);
  if(!canDraw())draw(now(),true);
}
for(const button of $("forms").children)button.onclick=()=>choose(+button.dataset.form);
for(const name of ["pause","freeze","lock","low"]){
  $(name).onclick=()=>{
    if(name==="pause")paused=!paused;
    if(name==="freeze")frozen=!frozen;
    if(name==="lock")fixed=!fixed;
    if(name==="low")low=!low;
    activity();
    if(name==="low"||name==="lock"){label();if(!canDraw())draw(now(),true);}
    else schedule();
  };
}
$("reset").onclick=reset;
$("drive").oninput=()=>{
  drive=Number($("drive").value)/100;activity();
  if(paused||frozen)$("angle").textContent="待运行";
};
const stage=$("stage");
stage.addEventListener("pointerdown",e=>{
  if(!e.isPrimary||e.button!==0||e.target===$("wake"))return;
  activity();stage.setPointerCapture(e.pointerId);pan={x:e.clientX,y:e.clientY,d:0};
});
stage.addEventListener("pointermove",e=>{
  if(!pan||!e.isPrimary)return;
  const x=e.clientX-pan.x,y=e.clientY-pan.y;pan.d+=Math.abs(x)+Math.abs(y);
  pan.x=e.clientX;pan.y=e.clientY;shift(x,y);activity();
});
stage.addEventListener("pointerup",e=>{
  if(pan&&e.isPrimary&&pan.d<7)choose((form+1)%3);pan=null;
});
stage.addEventListener("pointercancel",()=>{pan=null;});
stage.addEventListener("keydown",e=>{
  if(e.target!==stage)return;
  if(e.key==="Enter"||e.key===" ")choose((form+1)%3);
  else if(e.key==="ArrowLeft")shift(-15,0);
  else if(e.key==="ArrowRight")shift(15,0);
  else return;
  e.preventDefault();activity();
});
$("wake").onclick=activity;
document.addEventListener("visibilitychange",()=>{
  visible=!document.hidden;
  if(visible)activity();else clearTimeout(wakeTimer);
  schedule();
});
window.addEventListener("resize",()=>{if(visible&&!canDraw())draw(now(),true);});
window.addEventListener("pagehide",e=>{
  visible=false;clearTimeout(wakeTimer);schedule();
  if(e.persisted)return;
  dying=true;renderer?.dispose();app?.dispose();
});
window.addEventListener("pageshow",e=>{if(e.persisted){visible=!document.hidden;activity();schedule();}});
try{
  renderer=createRenderer($("mote"),query.has("canvas"));
  app=await createAether({budget:32*1048576,simd:!baseline,webgpu:false,threads:false,backend:baseline?"scalar":"auto"});
  if(dying)await app.dispose();
  else {
    model=createMotion(app,decodeKernel);
    held={yaw:azimuth,pitch:elevation};
    ready=true;$("pause").disabled=false;activity();schedule();
  }
}catch(e){fail(e);}
