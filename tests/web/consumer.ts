// Compile against the packaged declarations, not the source tree.
import {createAether, type Task, type Observation} from "./aether.js";

export async function continueExperiment(manifest:URL) {
  const app=await createAether({manifest,backend:"auto",threads:2});
  const task:Task={version:1,requires:"state",precision:64,seed:42,axis:0,shots:128,batch:1,
    budget:32*1048576,work:100000,output:"checkpoint",
    program:{qubits:2,gates:[{op:"h",q:[0]},{op:"cx",q:[0,1]}]}};
  try{
    const ticket=app.step(task);
    const handle:number=ticket.id;
    const row:Observation|undefined=(await ticket).rows?.[0];
    const avs=app.snapshot();
    app.pause();
    app.resume();
    await app.restore(avs,task);
    const {rows}=await app.observe(avs,task);
    return {handle,probability:row?.p1,purity:rows[0].purity,backend:app.diagnostics().last?.selected};
  }finally{await app.dispose();}
}
