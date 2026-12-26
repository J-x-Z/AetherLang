import {createAether} from "./aether.js";
import {points,mlp,hybrid} from "./models.mjs";

const el=id=>document.getElementById(id);
const decode=encoded=>Uint8Array.from(atob(encoded),c=>c.charCodeAt(0));
const base=decode(mlp),publicModel=decode(hybrid);
const initial={x:0.37,y:-0.25,shots:256,flip:0,measurement:0};
const plot=el("scatter"),circuit=el("gates");
let model=publicModel,app,revision=0,fileId=0,seed=11,busy=false,disposed=false;
const ink="#213953",green="#11735f",muted="#536a78",line="#dfe4e5";
const attr=(node,values)=>{for(const [key,v] of Object.entries(values))node.setAttribute(key,v);return node;};
function draw(parent,name,values,label){
  const node=document.createElementNS("http://www.w3.org/2000/svg",name);
  attr(node,values);
  if(label!==undefined)node.textContent=label;
  parent.append(node);
  return node;
}
const px=x=>264+x*132,py=y=>165-y*125;
for(let x=-1.5;x<=1.5;x+=.5){
  draw(plot,"line",{x1:px(x),x2:px(x),y1:15,y2:315,stroke:x===0?"#a8b7bf":line});
  draw(plot,"text",{x:px(x),y:337,"text-anchor":"middle",fill:muted},x);
}
for(let y=-1;y<=1;y+=.5){
  draw(plot,"line",{x1:26,x2:502,y1:py(y),y2:py(y),stroke:y===0?"#a8b7bf":line});
  draw(plot,"text",{x:19,y:py(y)+5,"text-anchor":"end",fill:muted},y);
}
for(const [label,x,y] of points)draw(plot,"circle",{cx:px(x),cy:py(y),r:4.8,fill:label?"#df6b39":"#4e70b9",stroke:"white","stroke-width":1,opacity:.86});
const cursor=draw(plot,"g",{});
draw(cursor,"circle",{r:13,fill:"white",stroke:ink,"fill-opacity":.86,"stroke-width":2});
draw(cursor,"path",{d:"M-20 0H20M0 -20V20",stroke:ink,"stroke-width":1.75});
draw(cursor,"circle",{r:4,fill:green});
function position(e){
  const {x,y}=new DOMPoint(e.clientX,e.clientY).matrixTransform(plot.getScreenCTM().inverse());
  el("x").value=((x-264)/132).toFixed(2);el("y").value=((165-y)/125).toFixed(2);
  schedule();
}
plot.onpointerdown=e=>{if(e.isPrimary){plot.setPointerCapture(e.pointerId);position(e);}};
plot.onpointermove=e=>{if(plot.hasPointerCapture(e.pointerId))position(e);};

const gateText=[],cells=[];
const ypos=i=>63+i*51;
const caption=(x,y,text)=>draw(circuit,"text",{x,y,fill:muted,"text-anchor":"middle"},text);
for(const [x,name] of [[98,"RY · 编码"],[309,"RY · 第一层"],[520,"RY · 第二层"]])caption(x,21,name);
for(let i=0;i<4;i++){
  const y=ypos(i);
  caption(19,y+5,"q"+i);
  draw(circuit,"line",{x1:40,x2:603,y1:y,y2:y,stroke:"#8e9eaa","stroke-width":1.6});
  caption(613,y+5,"Z");
  const row=document.createElement("tr");
  el("obs").append(row);
  for(let j=0;j<3;j++){
    const c=document.createElement("td");row.append(c);
    if(j===0)c.textContent="q"+i;else cells.push(c);
  }
}
for(let layer=0;layer<3;layer++){
  for(let i=0;i<4;i++){
    const x=98+211*layer,y=ypos(i);
    draw(circuit,"rect",{x:x-47,y:y-17,width:94,height:34,rx:6,
      fill:layer===0?"#edf1fa":"#e5f3ed",stroke:layer===0?"#a2b5d7":"#87bda9"});
    gateText.push(draw(circuit,"text",{x,y:y+5,"text-anchor":"middle",fill:layer===0?ink:green}));
  }
  if(layer<2)for(let i=0;i<3;i++){
    const x=171+layer*211+i*34,y=ypos(layer?3-i:i),z=ypos(layer?2-i:i+1);
    draw(circuit,"path",{d:"M"+x+" "+y+"V"+z,stroke:green,"stroke-width":2});
    draw(circuit,"circle",{cx:x,cy:y,r:5.5,fill:green});
    draw(circuit,"circle",{cx:x,cy:z,r:10,fill:"white",stroke:green,"stroke-width":2});
    draw(circuit,"path",{d:"M"+(x-6)+" "+z+"h12m-6 -6v12",stroke:green,"stroke-width":2});
  }
}

function hideResults(){
  delete el("results").dataset.values;
  for(const id of ["mlp","ideal","sampled"]){el(id).textContent="—";el(id+"bar").style.width="0";}
  for(const id of ["draws","error","latency","cost"])el(id).textContent="—";
  for(const node of [...cells,...gateText])node.textContent="—";
}
function render(output,metrics){
  const v=new Float64Array(output.buffer,output.byteOffset,30);
  const joint=el("measurement").value==="2";
  if(!v.every(Number.isFinite)||v[4]!==(joint?1:4)*(+el("shots").value))throw new Error("invalid reply");
  for(const [i,id] of ["mlp","ideal","sampled"].entries()){
    el(id).textContent=(100*v[i]).toFixed(2)+"%";
    el(id+"bar").style.width=(100*v[i])+"%";
  }
  el("error").textContent=(v[3]*100).toFixed(2)+" 个百分点";
  el("draws").textContent=String(v[4]);
  el("unit").textContent=joint?"四位比特串":"单比特样本";
  el("explain").textContent=joint?"每次同时测量四个比特，保留同次读出之间的相关性。":"四个 Z 分别独立采样，无法保留比特间的相关性。";
  el("latency").textContent=metrics.totalMs.toFixed(2)+" ms";
  el("cost").textContent="本次模拟 "+v[5]+" 次线路，种子 "+seed+"。";
  gateText.forEach((node,i)=>node.textContent=v[16+i].toFixed(3));
  cells.forEach((node,i)=>node.textContent=v[8+(i%2)*4+Math.floor(i/2)].toFixed(4));
  el("backend").textContent="WASM "+(metrics.selected==="simd"?"SIMD":"标量")+" · FP64";
  el("source").textContent=model===publicModel?"公开权重":"本机测试权重";
  el("problem").hidden=true;
  // Expose observable results for accessibility and replay, never model bytes.
  el("results").dataset.values=JSON.stringify(Array.from(v.slice(0,16)));
}
function fail(message){
  hideResults();el("problem").textContent=message;el("problem").hidden=false;
}
function schedule(){
  const x=+el("x").value,y=+el("y").value;
  el("xval").textContent=x.toFixed(2);el("yval").textContent=y.toFixed(2);
  el("noise").textContent=el("flip").value+"%";
  attr(cursor,{transform:"translate("+px(x)+" "+py(y)+")"});
  revision++;
  if(!busy&&app&&model&&!disposed)void compute();
}
async function compute(){
  busy=true;
  try {
    while(!disposed&&model){
      const at=revision;
      const input=new Uint8Array(48+base.length+model.length);
      new Float64Array(input.buffer,0,5).set([+el("x").value,+el("y").value,+el("shots").value,+el("flip").value/100,seed]);
      new Uint32Array(input.buffer,40,2).set([base.length,model.length]);
      input.set(base,48);input.set(model,48+base.length);
      try{
        const {output,metrics}=await app.call(input,{op:+el("measurement").value,capacity:240});
        if(at===revision&&!disposed)render(output,metrics);
      }catch{
        if(at===revision&&!disposed){
          const local=model!==publicModel;
          if(local)forget();
          fail(local?"测试模型格式不兼容，已停止计算。":"运行失败，请重置后重试。");
        }
      }finally{if(input.byteLength)input.fill(0);}
      if(at===revision)break;
    }
  }finally{busy=false;}
}
function forget(){
  if(model&&model!==publicModel)model.fill(0);
  model=null;el("source").textContent="已停用";
}
function reset(){
  fileId++;forget();model=publicModel;seed=11;
  for(const [k,v] of Object.entries(initial))el(k).value=v;
  el("open").reset();el("unlock").disabled=!canOpen;el("source").textContent="公开权重";
  el("local").textContent=canOpen?"":"当前环境没有 Web Crypto，无法加载本机加密模型。";
  schedule();
}
const canOpen=Boolean(globalThis.crypto?.subtle);
el("open").onsubmit=async e=>{
  e.preventDefault();
  const token=++fileId;revision++;forget();hideResults();el("unlock").disabled=true;
  const [keyFile,ivFile,cipher]=["keyFile","ivFile","cipherFile"].map(id=>el(id).files[0]);
  el("open").reset();el("local").textContent="正在认证…";
  let raw,clear;
  try{
    if(!canOpen||keyFile?.size!==32||ivFile?.size!==12||!cipher||cipher.size<112||cipher.size>8208)throw new Error();
    raw=new Uint8Array(await keyFile.arrayBuffer());
    const key=await crypto.subtle.importKey("raw",raw,"AES-GCM",false,["decrypt"]);
    raw.fill(0);
    const iv=await ivFile.arrayBuffer();
    clear=new Uint8Array(await crypto.subtle.decrypt({name:"AES-GCM",iv,tagLength:128},key,await cipher.arrayBuffer()));
    if(token!==fileId||disposed)return;
    model=clear;clear=null;
    el("local").textContent="AES-GCM 已认证。仅限本机实验，未验发布者签名。";
    schedule();
  }catch{
    if(token===fileId&&!disposed){
      el("local").textContent="未加载。请核对三个测试文件。";
      fail("认证未完成，未交付模型。重置可恢复公开权重。");
    }
  }finally{
    raw?.fill(0);clear?.fill(0);
    if(token===fileId)el("unlock").disabled=!canOpen;
  }
};
for(const k of Object.keys(initial))el(k).oninput=schedule;
el("reroll").onclick=()=>{seed=seed===4294967295?1:seed+1;schedule();};
el("reset").onclick=reset;
addEventListener("pagehide",()=>{
  fileId++;revision++;disposed=true;forget();hideResults();void app?.dispose();
});
addEventListener("pageshow",e=>{if(e.persisted)location.reload();});
reset();
try{
  app=await createAether({simd:false,backend:"scalar",budget:16*1048576,webgpu:false});
  if(disposed)await app.dispose();else schedule();
}catch{
  el("backend").textContent="不可用";fail("此环境无法启动离线 WebAssembly Worker。");
}
