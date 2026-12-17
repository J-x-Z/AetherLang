import {createAether} from "./aether.js";
const $=id=>document.getElementById(id);
try {
  const app=await createAether();
  $("run").disabled=false;
  $("result").textContent="Ready";
  $("run").onclick=async()=>{
    try {
      const r=await app.call($("input").value);
      $("result").textContent=app.manifest.entry==="main"?"Exit code "+new DataView(r.output.buffer).getInt32(0,true):
        r.output.slice(0,512).join(" ")+" ("+r.output.length+" bytes)";
    } catch(e){$("result").textContent=e.message;}
  };
} catch(e){$("result").textContent=e.message;}
