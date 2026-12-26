"""Independently replay the first registered seed, including initialization and shuffling."""
import argparse
from pathlib import Path
import gzip
import json
import math
import time
import numpy as np
import torch
from operators import forward
from training import CONFIG,unpack

MASK=(1<<64)-1


class Sequence:
    def __init__(self,x):
        self.x=x or 1

    def unit(self):
        z=self.x
        z^=z>>12
        z^=(z<<25)&MASK
        self.x=z^(z>>27)
        return (((self.x*2685821657736338717)&MASK)>>11)*2**-53

    def permute(self,n):
        order=list(range(n))
        for i in reversed(range(1,n)):
            j=int(self.unit()*(i+1))
            order[i],order[j]=order[j],order[i]
        return order


def init(seed,b):
    rng=Sequence(seed)
    values=[]
    for name,offset,rows,cols,_,scale in b:
        assert len(values)==offset and scale==1
        for _ in range(rows*cols):
            values.append(0 if name.endswith("bias") else (rng.unit()*2-1)*math.sqrt(6/(rows+cols)))
    return torch.tensor(values,dtype=torch.float64)


def run(work,key):
    task,_,seed=key.split("-")
    spec=unpack(work/(key+".anm"))
    kind,w=spec["kind"],spec["width"]
    def split(i):
        a=torch.from_numpy(np.loadtxt(work/(task+"-"+str(i)+".txt")))
        return a[:,1:].contiguous(),a[:,0].contiguous()
    x,y=split(0)
    vx,vy=split(1)
    order=Sequence(int(seed)^137290504691)
    param=init(int(seed),spec["blocks"]).requires_grad_()
    opt=torch.optim.AdamW([param],lr=CONFIG["rate"],weight_decay=CONFIG["decay"],foreach=False)
    evaluate=torch.vmap(lambda row:forward(torch,kind,w,row,param))
    base=torch.nn.functional.binary_cross_entropy_with_logits
    history=[]
    curves=[json.loads(line) for line in gzip.decompress((work/(key+".jsonl.gz")).read_bytes()).splitlines()[:-1]]
    started=time.perf_counter()
    for epoch,ref in enumerate(curves):
        permutation=order.permute(len(y))
        acc=0.0
        for j in range(0,len(y),16):
            batch=permutation[j:j+16]
            opt.zero_grad(set_to_none=True)
            loss=base(evaluate(x[batch]),y[batch])
            acc+=loss.item()
            loss.backward()
            norm=torch.linalg.vector_norm(param.grad)
            if norm>CONFIG["clip"]:
                param.grad.mul_(CONFIG["clip"]/norm)
            opt.step()
        with torch.no_grad():
            train=acc/8
            valid=float(base(evaluate(vx),vy))
            err=max(abs(train-ref["loss"]),abs(valid-ref["val_loss"]))
            history.append(dict(epoch=epoch+1,loss=train,validation=valid,error=err))
            assert err<CONFIG["limits"]["training_loss_abs"],(key,epoch,history[-1],ref)
    params=float((param.detach()-torch.tensor(spec["weights"],dtype=torch.float64)).abs().max())
    assert params<CONFIG["limits"]["training_loss_abs"],(key,params)
    return dict(key=key,epochs=history,params_max_abs=params,max_abs=max(r["error"] for r in history),
                elapsed_with_validation_ms=(time.perf_counter()-started)*1000)


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--work-dir",type=Path,required=True,help="directory produced by training.py")
    args=cli.parse_args()
    torch.set_num_threads(1)
    evidence={"version":torch.__version__,"models":[]}
    for name in ("1-mlp","1-hybrid","2-sine","2-hybrid","3-cnn","4-attention"):
        rec=run(args.work_dir,name+"-"+str(CONFIG["seeds"][0]))
        evidence["models"].append(rec)
        print(rec["key"],rec["max_abs"],rec["params_max_abs"],flush=True)
    (args.work_dir/"torch.json").write_text(json.dumps(evidence,indent=2)+"\n")
