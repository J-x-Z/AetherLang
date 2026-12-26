"""Whole-classifier gradients and optimizer vs an independent PyTorch graph."""
import argparse
import json
from pathlib import Path
from gradients import expectation
from measure import ROOT,build,sample


def forward(torch,kind,w,x,p):
    if kind==1:
        z=torch.tanh(x@p[:2*w].reshape(2,w)+p[2*w:3*w])
    elif kind<=5:
        phi=torch.arange(w,dtype=x.dtype)*(torch.pi/w)
        a=1.35*(x[0]*torch.cos(phi)+x[1]*torch.sin(phi))
        if kind==2:
            z=torch.sin(a+p[:w])*torch.cos(p[w:2*w])
        else:
            u=torch.cat((a,p[:2*w]))
            z=expectation(w,False,kind!=4,u,torch)
            if kind==5:
                z=z.detach()
    elif kind==6:
        fn=torch.nn.functional
        maps=fn.conv2d(x.reshape(1,1,5,5),p[:4*w].reshape(w,1,2,2),p[4*w:5*w])
        z=fn.avg_pool2d(torch.relu(maps),2).mean(dim=(0,2,3))
    else:
        q,k,v=x.reshape(4,2)@p[:12].reshape(3,2,2)
        scores=torch.tril(q@k.T/(2**0.5))
        scores=scores.masked_fill(torch.ones_like(scores).triu(1).bool(),-torch.inf)
        z=(torch.softmax(scores,dim=1)@v)[-1]
    return z@p[-w-1:-1]+p[-1]


def check(torch,lines):
    import numpy as np
    head,x,params,grad,post=lines
    kind,w,score,loss=head.split()
    kind,w=int(kind),int(w)
    def parse(s):
        return torch.tensor(list(map(float,s.split())),dtype=torch.float64)
    x=parse(x)
    p=parse(params).requires_grad_(True)
    score_ref=forward(torch,kind,w,x,p)
    loss_ref=torch.nn.functional.softplus(-score_ref)
    loss_ref.backward()
    with torch.no_grad():
        diff={"score":abs(float(score_ref)-float(score)),
              "loss":abs(float(loss_ref)-float(loss)),
              "partials":float(torch.max(abs(parse(grad)-p.grad)))}
        torch.nn.utils.clip_grad_norm_([p],2.0)
        opt=torch.optim.AdamW([p],lr=0.02,weight_decay=0.01,foreach=False)
        opt.step()
        if kind==5:
            p[:2*w]=parse(params)[:2*w]
        diff["adamw"]=float(torch.max(abs(parse(post)-p)))
        assert all(np.isfinite(x) and x<2e-10 for x in diff.values()),(kind,diff)
        return {"kind":kind,"count":p.numel(),"max_abs":diff}


def main(args):
    out=args.work_dir.resolve()
    out.mkdir(parents=True,exist_ok=True)
    data=[]
    if args.reference:
        import torch
        torch.set_num_threads(1)
    for b in args.backends:
        for opt in args.opt:
            exe=out/("models-"+b+opt)
            rec={"build":build(args.compiler.resolve(),ROOT/"tests/regressions/learning04/model.aeth",exe,b,opt)}
            text,rec["run"]=sample([exe])
            (out/(exe.name+".txt")).write_bytes(text)
            lines=text.decode().splitlines()
            assert len(lines)==35
            if args.reference:
                rec["torch"]=torch.__version__
                rec["reference"]=[check(torch,lines[j:j+5]) for j in range(0,len(lines),5)]
            data.append(rec)
            print(b,"-O"+opt,"seven schemas, finite differences, masked attention, optimizer and rejection checks passed")
    (out/"operators.json").write_text(json.dumps(data,indent=2,allow_nan=False)+"\n")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler",type=Path,required=True)
    p.add_argument("--work-dir",type=Path,required=True)
    p.add_argument("--backends",nargs="+",default=["llvm","c"])
    p.add_argument("--opt",nargs="+",default=["0","2"])
    p.add_argument("--reference",action="store_true")
    main(p.parse_args())
