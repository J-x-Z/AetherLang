const {serve,host,matrix}=require("./harness.cjs");
(async()=>{
  const server=await serve(process.argv[2]);
  try{
    await matrix(async browser=>{
      const h=await host(browser,server.origin);
      await h.page.goto(server.origin+"/_empty");
      await h.page.evaluate(async()=>{
        const {createAether}=await import("./aether.js");
        const check=(v,label)=>{if(!v)throw Error(label);};
        const rejected=async(fn,expected)=>{
          try{await fn();}catch(e){if(e.code===expected)return;throw e;}
          throw Error("expected "+expected);
        };
        await rejected(()=>createAether({simd:false}),"CAPABILITY");
        await rejected(()=>createAether({worker:false}),"NO_WORKER");
        const input=Uint8Array.of(7,0,255),events=[];
        const host={clock:{step:.25},files:[input],random:true};
        for(const key of ["log","write","request","present"])
          host[key]=(data,id)=>events.push([key,id,data]);
        const app=await createAether({host,seed:19});
        input.fill(50);
        const text="量子 Δ";
        const q=app.call(text,{tick:6});
        const r=await q;
        check(new Float64Array(r.output.buffer)[0]===1.5,"clock");
        const h=new Uint32Array(r.output.buffer);
        check(h[2]===((Math.imul(19,1664525)+1013904223)>>>0)&&h[3]===3,"rng");
        check(events.map(e=>e[0]).join()==="log,write,request,present"&&events.every(e=>e[1]===q.id),"ordered events");
        check(events[0][2]===text&&events[1][2].join()==="7,0,255"&&
              new TextDecoder().decode(events[2][2])===text&&events[3][2].join()==="7,0,255","owned data");
        await rejected(()=>app.call(text,{op:1}),"UNSUPPORTED");
        const discarded=app.call(text);
        check(app.cancel(discarded.id),"cancel");
        await rejected(()=>discarded,"CANCELLED");
        check(events.length===4,"failed or cancelled work exposed effects");
        await rejected(()=>app.call(Uint8Array.of(255)),"TRAP");
        check(events.length===4,"invalid utf8 escaped");
        const next=await app.call(text,{tick:6});
        check(next.output.join()===r.output.join()&&events.length===8,"fresh heap and deterministic event replay");
        await app.dispose();
        let invoked=0;
        const broken=await createAether({host:{...host,write(){invoked++;throw Error("rejected write");}}});
        const pending=broken.call(text);
        await pending.then(()=>{throw Error("callback failure not reported");},e=>{
          check(e.code==="HOST_EFFECT" && e.details?.committed && e.details.ticket===pending.id &&
            e.details.delivered===1 && e.details.event==="write","effect error lost commit status");
        });
        check(invoked===1 && events.length===9 && broken.diagnostics().completed===1,"callback replay");
        await broken.dispose();
      });
      await h.finish();
    });
  }finally{server.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
