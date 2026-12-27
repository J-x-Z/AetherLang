"""Same unmodified public caller with a choice of compiler and library root.

Set CC to one absolute executable. --runtime can point at a clean source tree.
No builds between measured runs. Each invocation gets its own output folder.
"""
import argparse
import json
import math
import os
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "engineering04"))
from measure import checksum, sample

PROTOCOL = json.loads((HERE / "protocol.json").read_bytes())
NAMES = ("field", "simulate", "expect", "marginal", "pauli", "gradient",
         "sample", "load", "init_free", "validate", "bind", "plan_free",
         "transform16", "rx", "ry", "rz", "cx", "phases")
# name, wires, extra gates, calls per sample, samples (plus one warmup)
SHORT = [
    ("field", 2, 0, 256, 32), ("field", 6, 0, 64, 32),
    ("field", 10, 0, 8, 24), ("field", 12, 0, 2, 24),
    ("transform16", 4, 0, 256, 32), ("phases", 8, 0, 8, 32),
    ("simulate", 2, 5, 256, 32), ("simulate", 6, 16, 64, 32),
    ("simulate", 12, 24, 2, 24), ("expect", 6, 12, 1024, 24),
    ("expect", 12, 24, 24, 24), ("marginal", 12, 24, 32, 24),
    ("pauli", 10, 22, 24, 24), ("gradient", 8, 15, 16, 24),
    ("sample", 4, 7, 2, 24), ("sample", 8, 12, 1, 24),
    ("load", 8, 56, 128, 24), ("validate", 8, 56, 128, 24),
    ("bind", 8, 56, 16384, 24), ("plan_free", 8, 56, 64, 24),
    ("init_free", 16, 0, 16, 24),
] + [(name, 12, 0, 48, 24) for name in ("rx", "ry", "rz", "cx")]
DENSE = [("simulate", n, d, k, it) for n, k, it in
         [(6,64,24),(12,2,24),(16,1,6),(18,1,3),(20,1,2),(22,1,1)]
         for d in (5, 36)]
STAGES = [(name, n, 12, k, it) for n,k,it in [(16,4,8),(20,1,3),(22,1,1)]
          for name in ("init_free","expect","marginal","rx","ry","rz","cx")]
SMOKE = [("field", 6, 0, 8, 4), ("simulate", 12, 24, 1, 4),
         ("sample", 4, 7, 1, 4), ("phases", 8, 0, 2, 4)]
SETS = dict(short=SHORT, dense=DENSE, stages=STAGES, smoke=SMOKE, full=SHORT+DENSE+STAGES)


def dump(path, data):
    path.write_text(json.dumps(data, sort_keys=True, indent=2, allow_nan=False)+"\n")


def stats(values):
    out=dict(n=len(values), median=median(values), min=min(values), max=max(values))
    for p in (95,99):
        if len(values) >= PROTOCOL[f'min_p{p}_observations']:
            out[f'p{p}']=sorted(values)[math.ceil(len(values)*p/100)-1]
    return out


def identity(binpath):
    path=binpath.resolve(strict=True)
    manifest=path.parent/'manifest.json'
    version=subprocess.check_output([path,'--version'],text=True).strip()
    info=dict(version=version,sha256=checksum(path))
    if manifest.exists():
        m=json.loads(manifest.read_bytes())
        expected=next(f['sha256'] for f in m['artifacts'] if f['name']==path.name)
        assert expected==info['sha256']
        info.update(source=m.get('source_commit'),manifest=checksum(manifest))
    return info


def libid(p):
    return {f:checksum(p/'stdlib'/f) for f in
            ['quantum.aeth','quantum_readout.aeth','quantum_pauli.aeth',
             'vq_sample.aeth','qisa.aeth','vqpu.aeth','qregister.aeth','alloc.aeth']}


def candidates(a):
    base=a.frozen.resolve(strict=True)
    old=a.historical.resolve(strict=True) if a.historical else None
    new=a.candidate.resolve(strict=True) if a.candidate else None
    live=a.runtime.resolve(strict=True) if a.runtime else new
    pairs=dict(A=(old,old), B=(base,old), C=(base,base), D=(new,live),
               E=(new,base), F=(base,live))
    out={}
    for k in a.arms:
        kit,root=pairs[k]
        if kit is None or root is None:
            raise ValueError('missing --historical, --candidate or --runtime for '+k)
        cc=kit/'aethc-native'
        ident=identity(cc)
        expected={'A':PROTOCOL['a_manifest'],'B':PROTOCOL['c_manifest'],
                  'C':PROTOCOL['c_manifest'],'F':PROTOCOL['c_manifest']}.get(k)
        if expected and ident.get('manifest')!=expected and not a.alternate_kits:
            raise ValueError(f'{k}: different toolchain, use --alternate-kits to record a new comparison')
        out[k]=(cc,root,ident)
    return out


def build(a,d):
    cc=Path(os.environ['CC'])
    if not cc.is_absolute() or not cc.is_file():
        raise ValueError('CC must be one absolute compiler path')
    env=dict(os.environ)
    if 'A' in a.arms and 'c' in a.backends:
        # The historical C driver otherwise lets Darwin fold sin+cos.
        # Keep --sysroot and the LLVM driver unchanged for all participants.
        env.update(AETHER_TEST_CC=str(cc), CC=str(HERE/'strict-cc'))
    driver=dict(executable=checksum(Path(env['CC'])),
                version=subprocess.check_output([cc,'--version'],text=True).splitlines()[0],
                compiler=checksum(cc))
    for k in ('AETHC','AETHER_PATH','AETHER_BACKEND','AETHER_SYSROOT'):
        env.pop(k,None)
    common=d/'timer.o'
    sample([cc,'-std=c11','-O2','-c',HERE/'timer.c','-o',common],env=env)
    result={}
    arms=candidates(a)
    for backend in a.backends:
        for k,(tool,root,ident) in arms.items():
            key=k+'-'+backend
            loc=d/key
            loc.mkdir()
            exe=loc/'kernel'
            options=['--sysroot',root,'--backend',backend,'-O'+str(a.level),'--link-object',common]
            _,report=sample([tool,'build',HERE/'kernel.aeth',*options,'-o',exe],env=env,timeout=300)
            result[key]=dict(**report,compiler=ident,runtime=libid(root),backend=backend,driver=driver,
                optimization=a.level,exe=checksum(exe),bytes=exe.stat().st_size)
            print('build',key,report['ms'],exe.stat().st_size,checksum(exe)[:12],flush=True)
    return result


def fixture(which,seed):
    name,n,depth,repeat,count=which
    if 2*16*(1<<n)>PROTOCOL['budget_host_bytes']:
        raise ValueError('dense memory budget')
    return [NAMES.index(name),n,depth,repeat,count,seed]


def run(exe,opts):
    data,obs=sample([exe,*opts])
    lines=data.decode('ascii').splitlines()
    assert len(lines)==opts[4]+2 and lines[0].startswith('init '),lines[:2]
    init,gates,length=map(int,lines[0].split()[1:])
    assert length==(1<<opts[1]) and gates==opts[1]+opts[2]
    elapsed=[]; cpu=[]; values=[]
    for i,line in enumerate(lines[1:]):
        num,wall,used,val=line.split()
        assert int(num)==i and math.isfinite(float(val))
        elapsed.append(int(wall)); cpu.append(int(used)); values.append(val)
    return dict(**obs,init_ns=init,wall_ns=elapsed,cpu_ns=cpu,values=values)


def analyze(rows,iters):
    result={}
    for name in rows[0]['results']:
        values=[row['results'][name] for row in rows]
        times=[ns/iters for v in values for ns in v['wall_ns'][1:]]
        totals=[sum(v['wall_ns'][1:])/(len(v['wall_ns'])-1)/iters for v in values]
        peaks=[v['rss_bytes'] for v in values if v['rss_bytes'] is not None]
        result[name]=dict(ns=stats(times),means=totals,peak_bytes=stats(peaks) if peaks else None,
                          first_ns=stats([v['wall_ns'][0]/iters for v in values]))
    return result


def compare(result,base,other):
    lhs,rhs=result[base],result[other]
    samples=[(b-a)/b*100 for b,a in zip(lhs['means'],rhs['means'])]
    speed=[(b/a-1)*100 for b,a in zip(lhs['means'],rhs['means'])]
    out=dict(latency_drop_pct=stats(samples),throughput_gain_pct=stats(speed))
    if 'p95' in lhs['ns']:
        out['p95_rise_pct']=100*(rhs['ns']['p95']/lhs['ns']['p95']-1)
    if lhs['peak_bytes'] and rhs['peak_bytes']:
        out['rss_rise_pct']=100*(rhs['peak_bytes']['median']/lhs['peak_bytes']['median']-1)
    return out


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('frozen','historical','candidate','runtime','work-dir','reuse'):
        p.add_argument('--'+name,type=Path,required=name in ('frozen','work-dir'))
    p.add_argument('--arms',nargs='+',choices=list('ABCDEF'),default=['C','D'])
    p.add_argument('--backends',nargs='+',choices=['llvm','c'],default=['llvm'])
    p.add_argument('--level',type=int,choices=range(4),default=2)
    p.add_argument('--suite',choices=SETS,default='short')
    p.add_argument('--only',nargs='+',choices=NAMES)
    p.add_argument('--pairs',type=int,default=8)
    p.add_argument('--seed',type=int,default=53)
    p.add_argument('--build-only',action='store_true')
    p.add_argument('--alternate-kits',action='store_true')
    a=p.parse_args()
    if not __debug__ or not 1<=a.pairs<=40 or not 0<=a.seed<=900000 or len(set(a.arms))!=len(a.arms):
        p.error('use normal Python, 1..40 pairs, nonrepeated arms and seed 0..900000')
    a.work_dir.mkdir(parents=True,exist_ok=True)
    d=Path(tempfile.mkdtemp(prefix='cpu-',dir=a.work_dir.resolve()))
    print(d,flush=True)
    spec=dict(schema=1,host=platform.platform(),seed=a.seed,pairs=a.pairs,
              protocol=checksum(HERE/'protocol.json'),program=checksum(HERE/'kernel.aeth'),
              timer=checksum(HERE/'timer.c'),args=dict(suite=a.suite,only=a.only,arms=a.arms,level=a.level),
              llvm=os.getenv('AETHER_LLVM_VERSION'),cpu=os.getenv('AETHER_LLVM_CPU','default'))
    names=[k+'-'+backend for backend in a.backends for k in a.arms]
    if a.reuse:
        b=a.reuse.resolve(strict=True)
        other=json.loads((b/'context.json').read_bytes())
        assert all(spec[x]==other[x] for x in ('protocol','program','timer','host','llvm','cpu'))
        spec['builds']={k:other['builds'][k] for k in names}
        for k,v in spec['builds'].items():
            assert v['exe']==checksum(b/k/'kernel') and a.level==v['optimization']
    else:
        b=d
        spec['builds']=build(a,d)
    dump(d/'context.json',spec)
    if a.build_only: return
    result={}
    with (d/'raw.jsonl').open('w') as raw:
        for idx,w in enumerate(SETS[a.suite]):
            name,n,depth,iters,count=w
            if a.only and name not in a.only: continue
            key=f'{name}.{n}.{depth}'
            rows=[]
            for i in range(a.pairs):
                args=fixture(w,a.seed+101*i)
                order=names[:] if (i+idx)%2==0 else names[::-1]
                row=dict(key=key,round=i,args=args,order=order,results={})
                for k in order:
                    row['results'][k]=run(b/k/'kernel',args)
                raw.write(json.dumps(row,separators=(',',':'))+'\n')
                raw.flush()
                for backend in a.backends:
                    vals=[row['results'][arm+'-'+backend]['values'] for arm in a.arms]
                    assert all(x==vals[0] for x in vals), (key,i,backend,'different results')
                rows.append(row)
            obs=analyze(rows,iters)
            pairs={}
            for backend in a.backends:
                for x,y in [('A','B'),('B','C'),('C','D'),('C','E'),('C','F'),('E','D'),('F','D')]:
                    if x in a.arms and y in a.arms:
                        pairs[x+y+'-'+backend]=compare(obs,x+'-'+backend,y+'-'+backend)
            result[key]=dict(work=w,stats=obs,pairs=pairs)
            dump(d/'summary.json',result)
            print(key,' '.join(f'{k}={v["ns"]["median"]:.1f}' for k,v in obs.items()),flush=True)
    if not result:
        p.error('no experiments match --only and --suite')


if __name__=='__main__':
    main()
