// Projection and labels only. No gate execution, amplitude math or sampling.
const $=id=>document.getElementById(id);
function node(tag,attrs={},parent,text){
  const n=document.createElementNS("http://www.w3.org/2000/svg",tag);
  for(const [k,v] of Object.entries(attrs))n.setAttribute(k,v);
  if(text!==undefined)n.textContent=text;
  parent.append(n);return n;
}
const fmt=n=>Math.abs(n)<.00005?"0.0000":n.toFixed(4);
function line(parent,x,y,u,v,stroke,attrs={}){
  return node("line",{x1:x,y1:y,x2:u,y2:v,stroke,...attrs},parent);
}
function text(parent,x,y,value,fill="#475980",anchor="middle"){
  return node("text",{x,y,fill,"text-anchor":anchor,"dominant-baseline":"middle"},parent,value);
}
export function sphere(state,axis=0){
  const s=$("sphere"),r=103,cx=170,cy=138;
  s.replaceChildren();$("axis").textContent="q"+axis+" · 约化态";
  for(const k of ["x","y","z"])$(k).textContent=state?fmt(state[k]):"—";
  $("purity").textContent=state?"纯度 "+fmt(state.purity):"无振幅读出";
  if(!state){text(s,cx,cy-6,"此任务没有完整状态");return;}
  const project=(x,y,z)=>[cx+r*(.829*x-.559*y),cy+r*(.199*x+.295*y-.934*z)];
  const defs=node("defs",{},s);
  const glow=node("radialGradient",{id:"depth",cx:".33",cy:".27",r:".82"},defs);
  for(const [offset,color,a] of [[0,"#9de2ff",.25],[.75,"#527ee5",.14],[.97,"#68abe8",.26],[1,"#a7d8ff",.34]])
    node("stop",{offset,"stop-color":color,"stop-opacity":a},glow);
  const flare=node("radialGradient",{id:"halo"},defs);
  for(const [offset,a] of [[0,1],[.4,.24],[1,0]])
    node("stop",{offset,"stop-color":"#7bf7ed","stop-opacity":a},flare);
  node("circle",{cx,cy,r,fill:"url(#depth)",stroke:"#83ade3","stroke-width":1.1},s);
  const curve=(fn,a,width=1)=>{
    const points=[];
    for(let i=0;i<=100;i++)points.push(project(...fn(i*Math.PI/50)).join(","));
    node("polyline",{points:points.join(" "),fill:"none",stroke:"#9cc7ff","stroke-width":width,opacity:a},s);
  };
  for(let i=-3;i<=3;i++){
    const phi=i*Math.PI/8;
    curve(t=>[Math.cos(phi)*Math.cos(t),Math.cos(phi)*Math.sin(t),Math.sin(phi)],i===0 ? .67 : .24,i===0?1.4:1);
  }
  for(let i=0;i<8;i++){
    const phi=i*Math.PI/8;
    curve(t=>[Math.cos(t)*Math.cos(phi),Math.cos(t)*Math.sin(phi),Math.sin(t)],.22);
  }
  for(const [x,y,z,tag] of [[1,0,0,"X"],[0,1,0,"Y"],[0,0,1,"|0⟩"]]){
    const a=project(-1.1*x,-1.1*y,-1.14*z),b=project(1.22*x,1.22*y,1.18*z);
    line(s,...a,...b,"#cce2ff",{"stroke-dasharray":"3 4",opacity:.62});
    text(s,b[0]+x*14-y*12,b[1]-z*10,tag);
  }
  text(s,cx,264,"|1⟩");
  const {x,y,z}=state,[u,v]=project(x,y,z),[q,w]=project(x,y,0);
  line(s,cx,cy,q,w,"#66cfd1",{"stroke-dasharray":"4 4"});
  line(s,q,w,u,v,"#66cfd1",{"stroke-dasharray":"4 4"});
  node("circle",{cx,cy,r:2.5,fill:"#e8efff"},s);
  line(s,cx,cy,u,v,"#80f5df",{"stroke-width":3.4,"stroke-linecap":"round"});
  node("circle",{cx:u,cy:v,r:22,fill:"url(#halo)"},s);
  node("circle",{cx:u,cy:v,r:5.5,fill:"#92fff0",stroke:"white","stroke-width":1.5},s);
}
export function wires(task){
  const s=$("wires"),{qubits:n,gates}=task.program;
  const w=86+Math.max(5,gates.length)*59,h=36*n+12;
  s.replaceChildren();s.setAttribute("width",w);s.setAttribute("height",h);
  const y=q=>23+q*36;
  $("size").textContent=n+" 量子位 · "+gates.length+" 门 · "+task.batch+" 组";
  for(let i=0;i<n;i++){
    text(s,15,y(i),"q"+i);
    line(s,38,y(i),w-6,y(i),"#b6c3df");
  }
  gates.forEach((g,i)=>{
    const a=g.q[0],b=g.q[1],x=73+i*59;
    const group=node("g",{},s);
    node("title",{},group,JSON.stringify(g));
    if(b!==undefined){
      line(group,x,y(a),x,y(b),"#3559c9",{"stroke-width":2});
      for(const wire of [a,b]){
        if(g.op==="swap"){
          for(const k of [-1,1])line(group,x-7,y(wire)-k*7,x+7,y(wire)+k*7,"#3559c9",{"stroke-width":2});
        }else if(wire===b && g.op==="cx"){
          node("circle",{cx:x,cy:y(b),r:11,fill:"#ffffff",stroke:"#3559c9","stroke-width":2},group);
          for(const k of [0,1])line(group,x-10*k,y(b)-10*(1-k),x+10*k,y(b)+10*(1-k),"#3559c9",{"stroke-width":1.8});
        }else node("circle",{cx:x,cy:y(wire),r:5.5,fill:"#3559c9"},group);
      }
    }else{
      const angle=g.angle!==undefined;
      node("rect",{x:x-21,y:y(a)-14,width:42,height:28,rx:7,fill:angle?"#e1e8ff":"#e0f4f0"},group);
      text(group,x,y(a),g.op.toUpperCase(),angle?"#2746b6":"#087564");
    }
    if(g.when)text(group,x,y(a)+20,"c"+g.when[0]+"="+g.when[1]);
  });
}
export function histogram(values,shots,kind){
  const dest=$("bars");
  dest.replaceChildren();
  const density=kind==="density",readout=kind==="restored";
  $("histTitle").textContent=density?"密度矩阵对角元":readout?"非破坏性读出":"采样分布";
  $("shotCount").textContent=density||readout?"":shots.toLocaleString("zh-CN")+" 次";
  const bits=Math.max(1,Math.round(Math.log2(values.length)));
  const displayed=values.length<=8?values.map((v,i)=>[i,v]):
    values.map((v,i)=>[i,v]).sort((a,b)=>b[1]-a[1]).slice(0,8);
  for(const [i,n] of displayed){
    const line=document.createElement("div");line.className="bar";
    const label=document.createElement("span");label.textContent="|"+i.toString(2).padStart(bits,"0")+"⟩";
    line.append(label);
    const bar=node("svg",{"aria-hidden":"true",viewBox:"0 0 100 10",preserveAspectRatio:"none"},line);
    node("rect",{width:100*(density||readout?n:n/shots),height:10,fill:i%2?"#4064db":"#31aa9c",rx:1.8},bar);
    const number=document.createElement("b");
    number.textContent=density||readout?fmt(n):String(n);
    line.append(number);dest.append(line);
  }
  $("statNote").textContent=values.length>8?"显示最高的 8 项，共 "+values.length+" 项。":
    readout?"已恢复完整状态。本次读出不消耗随机数。":
    density?"精确概率，无随机采样。":"计数来自固定种子的抽样，允许统计波动。";
}
export function correlation(state,task){
  const el=$("correlation");el.replaceChildren();
  const n=task.program.qubits,other=task.axis===n-1?0:n-1;
  if(!state||n===1){
    el.textContent=task.batch>1?"展示第 1 组结果":"";
    return;
  }
  const label=document.createElement("span");
  label.textContent=(task.batch>1?"第 1 组 · ":"")+"联合概率 q"+task.axis+" q"+other;
  el.append(label);
  state.joint.forEach((v,i)=>{
    const p=document.createElement("b");
    p.textContent=i.toString(2).padStart(2,"0")+"  "+(v*100).toFixed(2)+"%";
    el.append(p);
  });
}
