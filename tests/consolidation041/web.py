"""AW1 validation from installed SDK roots and a read-only AetherGlass checkout.

python3 tests/consolidation041/web.py --frozen K4 --candidate K41 --historical K033 \
    --consumer AetherGlass --work-dir OUT [--browser] [--bench] [--tails]
Use --lab-c/--lab-d to check already shipped public/lab folders. A browser run
requires PWROOT with Playwright and Chromium, including hardware WebGPU.
"""
import argparse
import json
import os
from pathlib import Path
import platform
import shutil
from statistics import mean
import subprocess
import sys
import tempfile

from cpu import HERE, PROTOCOL, checksum, dump, identity, stats

ROOT=HERE.parents[1]
WEB=HERE.parent/'web'


def fingerprint(client):
    """Only the public template's tracked source, UI and two test drivers."""
    def git(*args):
        return subprocess.check_output(['git','--no-optional-locks','-C',client,*args])
    revision=git('rev-parse','HEAD').decode().strip()
    paths=['src','ui','tests/core.mjs','tests/ui.cjs','LICENSE']
    tracked=git('ls-tree','-rz','--name-only',revision,'--',*paths).decode().split('\0')[:-1]
    selected={p.relative_to(client).as_posix() for folder in paths[:2]
              for p in (client/folder).rglob('*') if p.is_file()}
    assert selected|set(paths[2:])==set(tracked),'untracked or missing client inputs'
    files={}
    for name in tracked:
        src=client/name
        assert src.resolve()==src and src.read_bytes()==git('show',revision+':'+name),name
        files[name]=checksum(src)
    return dict(revision=revision,files=files)


def package(folder,source,profile,kit):
    meta=folder/'manifest.json'
    info=json.loads(meta.read_bytes())
    assert info['abi']==1 and info['source_sha256']==checksum(source) and info['profile']==profile
    assert info['version'] in kit['compiler']['version'].split()
    files=info['files']
    for name,v in files.items():
        file=folder/name
        assert file.parent==folder and file.is_file() and not file.is_symlink()
        assert file.stat().st_size==v['bytes'] and checksum(file)==v['sha256'],file
    for name,digest in kit['web'].items():
        if name in files:
            assert files[name]['sha256']==digest,(name,'SDK and packaged file disagree')
    required={'scalar.wasm','worker.mjs','core.mjs','aether.js'}
    if profile=='quantum':
        required.update(['simd.wasm','statevector.wgsl','gpu.mjs'])
    assert required<=files.keys()
    return dict(version=info['version'],manifest=checksum(meta),source=info['source_sha256'],
                bytes_including_manifest=meta.stat().st_size+sum(v['bytes'] for v in files.values()),
                wasm_sha256={k:v['sha256'] for k,v in files.items() if k.endswith('.wasm')},
                component_bytes={k:v['bytes'] for k,v in files.items()})


def kit_info(root):
    return dict(compiler=identity(root/'aethc-native'),
                web={name:checksum(root/'runtime/web'/name) for name in
                     ('abi.c','worker.mjs','core.mjs','aether.js','gpu.mjs','statevector.wgsl')},
                build=checksum(root/'scripts/aether-web.py'),builder=checksum(root/'scripts/web_build.py'),
                quantum=checksum(root/'stdlib/quantum.aeth'))


def latency(values):
    result=stats(values)
    # Preserve the Web pilot's stricter minimum for p99.
    if len(values)<1000:
        result.pop('p99',None)
    return result


def summarize(files):
    rows={}
    for name,file in files.items():
        source=json.loads(file.read_bytes())
        assert source['rounds']>=PROTOCOL['min_pairs'] and source['rows']
        for row in source['rows']:
            key='.'.join([name,row['variant'],row['name']])
            c,d=row['raw']
            assert len(c)==len(d)==source['rounds']
            assert all(x['signature']==y['signature'] for x,y in zip(c,d))
            result={}
            for side,rounds in [('C',c),('D',d)]:
                times=[t for r in rounds for t in r['times']]
                peaks=[r.get('memory',r.get('diagnostics',{})).get('peak') for r in rounds]
                if None in peaks:
                    peaks=[max(m['wasmPeak'] for m in r['records']) for r in rounds]
                result[side]=dict(ms=latency(times),load_ms=latency([r['loadMs'] for r in rounds]),
                                  first_ms=latency([r['firstMs'] for r in rounds]),
                                  wasm_peak_bytes=stats(peaks))
                if row['variant']=='webgpu':
                    records=[m for r in rounds for m in r['records']]
                    result[side]['gpu']=dict(
                        dispatches=sum(m['dispatches'] for m in records),
                        submits=sum(m['submits'] for m in records),
                        upload_bytes=sum(m['uploadBytes'] for m in records),
                        readback_bytes=sum(m['readbackBytes'] for m in records),
                        max_device_bytes=max(m['deviceBytes'] for m in records))
            pairs=[(mean(x['times']),mean(y['times'])) for x,y in zip(c,d)]
            assert all(x>0 and y>0 for x,y in pairs)
            gain=stats([100*(x/y-1) for x,y in pairs])
            drop=stats([100*(1-y/x) for x,y in pairs])
            p95=[result[side]['ms'].get('p95') for side in ('C','D')]
            rise=100*(p95[1]/p95[0]-1) if p95[0] and p95[1] else None
            peak=[result[side]['wasm_peak_bytes']['median'] for side in ('C','D')]
            memory=100*(peak[1]/peak[0]-1) if peak[0] else None
            result.update(throughput_gain_pct=gain,latency_drop_pct=drop,p95_rise_pct=rise,
                          wasm_peak_rise_pct=memory,investigate=(
                              gain['median']< -PROTOCOL['throughput_regression_percent'] or
                              (rise is not None and rise>PROTOCOL['p95_regression_percent']) or
                              (memory is not None and memory>PROTOCOL['peak_regression_percent'])))
            rows[key]=result
    return dict(worst_throughput=min(rows,key=lambda k:rows[k]['throughput_gain_pct']['median']),
                investigate=[k for k,v in rows.items() if v['investigate']],cases=rows)


def execute(args,d):
    env=dict(os.environ)
    for k in ('AETHC','WEB_COMPILER','AETHER_SYSROOT','AETHER_PATH','AETHER_BACKEND',
              'AG_URL','AG_SHOTS','AW_BACKENDS','AW_SAMPLES','AW_CASES'):
        env.pop(k,None)
    scratch=d/'tmp'
    scratch.mkdir()
    env.update(PYTHONDONTWRITEBYTECODE='1',TMPDIR=str(scratch),TEMP=str(scratch),TMP=str(scratch),
               CLANG_MODULE_CACHE_PATH=str(scratch/'modules'))
    if env.get('PWROOT'):
        env['NODE_PATH']=str(Path(env['PWROOT'])/'node_modules')
    def run(name,*cmd,cwd=ROOT,extra=None):
        print(name,flush=True)
        with (d/(name+'.log')).open('wb') as log:
            subprocess.run(cmd,cwd=cwd,env={**env,**(extra or {})},stdout=log,stderr=subprocess.STDOUT,
                           check=True,timeout=900)
    client=args.consumer.resolve(strict=True)
    source=client/'src/main.aeth'
    assert not d.is_relative_to(client),'the client checkout is read-only'
    legacy=args.prior or client/'build/AetherGlass.html'
    legacy=legacy.resolve(strict=True) if args.prior or legacy.exists() else None
    roots={k:v.resolve(strict=True) for k,v in [('A',args.historical),('C',args.frozen),('D',args.candidate)] if v}
    ctx=dict(schema=1,host=platform.platform(),node=subprocess.check_output(['node','-v'],text=True).strip(),
             protocol=checksum(HERE/'protocol.json'),consumer=fingerprint(client),
             prior_sha256=checksum(legacy) if legacy else None,programs={},
             scripts={p.name:checksum(p) for p in [HERE/'web.mjs',Path(__file__),WEB/'compare041.mjs',
                                                  WEB/'sdk.cjs',WEB/'quantum.mjs']})
    for var,default in [('AETHER_WEB_CC','clang'),('AETHER_WEB_LD','wasm-ld'),('CC','clang')]:
        tool=os.getenv(var,default)
        ctx[var]=subprocess.check_output([tool,'--version'],text=True).splitlines()[0]
    labs,glass={},{}
    for key,root in roots.items():
        kit=kit_info(root)
        ctx['programs'][key]=kit
        out=d/key
        out.mkdir()
        pack=[sys.executable,'-B',root/'scripts/aether-web.py','--compiler',root/'aethc-native']
        if key!='A':
            lab_source=ROOT/'examples/web/lab.aeth'
            lab=args.lab_c if key=='C' else args.lab_d
            if lab:
                lab=lab.resolve(strict=True)
            else:
                lab=out/'lab'
                run(key+'-lab',*pack,lab_source,'--profile','quantum','--ui',lab_source.with_suffix(''),
                    '--out-dir',lab)
            kit['lab']=package(lab,lab_source,'quantum',kit)
            kit['lab']['prebuilt']=bool(args.lab_c if key=='C' else args.lab_d)
            labs[key]=str(lab)
            native=out/'lab-native'
            run(key+'-lab-reference',*pack,lab_source,'--target','native','-o',native)
            kit['reference']=checksum(native)
            run(key+'-quantum','node',WEB/'quantum.mjs',lab,native,out/'quantum.json')
        build=out/'build'
        build.mkdir()
        glass[key]=str(build)
        app=[*pack,source,'-I',source.parent]
        run(key+'-glass',*app,'--ui',client/'ui','--scalar-only','--out-dir',build/'web',
            '--single-file','-o',build/'client.html')
        run(key+'-glass-reference',*app,'--target','native','-o',build/'native')
        kit['glass']=package(build/'web',source,'plain',kit)
        kit['glass_reference']=checksum(build/'native')
        # The public test imports ../build/web/core.mjs and writes beneath build/.
        # Preserve those paths in the isolated output; never invoke tools/build.py.
        (out/'tests').mkdir()
        for filename in ('core.mjs','ui.cjs'):
            shutil.copyfile(client/'tests'/filename,out/'tests'/filename)
            assert checksum(out/'tests'/filename)==ctx['consumer']['files']['tests/'+filename]
        run(key+'-glass-core','node','tests/core.mjs',cwd=out)
        kit['client_checks']=json.loads((d/(key+'-glass-core.log')).read_bytes())
        assert kit['client_checks']['passed'] and kit['client_checks']['nativeFrames']==18
        dump(d/'context.json',ctx)
    gate=d/'input.json'
    dump(gate,dict(labs=labs,glass=glass,prior=str(legacy) if legacy else None))
    run('lifecycle','node',HERE/'web.mjs',gate,d/'checks.json')
    if args.browser:
        for side in ('C','D'):
            run(side+'-sdk','node',WEB/'sdk.cjs',labs[side],d/(side+'-sdk.json'),
                extra=dict(ENGINES='chromium',REQUIRE_GPU='chromium'))
            sdk,=json.loads((d/(side+'-sdk.json')).read_bytes())
            assert sdk['engine']=='chromium' and sdk['gpu']['isFallbackAdapter'] is False
            assert sdk['workers']['selected']=='threads' and sdk['recovery']['fallback']
        for side in glass:
            run(side+'-ui','node','tests/ui.cjs','chromium',cwd=d/side,
                extra=dict(AG_URL=(Path(glass[side])/'client.html').as_uri()))
    if args.bench:
        raw={'node':d/'node.json','glass':d/'frames.json'}
        if args.browser:
            raw['browser']=d/'browser.json'
        for mode,file in raw.items():
            if mode=='glass':
                run('frames','node',HERE/'web.mjs',gate,file,'--bench')
            else:
                run(mode,'node',WEB/'compare041.mjs',labs['C'],labs['D'],file,
                    *(['--browser'] if mode=='browser' else []),
                    extra={'AW_SAMPLES':'180'} if args.tails else {})
        dump(d/'summary.json',summarize(raw))
    assert fingerprint(client)==ctx['consumer']
    if legacy:
        assert checksum(legacy)==ctx['prior_sha256']
    dump(d/'complete.json',dict(client_unchanged=True,original_page_tested=bool(legacy),
         browser=args.browser,bench=args.bench,tails=args.tails,tests=checksum(d/'checks.json'),
         context=checksum(d/'context.json')))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for arg in ('frozen','candidate','consumer','work-dir','historical','prior','lab-c','lab-d'):
        p.add_argument('--'+arg,type=Path,required=arg in ('frozen','candidate','consumer','work-dir'))
    p.add_argument('--browser',action='store_true',help='Chromium UI and SDK with required WebGPU')
    p.add_argument('--bench',action='store_true',help='interleaved C/D timing after correctness checks')
    p.add_argument('--tails',action='store_true',help='180 samples per Lab round to qualify p99')
    a=p.parse_args()
    if not __debug__ or (a.tails and not a.bench):
        p.error('use normal Python and --bench with --tails')
    if a.work_dir.resolve().is_relative_to(a.consumer.resolve()):
        p.error('choose output outside the consumer checkout')
    a.work_dir.mkdir(parents=True,exist_ok=True)
    d=Path(tempfile.mkdtemp(prefix='web-',dir=a.work_dir.resolve()))
    print(d,flush=True)
    execute(a,d)


if __name__=='__main__':
    main()
