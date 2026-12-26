import {createAether} from "./aether.js";

const el = id => document.getElementById(id);
const show = (id, value) => { el(id).textContent = value; };
const fmt = n => n.toLocaleString("en-US");
const percent = p => p > 0 && p < 0.0001 ? "<0.01%" :
  p < 1 && p > 0.9999 ? ">99.99%" : (p*100).toFixed(2) + "%";
const ratio = (n,d) => d ? percent(n/d) : "缺测";
const interval = r => r[13] < 0 ? "缺测" : percent(r[14]) + " – " + percent(r[15]);
const width = 18;
const presets = {ideal:[0,0], xOnly:[12,0], both:[4,12]};
let active = null, revision = 0, session = 0, running = false, pending = false;
let chart = null, enabled = false;

function phase(value, message="") {
  const ready = value === "ready";
  document.body.dataset.phase = value;
  el("lab").hidden = value === "closed";
  el("closed").hidden = value !== "closed";
  el("status").hidden = ready;
  show("status", message);
  for (const id of ["measurements","process","detail"]) el(id).hidden = !ready;
  if (!ready) chart = null;
}

function plot(rows) {
  const svg = el("graph");
  const w = svg.clientWidth, h = svg.clientHeight;
  if (!w || !h) return;
  svg.setAttribute("viewBox", "0 0 " + w + " " + h);
  svg.replaceChildren();
  const make = (name, attrs, parent=svg) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", name);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    parent.append(node);
    return node;
  };
  const line = (x1,y1,x2,y2,stroke,style={},g=svg) => make("line",{x1,y1,x2,y2,stroke,...style},g);
  const text = (x,y,value,anchor="middle") => { make("text",{x,y,"text-anchor":anchor}).textContent=value; };
  const [total,...rounds] = rows;
  const valid = rounds.filter(r => r[13] >= 0);
  const left=41, right=w-9, top=12, bottom=h-27;
  const highest = Math.max(total[16], ...valid.map(r=>r[15]));
  const lowest = Math.min(total[16], ...valid.map(r=>r[14]));
  const span = Math.max(.01, highest-lowest);
  const step = [.005,.01,.02,.025,.05,.1,.2,.25].find(s => 4*s >= span) || .25;
  const low = Math.max(0, Math.floor((lowest-0.06*span)/step)*step);
  const high = Math.min(1, Math.ceil((highest+0.06*span)/step)*step);
  const y = v => bottom - (bottom-top)*(v-low)/(high-low);
  const dx=(right-left)/rounds.length;
  for(let tick=Math.round(low/step); tick<=Math.round(high/step); tick++){
    const v=tick*step, pos=y(v);
    line(left,pos,right,pos,"#38555b");
    text(left-7,pos+4,+(100*v).toFixed(1)+"%","end");
  }
  line(left,y(total[16]),right,y(total[16]),"#ffd36b",{"stroke-dasharray":"5 4","stroke-width":1.6});
  const every=Math.max(1,Math.ceil(23/dx));
  rounds.forEach((row,i) => {
    const x=left+(i+0.5)*dx;
    if(i%every===0 && (i===0 || dx*(rounds.length-1-i)>=21) || i===rounds.length-1)
      text(x,h-6,String(i+1));
    if (row[13] < 0) { text(x,top+18,"×");return; }
    const color=row[17] ? "#72ebca" : "#ffa07f";
    const g=make("g", {class:"reading"});
    make("title",{},g).textContent="第 "+(i+1)+" 轮 · "+percent(row[13])+" · "+interval(row);
    const p=y(row[13]), start=y(row[14]), end=y(row[15]);
    const d=Math.max(1.8, Math.min(5, dx*.28));
    line(x,start,x,end,color,{"stroke-width":1.65},g);
    for(const edge of [start,end])line(x-d,edge,x+d,edge,color,{"stroke-width":1.65},g);
    if(row[17])make("circle",{cx:x,cy:p,r:d,fill:color},g);
    else make("rect",{x:x-d,y:p-d,width:2*d,height:2*d,fill:color,transform:"rotate(45 "+x+" "+p+")"},g);
  });
  text(left-7,h-6,"轮","end");
}

function display(config, result) {
  const {output,metrics} = result;
  if (metrics.selected !== "scalar" || output.byteLength !== 8*width*(config[1]+1))
    throw Error("模拟器返回了意外的计算后端或数据长度。");
  const data = new Float64Array(output.buffer, output.byteOffset, output.byteLength/8);
  if (!data.every(Number.isFinite)) throw Error("统计结果包含无效数字。");
  const rows = Array.from({length:config[1]+1},(_,i)=>data.slice(i*width,(i+1)*width));
  const [t,...rounds]=rows;
  const matched=t[4]+t[7], sampled=t[9]+t[10], errors=t[11]+t[12];
  const covered=rounds.filter(r=>r[13]>=0).length;
  phase("ready");
  show("engine","WASM 标量 · FP64 · 1 个 Worker · 本地运行");
  show("qber",ratio(errors,sampled));
  show("expected",percent(t[16]));
  show("interval",interval(t));
  show("coverage","覆盖预期的轮次  "+t[17]+" / "+covered + (covered!==rounds.length ? " · 另有缺测" : ""));
  show("cost","本次调用 "+metrics.totalMs.toFixed(2)+" ms");
  show("conclusion","抽查 "+fmt(sampled)+" 个同基结果，发现 "+fmt(errors)+" 个误码。"+
    (sampled===0 ? "本次无法估计误码率。" :
      t[14]<=t[16] && t[16]<=t[15] ? "本次合并区间覆盖了解析预期。" :
      "本次合并区间未覆盖解析预期。试试换一个复现种子。"));
  show("sent",fmt(config[0]*config[1])+" 次");
  show("matched",fmt(matched)+" 同基");
  show("tested",fmt(sampled)+" 次");
  ["z0","z1","xp","xm","zz","zx","xz","xx"].forEach((id,i)=>show(id,fmt(t[i])));
  show("diff",ratio(t[8],t[5]+t[6]));
  for (const [id,i] of [["errZ",9],["errX",10]])
    show(id,fmt(t[i+2])+" / "+fmt(t[i])+" · "+ratio(t[i+2],t[i]));
  const table=el("rows");
  table.replaceChildren();
  rounds.forEach((r,i)=>{
    const tr=table.insertRow();
    for (const value of [i+1,fmt(r[4]+r[7]),fmt(r[9]+r[10]),fmt(r[11]+r[12]),
                         r[13]<0 ? "缺测" : percent(r[13]),interval(r)])
      tr.insertCell().textContent=value;
  });
  chart=rows;
  plot(chart);
}

// Never publish an old result after a newer setting or a new Worker session.
async function calculate() {
  if (running || !active) return;
  running=true;
  try {
    while(active && pending) {
      const id=revision;
      pending=false;
      const seed=el("seed").value;
      const valid=/^[0-9]{1,10}$/.test(seed) && Number(seed)<=4294967295;
      el("seed").setAttribute("aria-invalid",String(!valid));
      if(!valid) {
        phase("invalid","复现种子需要 0 至 4294967295 之间的整数。");
        continue;
      }
      const config=Float64Array.of(+el("pulses").value,+el("rounds").value,
        +el("px").value*100,+el("pz").value*100,+el("sample").value*100,Number(seed));
      try {
        const response=await active.call(config,{capacity:8*width*(1+config[1])});
        if(id===revision)display(config,response);
      } catch(e) {
        if(id===revision)phase("error",e.message);
      }
    }
  } finally {running=false;}
}
function change() {
  for(const name of ["px","pz","sample"]) show(name+"Value",el(name).value+"%");
  for(const [id,[x,z]] of Object.entries(presets))
    el(id).setAttribute("aria-pressed",String(x===+el("px").value && z===+el("pz").value));
  revision++;
  if(active) document.body.dataset.phase="updating";
  pending=true;
  calculate();
}
async function start() {
  const id=++session;
  enabled=true;
  show("power","关闭实验");
  show("engine","正在加载本地模拟器…");
  phase("loading","正在加载本地模拟器…");
  change();
  try {
    const instance=await createAether({backend:"scalar",simd:false,webgpu:false,threads:1,budget:8*1048576});
    if(id!==session) {await instance.dispose();return;}
    active=instance;
    await calculate();
  } catch(e) {
    if(id===session) {show("engine","加载失败");phase("error",e.message);}
  }
}
async function closeExperiment() {
  enabled=false;
  session++;
  revision++;
  pending=false;
  const previous=active;
  active=null;
  phase("closed");
  show("engine","实验已关闭");
  show("power","开启实验");
  if (previous)await previous.dispose();
}

for(const [id,[x,z]] of Object.entries(presets))
  el(id).onclick=()=>{el("px").value=x;el("pz").value=z;change();};
for(const id of ["pulses","rounds","px","pz","sample","seed"])el(id).oninput=change;
el("reset").onclick=()=>{
  el("pulses").value=4096;el("rounds").value=12;
  el("sample").value=25;el("seed").value=731;
  el("both").click();
};
el("power").onclick=()=>enabled ? closeExperiment() : start();
el("still").checked=matchMedia("(prefers-reduced-motion: reduce)").matches;
el("still").onchange=()=>document.body.classList.toggle("still",el("still").checked);
el("still").onchange();
new ResizeObserver(()=>{if(chart)plot(chart);}).observe(el("graph"));
addEventListener("pagehide",e=>{if(!e.persisted)closeExperiment();});
await start();
