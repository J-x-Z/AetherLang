"""Exact CPU features vs FP64 central differences and PyTorch autograd."""
import argparse
import json
import math
from pathlib import Path
from measure import ROOT, build, sample

STEP=1e-5
LIMITS={"value":2e-11,"adjoint_vs_shift":2e-10,"central":2e-8,"torch":2e-10}


def expectation(q,tied,entangle,x,xp):
    # Independent tensor products of real RY matrices. CNOT is a basis permutation.
    import numpy as np
    y=xp.zeros(2**q,dtype=x.dtype)
    y[0]=1
    states=np.arange(2**q)
    for layer in range(3):
        if layer and entangle:
            for k in range(q-1):
                a,b=(k,k+1) if layer==1 else (q-1-k,q-2-k)
                y=y[states ^ (((states>>a)&1)<<b)]
        for w in range(q):
            angle=x[(1 if tied and layer else layer)*q+w]/2
            c=xp.cos(angle)
            s=xp.sin(angle)
            mat=xp.stack([xp.stack([c,-s]),xp.stack([s,c])])
            y=xp.einsum("ij,bjk->bik",mat,y.reshape(-1,2,1<<w)).reshape(-1)
    signs=xp.asarray([1.,-1.],dtype=x.dtype).reshape(1,2,1)
    return xp.stack([((y*y).reshape(-1,2,1<<w)*signs).sum() for w in range(q)])


def main(compiler,work,backends,reference):
    work.mkdir(parents=True,exist_ok=True)
    source=ROOT/"tests/regressions/learning04/differentiate.aeth"
    report={"limits":LIMITS,"step":STEP,"runs":[],"references":[]}
    if reference:
        import numpy as np
        report["references"].append("NumPy "+np.__version__)
        if reference=="torch":
            import torch
            torch.set_num_threads(1)
            report["references"].append("PyTorch "+torch.__version__)
    for b in backends:
        exe=work/("jac-"+b)
        meta={"build":build(compiler,source,exe,b)}
        data,meta["execution"]=sample([exe])
        (work/(b+".txt")).write_bytes(data)
        group=[]
        results=[]
        for line in data.decode().splitlines():
            if line.startswith("d "):
                _,q,tied,ent,m,*columns=line.split()
                q,tied,ent,m=map(int,(q,tied,ent,m))
                assert m==len(group)
                group.append(list(map(float,columns)))
                continue
            _,w,peak,circuits,reverse=line.split()
            assert len(group)==q==int(w)
            counts=dict(q=q,tied=bool(tied),entangle=bool(ent),peak_pool=int(peak),
                        circuits=int(circuits),reverse=int(reverse))
            assert int(circuits)==1+q*(2+6*q) and int(reverse)==q
            assert int(peak)==(32<<q)+q*(16 if tied else 24)
            # Run the two native derivatives against one another even with no
            # optional framework installed. Always reject NaN and missing lanes.
            size=q*(2 if tied else 3)
            assert all(len(row)==1+size*2 and all(map(math.isfinite,row)) for row in group)
            delta=max(abs(row[i]-row[i+1]) for row in group for i in range(1,2*size,2))
            assert delta<=LIMITS["adjoint_vs_shift"],(counts,delta)
            counts.update(partials=q*size,max_abs={"adjoint_vs_shift":delta})
            if q==1 or not ent:
                # Independent rotations about Y on |0> compose by angle addition.
                theta=[((n*43+7)%31)/11.-1.23 for n in range(size)]
                for bit,row in enumerate(group):
                    angle=theta[bit]+theta[q+bit]+theta[(1 if tied else 2)*q+bit]
                    assert abs(row[0]-math.cos(angle))<=LIMITS["value"]
                    for n in range(size):
                        expected=0. if n%q!=bit else -math.sin(angle)*(2 if tied and n>=q else 1)
                        assert abs(row[1+2*n]-expected)<=LIMITS["adjoint_vs_shift"]
            if reference:
                rows=np.asarray(group)
                x=((np.arange(q*(2 if tied else 3))*43+7)%31)/11.-1.23
                adj=rows[:,1::2]
                shift=rows[:,2::2]
                f=lambda t:expectation(q,tied,ent,t,np)
                finite=np.stack([(f(x+d)-f(x-d))/(2*STEP) for d in np.eye(len(x))*STEP],axis=1)
                err=dict(value=np.max(abs(f(x)-rows[:,0])),
                         adjoint_vs_shift=np.max(abs(adj-shift)),
                         central=np.max(abs(finite-adj)))
                if reference=="torch":
                    t=torch.tensor(x,dtype=torch.float64,requires_grad=True)
                    jac=torch.autograd.functional.jacobian(lambda z:expectation(q,tied,ent,z,torch),t)
                    err["torch"]=np.max(abs(jac.numpy()-adj))
                for key,v in err.items():
                    assert v<=LIMITS[key],(counts,key,v)
                counts["max_abs"]=err
                counts["partials"]=adj.size
            results.append(counts)
            group=[]
        assert len(results)==10 and not group
        meta["cases"]=results
        report["runs"].append(meta)
        print(b,len(results),"configurations,",sum(r.get("partials",0) for r in results),"partial derivatives compared")
    (work/"gradients.json").write_text(json.dumps(report,indent=2,allow_nan=False)+"\n")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler",type=Path,required=True)
    p.add_argument("--work-dir",type=Path,required=True)
    p.add_argument("--backends",nargs="+",default=["llvm","c"])
    p.add_argument("--reference",choices=["numpy","torch"])
    args=p.parse_args()
    main(args.compiler.resolve(),args.work_dir.resolve(),args.backends,args.reference)
