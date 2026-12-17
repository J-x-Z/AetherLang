import {createAether} from "./aether.js";

const $=id=>document.getElementById(id);
const graph=$("graph"),fields=[],markers=[];
const baseline=new URLSearchParams(location.search).has("baseline");
const presets={noise:[-3.1,-1.1,1.8,1.7,4.6],exact:[-4.5,-2.5,-.5,1.5,3.5],down:[4.2,1.8,1,-2.1,-3.8]};
const px=x=>337+122*x,py=y=>189-21*y;
function attr(el,map){for(const [name,value] of Object.entries(map))el.setAttribute(name,value);return el;}
function svg(kind,map={},parent=graph){
  const el=document.createElementNS("http://www.w3.org/2000/svg",kind);
  parent.append(el);return attr(el,map);
}
function segment(x1,y1,x2,y2,color,size=1){
  return svg("line",{x1,y1,x2,y2,stroke:color,"stroke-width":size});
}
function axis(x,y,text,anchor="middle"){
  svg("text",{x,y,"text-anchor":anchor}).textContent=text;
}
svg("rect",{x:54,y:21,width:566,height:336,fill:"#f8f9f5",rx:9});
const clip=svg("clipPath",{id:"frame"},svg("defs"));
svg("rect",{x:54,y:21,width:566,height:336},clip);
for(let y=-8;y<=8;y+=2){
  segment(54,py(y),620,py(y),y===0?"#a3b5a9":"#dce4dc");
  axis(39,py(y)+5,String(y),"end");
}
for(let x=-2;x<=2;x++){
  segment(px(x),21,px(x),357,x===0?"#c1cfc0":"#e1e7e0");
  axis(px(x),382,String(x));
}
axis(624,382,"x");axis(32,3,"y");
const fit=attr(segment(54,189,620,189,"#107464",4),{"clip-path":"url(#frame)"});
let app,drag=null,active=false,pending=false,generation=0,disposed=false;
function showError(e){
  $("problem").textContent=e.message;$("problem").hidden=false;
}
function validInputs(){
  const ys=fields.map(f=>{
    const value=Number(f.value);
    const ok=f.value.trim()!=="" && Number.isFinite(value) && Math.abs(value)<=8;
    f.setAttribute("aria-invalid",String(!ok));return ok?value:NaN;
  });
  if(ys.some(v=>!Number.isFinite(v)))throw Error("请输入 −8 到 8 之间的样本值。");
  return ys;
}
function refresh(){
  generation++;pending=true;$("stepCount").value=$("steps").value;
  if(!active&&app)calculate();
}
function select(id){
  for(const name of Object.keys(presets))$(name).setAttribute("aria-pressed",String(id===name));
  if(id)fields.forEach((f,i)=>f.value=presets[id][i]);
  refresh();
}
for(let i=0;i<5;i++){
  const x=i-2,mid=px(x);
  const residual=attr(segment(mid,189,mid,189,"#de865b",2),{"stroke-dasharray":"5 5","clip-path":"url(#frame)"});
  const marker=svg("g",{class:"point",tabindex:0,role:"slider","aria-label":"x 为 "+x+" 时的观测值",
    "aria-valuemin":-8,"aria-valuemax":8,"aria-orientation":"vertical","data-point":i});
  svg("circle",{r:28,fill:"transparent",class:"hit"},marker);
  svg("circle",{r:10,fill:"#ed7138",stroke:"#fffefa","stroke-width":3},marker);
  const label=document.createElement("label");
  label.textContent="x = "+x;
  const field=document.createElement("input");
  attr(field,{id:"y"+i,inputmode:"decimal",maxlength:8,"aria-label":"y("+x+")",autocomplete:"off"});
  field.addEventListener("input",()=>select(null));
  label.append(field);$("numbers").append(label);
  const change=y=>{field.value=String(Math.max(-8,Math.min(8,Math.round(y*10)/10)));select(null);};
  marker.addEventListener("pointerdown",e=>{
    if(!e.isPrimary)return;
    drag={id:e.pointerId,change};marker.setPointerCapture(e.pointerId);e.preventDefault();
  });
  marker.addEventListener("keydown",e=>{
    if(e.key==="ArrowUp"||e.key==="ArrowDown"){
      change((Number(field.value)||0)+(e.key==="ArrowUp" ? .1 : -.1));e.preventDefault();
    }
  });
  markers.push({marker,residual,mid});fields.push(field);
}
graph.addEventListener("pointermove",e=>{
  if(drag?.id!==e.pointerId)return;
  const p=new DOMPoint(e.clientX,e.clientY).matrixTransform(graph.getScreenCTM().inverse());
  drag.change((189-p.y)/21);
});
for(const name of ["pointerup","pointercancel","lostpointercapture"])graph.addEventListener(name,()=>{drag=null;});
function display(ys,out,ms){
  const [w,b,mse,steps]=new Float64Array(out.buffer,out.byteOffset,4);
  if(![w,b,mse].every(Number.isFinite)||steps!==+$("steps").value)throw Error("结果校验失败。");
  attr(fit,{y1:py(b-w*283/122),y2:py(b+w*283/122)});
  markers.forEach(({marker,residual,mid},i)=>{
    const y=py(ys[i]);attr(marker,{transform:"translate("+mid+" "+y+")","aria-valuenow":ys[i]});
    attr(residual,{y1:y,y2:py(b+w*(i-2))});
  });
  $("slope").textContent=w.toFixed(5);$("bias").textContent=b.toFixed(5);
  $("error").textContent=mse>0&&mse<.00001?mse.toExponential(3):mse.toFixed(5);
  $("equation").textContent="y = "+w.toFixed(3)+"x "+(b<0?"− ":"+ ")+Math.abs(b).toFixed(3);
  $("timing").textContent=ms.toFixed(2)+" ms";
  $("problem").hidden=true;
}
async function calculate(){
  if(active||!app)return;
  active=true;
  while(pending&&!disposed){
    const seq=generation;pending=false;
    try{
      const ys=validInputs();
      const result=await app.call(Float64Array.of(...ys,+$("steps").value),{capacity:32});
      if(seq!==generation)continue;
      display(ys,result.output,result.metrics.totalMs);
      $("engine").textContent="WASM "+(result.metrics.selected==="simd"?"SIMD":"标量")+" · FP64";
    }catch(e){if(!disposed&&seq===generation)showError(e);}
  }
  active=false;
}
for(const name of Object.keys(presets))$(name).onclick=()=>select(name);
$("steps").oninput=refresh;
$("reset").onclick=()=>{$("steps").value="12";select("noise");};
$("reset").click();
addEventListener("pagehide",e=>{if(!e.persisted){disposed=true;app?.dispose();}});
try{
  app=await createAether({simd:!baseline,backend:baseline?"scalar":"auto",budget:16*1048576,webgpu:false});
  if(disposed)await app.dispose();else await calculate();
}catch(e){showError(e);}
