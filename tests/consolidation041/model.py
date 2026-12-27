"""Public FP64 tensor, AD, MLP and hybrid probes. Timing is opt-in with --bench."""
import argparse
import json
import math
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile

from cpu import HERE, PROTOCOL, analyze, candidates, checksum, compare, dump, sample
from checkpoint import SHIM, meter

SOURCES = {'tensor': HERE/'model_tensor.aeth', 'model': HERE/'model.aeth',
           'layouts': HERE.parent/'regressions/tensor04/contiguous.aeth'}
NUMERIC = ('core','views','linear')
MODES = ('retained', 'replay', 'mlp_train', 'mlp_score', 'hybrid_train',
         'hybrid_score', 'hybrid_jacobian', 'mlp_gradient', 'hybrid_gradient', 'segmented')
POINTS = [(-.5,.75), (.125,-.25), (.25,.625), (-1.,0.),
          (.75,.5), (.25,-.875), (-.25,.375), (1.,-.125)]
LABELS = [1,0,1,0,1,1,0,0]
# One training or scoring operation covers the entire eight-example batch.
WORK = [('tensor','strided',0,4), ('tensor','backward',1,4)] + [
    ('model',MODES[k],k,n) for k,n in enumerate([1,1,64,64,4,8,2])] + [('model','segmented',9,1)]
TOL = PROTOCOL['fp64_small']


def error(got, ref, threshold=TOL['expectation_abs']):
    assert len(got)==len(ref) and all(map(math.isfinite,got))
    worst=max(abs(a-b) for a,b in zip(got,ref))
    assert worst<=threshold,(worst,threshold)
    return worst


def tensor(lines):
    tag,loss=lines[0].split()
    assert tag=='tensor' and len(lines)==3
    x=[((32+r+64*c)%29-14)/17 for r in range(32) for c in range(32)]
    y=[math.tanh(a+x[i%32]) for i,a in enumerate(x)]
    d=[(2*b+a)*(1-b*b) for a,b in zip(x,y)]
    dx=[a+b for a,b in zip(d,y)]
    db=[math.fsum(d[j::32]) for j in range(32)]
    expected=math.fsum(b*b+a*b for a,b in zip(x,y))
    return dict(loss=float(loss),loss_abs=error([float(loss)],[expected]),
                dx_abs=error(floats(lines[1]),dx),db_abs=error(floats(lines[2]),db),
                gradient_elements=len(dx)+len(db))


def graph(lines,mode):
    tag,nodes,loss=lines[0].split()
    kind,dot=lines[3].split()
    assert (tag,kind)==('graph','jvp') and len(lines)==4
    assert int(nodes)=={0:40,1:3,9:8}[mode]
    w=[.75+(j%3)/32 for j in range(32)]
    terms,dx,dw=[],[],[0.]*32
    for i in range(512):
        j=i%32
        s=(i%23-11)/32
        ds,dt=1.,0.
        for _ in range(4):
            start,dx0,dw0=s,ds,dt
            for _ in range(3):
                t=math.tanh(s*w[j]+start)
                ds,dt=(ds*w[j]+dx0)*(1-t*t),(dt*w[j]+s+dw0)*(1-t*t)
                s=t
        terms.append(s*s)
        dx.append(2*s*ds)
        dw[j]+=2*s*dt
    jvp=math.fsum(a*b for a,b in zip(dw,w))
    return dict(nodes=int(nodes),loss=float(loss),loss_abs=error([float(loss)],[math.fsum(terms)]),
                jvp_abs=error([float(dot)],[jvp]),dx_abs=error(floats(lines[1]),dx),
                dw_abs=error(floats(lines[2]),dw),gradient_elements=len(dx)+len(dw))


def forward(p,x,y):
    if len(p)==17:
        z=[math.tanh(x*p[i]+y*p[4+i]+p[8+i]) for i in range(4)]
    else:
        # Independent real-amplitude implementation of the public four-wire layer.
        assert len(p)==13
        a=[1.35*(x*math.cos(i*math.pi/4)+y*math.sin(i*math.pi/4)) for i in range(4)]+p[:8]
        v=[1.]+[0.]*15
        for d,edges in enumerate([[],[(0,1),(1,2),(2,3)],[(3,2),(2,1),(1,0)]]):
            for control,target in edges:
                v=[v[j^(((j>>control)&1)<<target)] for j in range(16)]
            for i in range(4):
                c,s=math.cos(a[d*4+i]/2),math.sin(a[d*4+i]/2)
                for j in range(16):
                    k=j|(1<<i)
                    if k!=j:
                        v[j],v[k]=c*v[j]-s*v[k],s*v[j]+c*v[k]
        z=[math.fsum(u*u*(-1 if j&(1<<i) else 1) for j,u in enumerate(v)) for i in range(4)]
    return math.fsum(b*w for b,w in zip(z,p[-5:-1]))+p[-1],z


def shift(p,i,h):
    return p[:i]+[p[i]+h]+p[i+1:]


def loss(score,label):
    return math.log1p(math.exp(score))-label*score


def oracle(p,x,y,label):
    score,z=forward(p,x,y)
    d=1/(1+math.exp(-score))-label
    if len(p)==17:
        partial=[(1-b*b)*w*d for b,w in zip(z,p[-5:-1])]
        g=[a*e for a in (x,y,1.) for e in partial]
    else:
        # Shift the logit, then differentiate cross entropy analytically.
        def f(i,h):
            return forward(shift(p,i,h),x,y)[0]
        g=[d*(f(i,math.pi/2)-f(i,-math.pi/2))/2 for i in range(8)]
    return score,loss(score,label),g+[b*d for b in z]+[d]


def counts(line,mode,reps):
    tag,*data=line.split()
    assert tag=='counts'
    seen,step,applications,circuits,reverses,peak=map(int,data)
    rows=1 if mode>=7 else 8
    apps=rows if mode in (4,5,6,8) else 0
    runs=apps*(4 if mode==6 else 1)
    expected=[rows,int(mode in (2,4,6)),apps,runs,0 if mode==5 else runs]
    assert [seen,step,applications,circuits,reverses]==[n*reps for n in expected],line
    assert peak>0 if apps else peak==0
    return dict(seen=seen,updates=step,applications=applications,circuits=circuits,
                reverses=reverses,pool_peak_bytes=peak)


def floats(line):
    return list(map(float,line.split()))


def network(lines,mode):
    assert len(lines)==4
    p,actual=floats(lines[0]),floats(lines[2])
    assert len(p)==(17 if mode in (2,3,7) else 13) and all(map(math.isfinite,p))
    out=counts(lines[3],mode,1)
    if mode>=7:
        tag,logit,value=lines[1].split()
        assert tag=='gradient'
        score,ref,g=oracle(p,*POINTS[0],LABELS[0])
        def f(i,h):
            return loss(forward(shift(p,i,h),*POINTS[0])[0],LABELS[0])
        h=1e-5
        central=[(f(i,h)-f(i,-h))/(2*h) for i in range(len(p))]
        out.update(logit_abs=error([float(logit)],[score]),loss_abs=error([float(value)],[ref]),
                   gradient_abs=error(actual,g),central_abs=error(actual,central,TOL['gradient_central_abs']),
                   gradient_elements=len(p),central_step=h)
    else:
        tag,value=lines[1].split()
        assert tag=='batch'
        samples=[oracle(p,x,y,label) for (x,y),label in zip(POINTS,LABELS)]
        updated=p
        if mode in (2,4,6):
            avg=[math.fsum(col)/len(samples) for col in zip(*(v[2] for v in samples))]
            updated=[a-.05*g for a,g in zip(p,avg)]
        else:
            assert lines[0]==lines[2]
        out.update(batch_loss=float(value),loss_abs=error([float(value)],[math.fsum(v[1] for v in samples)]),
                   parameters_abs=error(actual,updated))
    return out


def instrument(command,backend,cc,timer,binary,env):
    # Same generated-unit allocator meter as tests/engineering04/checkpoint.py.
    # Keep the C library, clock and the meter itself outside the redirection.
    unit=binary.with_suffix('.c' if backend=='c' else '.ll')
    sample([*command,'-O0','--emit-'+backend,'-o',unit],env=env,timeout=300)
    flags=['-O2','-ffp-contract=off','-fno-fast-math']
    macros=[]
    if backend=='c':
        macros=['-D'+s+'=replay_'+s for s in ('malloc','calloc','realloc','free')]
    else:
        ir,n=re.subn(r'@(malloc|calloc|realloc|free)\(',r'@replay_\1(',unit.read_text())
        assert n>0
        unit.write_text(ir)
    obj=binary.with_suffix('.o')
    sample([cc,*flags,*macros,'-c',unit,'-o',obj],env=env)
    sample([cc,*flags,obj,timer,SHIM,'-lm','-o',binary],env=env)


def build(a,d):
    cc=Path(os.environ['CC'])
    assert cc.is_absolute() and cc.is_file()
    env=dict(os.environ)
    for name in ('AETHC','AETHER_PATH','AETHER_BACKEND','AETHER_SYSROOT'):
        env.pop(name,None)
    if 'A' in a.arms and 'c' in a.backends:
        env.update(AETHER_TEST_CC=str(cc),CC=str(HERE/'strict-cc'))
    timer=d/'timer.o'
    sample([cc,'-std=c11','-O2','-c',HERE/'timer.c','-o',timer],env=env)
    driver=dict(sha256=checksum(cc),executable=checksum(env['CC']),
                version=subprocess.check_output([cc,'--version'],text=True).splitlines()[0])
    kits=candidates(a)
    result={}
    for backend in a.backends:
        for arm,(tool,root,ident) in kits.items():
            key=arm+'-'+backend
            dest=d/key
            dest.mkdir()
            modern=(root/'stdlib/nn_training.aeth').is_file()
            assert modern or arm in 'AB'
            runtime={p.name:checksum(p) for p in (root/'stdlib').glob('*.aeth')
                     if p.stem.startswith(('autodiff','tensor','nn','quantum','qregister','vqpu','alloc'))}
            info=dict(backend=backend,driver=driver,compiler=ident,runtime=runtime,programs={})
            if not modern:
                info['unavailable']='0.3.3 lacks nn_training, retained/replay and tensor_mul_add_into'
            for name,src in SOURCES.items():
                if name!='tensor' and not modern:
                    continue
                exe=dest/name
                command=[tool,'build',src,'--sysroot',root,'--backend',backend]
                _,meta=sample([*command,'-O2','--link-object',timer,'-o',exe],env=env,timeout=300)
                prog=dict(sha256=checksum(exe),bytes=exe.stat().st_size,warnings=meta['warnings'])
                if a.heap and name in ('tensor','model'):
                    measured=dest/(name+'-heap')
                    instrument(command,backend,cc,timer,measured,env)
                    prog['meter_sha256']=checksum(measured)
                info['programs'][name]=prog
            result[key]=info
            print('built',key,*info['programs'],flush=True)
    return result


def validate(dest,info):
    out,raw={},{}
    for program,prog in info['programs'].items():
        for mode in range(len(MODES) if program=='model' else 1):
            name=MODES[mode] if program=='model' else program
            args=[str(mode),'1','0'] if program in ('tensor','model') else []
            data,obs=sample([dest/program,*args])
            path=dest/(name+'.out')
            path.write_bytes(data)
            lines=data.decode('ascii').splitlines()
            raw[name]=lines
            if program=='tensor':
                detail=tensor(lines)
            elif program in ('layouts','mlp_cases'):
                assert not lines
                detail={'passed':True}
            elif program in NUMERIC:
                import tensor04
                detail=tensor04.oracle('tensor04/'+program,data.decode('ascii'))
            else:
                detail=(graph if mode in (0,1,9) else network)(lines,mode)
            if 'meter_sha256' in prog:
                measured,heap=meter(dest/(program+'-heap'),args)
                assert measured==data,(dest,name,'meter changed values')
                detail['heap']=heap
            out[name]=dict(**detail,rss_bytes=obs['rss_bytes'],output=checksum(path))
    if 'model' in info['programs']:
        assert raw['retained'][1:]==raw['replay'][1:]==raw['segmented'][1:]
        for kind in ('mlp','hybrid'):
            assert len({data[0] for op,data in raw.items() if op in MODES and op.startswith(kind)})==1
        error(floats(raw['hybrid_train'][2]),floats(raw['hybrid_jacobian'][2]))
    return out


def agree(results,field):
    # A and B use the earlier reduction order. Both groups also pass the
    # independent oracle. Require exact same-backend results within each group.
    signatures={}
    for key,obs in results.items():
        group=(key[0] in 'AB',key[2:])
        value=field(obs)
        assert signatures.setdefault(group,value)==value,(key,'result drift')


def timed(exe,mode,iters,n,width=None):
    data,meta=sample([exe,mode,iters,n,*([width] if width else [])])
    lines=data.decode('ascii').splitlines()
    if 2<=mode<=6:
        meta['counts']=counts(lines.pop(),mode,iters*(n+1))
        params=lines.pop()
        assert len(params.split())==(4*(width or 4)+1 if mode<4 else 13) and all(map(math.isfinite,floats(params)))
        meta['parameters']=params
    assert len(lines)==n+1
    wall,cpu,values=zip(*(line.split() for line in lines))
    assert all(math.isfinite(float(v)) for v in values)
    return dict(**meta,wall_ns=list(map(int,wall)),cpu_ns=list(map(int,cpu)),values=values)


def probes(score_widths=False):
    for case in WORK:
        yield (*case,None)
    if score_widths:
        for width in (1,2,8,12):
            yield ('model',f'mlp_score_w{width}',3,128,width)


def benchmark(a,d,builds):
    summary={}
    with (d/'raw.jsonl').open('w') as raw:
        for idx,(program,name,mode,iters,width) in enumerate(probes(a.score_widths)):
            keys=[k for k,v in builds.items() if program in v['programs']]
            if not keys:
                continue
            rows=[]
            for i in range(a.pairs):
                order=keys if (i+idx)%2==0 else keys[::-1]
                results={k:timed(d/k/program,mode,iters,24,width) for k in order}
                row=dict(work=name,round=i,order=order,results=results)
                raw.write(json.dumps(row,separators=(',',':'),allow_nan=False)+'\n')
                raw.flush()
                agree(results,lambda r:(r['values'],r.get('parameters')))
                rows.append(row)
            obs=analyze(rows,iters)
            pairs={}
            for backend in a.backends:
                for pair in ('AB','BC','CD','CE','CF','ED','FD'):
                    x,y=(k+'-'+backend for k in pair)
                    if x in obs and y in obs:
                        pairs[pair+'-'+backend]=compare(obs,x,y)
            summary[name]=dict(iterations_per_sample=iters,stats=obs,pairs=pairs)
            dump(d/'summary.json',summary)
            print(name,' '.join(f'{k}={v["ns"]["median"]:.1f}' for k,v in obs.items()),flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for arg in ('frozen','historical','candidate','runtime','work-dir'):
        p.add_argument('--'+arg,type=Path,required=arg in ('frozen','work-dir'))
    p.add_argument('--arms',nargs='+',choices=list('ABCDEF'),default=['C','D'])
    p.add_argument('--backends',nargs='+',choices=['llvm','c'],default=['llvm'])
    p.add_argument('--alternate-kits',action='store_true')
    p.add_argument('--heap',action='store_true',help='also meter generated-module live heap on functional runs')
    p.add_argument('--numeric',action='store_true',help='also run tensor04 mixed views, BMM and solve against NumPy')
    p.add_argument('--bench',action='store_true',help='run interleaved timing after validation')
    p.add_argument('--score-widths',action='store_true',help='check widths 1..12, then time four additional sizes with --bench')
    p.add_argument('--pairs',type=int,default=PROTOCOL['target_pairs'])
    a=p.parse_args()
    if not __debug__ or not 1<=a.pairs<=40 or any(len(set(s))!=len(s) for s in (a.arms,a.backends)):
        p.error('use normal Python, 1..40 pairs and distinct arms and backends')
    a.work_dir.mkdir(parents=True,exist_ok=True)
    d=Path(tempfile.mkdtemp(prefix='model-',dir=a.work_dir.resolve()))
    print(d,flush=True)
    files=[HERE/'protocol.json',HERE/'timer.c',HERE/'cpu.py',Path(__file__),SHIM]
    if a.numeric:
        sys.path.insert(0,str(HERE.parent))
        import tensor04
        SOURCES.update({x:HERE.parent/f'regressions/tensor04/{x}.aeth' for x in NUMERIC})
        files.append(Path(tensor04.__file__))
    if a.score_widths:
        SOURCES['mlp_cases']=HERE.parent/'regressions/learning04/mlp_score.aeth'
    files.extend(SOURCES.values())
    spec=dict(schema=1,host=platform.platform(),optimization='-O2',arms=a.arms,backends=a.backends,
              files={x.name:checksum(x) for x in files},heap=a.heap,numpy=tensor04.np.__version__ if a.numeric else None,
              cpu=os.getenv('AETHER_LLVM_CPU','default'),llvm=os.getenv('AETHER_LLVM_VERSION'),
              pairs=a.pairs if a.bench else 0,seed=137,score_widths=a.score_widths,precision='fp64',builds=build(a,d))
    dump(d/'context.json',spec)
    report={key:validate(d/key,v) for key,v in spec['builds'].items()}
    dump(d/'checks.json',report)
    agree(report,lambda r:{name:obs['output'] for name,obs in r.items()})
    print('checked',*report,flush=True)
    if a.bench:
        benchmark(a,d,spec['builds'])


if __name__=='__main__':
    main()
