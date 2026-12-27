#!/usr/bin/env python3
"""Serial POSIX SDK bootstrap audit. Default only reads receipts, no compiler execution."""
import argparse, gzip, hashlib, json, os, shutil, subprocess, sys, tempfile
from pathlib import Path

sys.dont_write_bytecode=True
def require(ok, message):
    if not ok: raise RuntimeError(message)

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def data(p):
    return json.loads(p.read_bytes())

def fingerprint(p):
    return dict(sha256=sha(p), bytes=p.stat().st_size)

def validate_sdk(sdk):
    m=data(sdk/'manifest.json')
    a={v['name']: v for v in m['artifacts']}
    r=m['regular_compiler']
    expected={'aethc':m['bootstrap']['llvm']['seed'], 'aethc-c':m['bootstrap']['c']['seed'],
              'aethc-core':r['seed_sha256'], 'aethc-native':r['executable_sha256']}
    require(r['entry']=='src_aether/core/aethc.aeth' and r['backend']=='llvm','unexpected regular entry/backend')
    require(expected['aethc-core']==m['bootstrap']['llvm']['stage4'],'Core seed / LLVM-seeded stage4')
    for name,digest in expected.items():
        require(sha(sdk/name)==digest==a[name]['sha256'], 'compiler hash '+name)
    paths={p.relative_to(sdk).as_posix() for p in (sdk/'src_aether/core').glob('*.aeth')}
    require(paths=={n for n in a if n.startswith('src_aether/core/') and n.endswith('.aeth')},'Core source inventory')
    recorded={n:a[n]['sha256'] for n in paths}
    for n in ('stdlib/native_cc.aeth','stdlib/native_image.aeth'):
        recorded[n]=m['stdlib']['files'][n]
    for n,digest in recorded.items(): require(sha(sdk/n)==digest, 'SDK source '+n)
    return m,recorded,dict(root=str(sdk),commit=m['source_commit'],manifest=sha(sdk/'manifest.json'),
                           compilers=expected,version=m['version'],toolchain=m['toolchain'],source_count=len(recorded))

def receipts(sdk,package,m,files):
    proof={}
    for backend in ('c','llvm'):
        spec=m['bootstrap'][backend]
        base=package/('bootstrap-'+backend)
        require(spec['results']==f'bootstrap-{backend}/results.json','receipt location')
        d=data(base/'results.json')
        meta=d['metadata']
        require(meta['complete'] and meta['backend']==backend and meta['core_commit']==m['source_commit']
                and meta['seed_sha256']==spec['seed'] and meta['source_modules']==files, 'source/seed '+backend)
        require(meta['source_sha256']==files['src_aether/core/main.aeth'], 'main source digest')
        checks={r['name']:r for r in d['checks']}
        required={'seed-build-stage1','stage4-check-self','three-generations-byte-identical','semantic-corpus-stage2',
                  'module-projects-stage2','sanitized-self-identical','semantic-corpus-sanitized',
                  'module-projects-sanitized','no-external-aethc-called'}
        require(len(d['checks'])==spec['checks'] and required<=checks.keys() and all(r['passed'] for r in d['checks']),
                'incomplete package checks '+backend)
        for stage in ['stage1','stage2','stage3','stage4','stage2.c','stage3.c','stage4.c']:
            require(fingerprint(base/stage)==meta['artifacts'][stage],backend+' '+stage)
        c=m['core_generated_c_sha256']
        require(all(meta['artifacts'][f'stage{i}.c']['sha256']==c for i in (2,3,4))
                and checks['three-generations-byte-identical']['c_sha256']==c
                and meta['artifacts']['stage4']['sha256']==spec['stage4'], 'C fixed point '+backend)
        proof[backend]=dict(checks=len(d['checks']),stage4=spec['stage4'],generated_c=c,receipt=sha(base/'results.json'))
    regular=data(package/'regular-bootstrap.json')
    commands=regular.pop('commands')
    require(regular==m['regular_compiler'] and len(commands)==7 and
            [Path(c[0]).name for c in commands]==['aethc-core','stage1','stage1','stage2','stage1','stage2','stage2']
            and [c[2] for c in commands[2:6]]==['--emit-c','--emit-c','--emit-llvm','--emit-llvm'],
            'regular bootstrap receipt')
    proof['regular']=regular
    return proof

def run(cmd,tag, *, expect=(0,),timeout=120,env=None):
    cmd=list(map(str,cmd))
    p=subprocess.run(cmd,cwd=out,env=env or clean,capture_output=True,timeout=timeout)
    report['commands'].append(dict(tag=tag,argv=cmd,rc=p.returncode))
    if p.returncode not in expect or tag.startswith('suite-'):
        (out/(tag+'.stdout')).write_bytes(p.stdout)
        (out/(tag+'.stderr')).write_bytes(p.stderr)
    require(p.returncode in expect,f'{tag}: exit {p.returncode}, see {out}')
    return p

def check_emit(compiler,sdk,meta,tag):
    result={}
    for fmt,ext in [('c','c'),('llvm','ll')]:
        dst=out/f'{tag}.{ext}'
        run([compiler,sdk/meta['entry'],'--emit-'+fmt,'--sysroot',sdk,'-o',dst],tag+'-'+ext)
        result[ext]=fingerprint(dst)
        require(result[ext]==meta['fixed_point'][ext], f'{tag} emitted {ext} differs from same-source package')
    return result

def emit():
    r=check_emit(sdk/'aethc-native',sdk,manifest['regular_compiler'],'installed-native')
    for fmt,ext in [('c','c'),('llvm','ll')]:
        dst=out/('installed-core.'+ext)
        run([sdk/'aethc-core',sdk/'src_aether/core/main.aeth','--emit-'+fmt,'--sysroot',sdk,'-o',dst],'installed-core-'+ext)
        r['core-'+ext]=fingerprint(dst)
    require(r['core-c']['sha256']==manifest['core_generated_c_sha256'],'installed Core C fixed point')
    return r

def llvm():
    for n,digest in source.items(): require(sha(repo/n)==digest,'LLVM harness repo vs SDK differs '+n)
    work=out/'llvm-chain'
    run([sys.executable,'-B',repo/'tests/bootstrap_llvm.py','--compiler',sdk/'aethc-core',
         '--cc',cc,'--work-dir',work],'suite-llvm',timeout=1800)
    d=data(work/'results.json')
    md=d['metadata']
    checks={x['name']:x for x in d['checks']}
    require(md['complete'] and md['seed_sha256']==sha(sdk/'aethc-core') and all(x['passed'] for x in d['checks'])
            and md['source_files']=={Path(k).name:h for k,h in source.items()},'LLVM chain provenance')
    require({'llvm-three-generations-identical','c-backend-roundtrip-identical','no-external-rust-compiler',
             'sanitized-llvm-identical','llvm-module-projects'}<=checks.keys(),'LLVM chain missing checks')
    ir=sha(work/'stage2.ll')
    require(all(sha(work/n)==ir for n in ('stage3.ll','stage4.ll','sanitized.ll')), 'LLVM generations')
    require(all(sha(work/n)==manifest['core_generated_c_sha256'] for n in ('roundtrip.c','stage1.c','current-generation.c')),
            'LLVM-to-C roundtrip')
    if 'emit' in report: require(ir==report['emit']['core-ll']['sha256'],'installed Core vs LLVM chain')
    return dict(checks=len(d['checks']),ir=ir,receipt=sha(work/'results.json'))

def compiler_matrix():
    # The C-only seed must not be asked to lower LLVM.
    tools={'seed':sdk/'aethc','seed-c':sdk/'aethc-c','core':sdk/'aethc-core','native':sdk/'aethc-native'}
    c4=package/'bootstrap-c/stage4'
    if sha(c4)!=sha(tools['core']): tools['c-stage4']=c4
    return tools

def diff():
    from quality_data import frontend, arithmetic
    tools=compiler_matrix()
    info={'tools':{k:sha(v) for k,v in tools.items()}, 'seed':args.seed,'rounds':args.rounds,
          'c_stage4_same_as_installed_core':'c-stage4' not in tools,'frontend':[],'arithmetic':{}}
    report['diff']=info
    previous={}
    if (args.seed,args.rounds)==(20261226,32):
        archive=repo/'docs/results/engineering04/raw/quality-final.json.gz'
        baseline=json.loads(gzip.decompress(archive.read_bytes()))
        previous={c['name']:c for c in baseline['corpus'] if c['domain']=='frontend'}
        require(len(previous)==43, 'archived frontend fixture count')
        info['quality_archive']=sha(archive)
    case_dir=out/'corpus'
    case_dir.mkdir()
    for name,body,expected in frontend(repo,args.seed,args.rounds):
        src=case_dir/name
        src.write_bytes(body)
        codes={}
        for label,exe in tools.items():
            p=run([exe,'check',src,'--sysroot',sdk,'--error-format','json'],label+'-'+name,expect=(0,1),timeout=30)
            codes[label]=p.returncode
            if p.returncode:
                (case_dir/(name+'.'+label+'.err')).write_bytes(p.stderr)
                failure=json.loads(p.stderr or p.stdout)
                require(failure.get('severity')=='error' and failure.get('code'), f'unclean rejection {name} {label}')
        info['frontend'].append(dict(name=name,sha256=sha(src),expected=expected,codes=codes))
        if previous:
            old=previous[name]
            require(old['input_sha256']==sha(src) and not old['failure'] and
                    (old['observed'][0]=='accepted')==(codes['seed']==0), 'archived corpus drift '+name)
        require(len(set(codes.values()))==1 and (expected is None or codes['seed']==int(not expected)),
                f'frontend {name}: {codes}, oracle {expected}')
    body,oracle=arithmetic(args.seed,args.rounds*8)
    src=case_dir/'reference.aeth'
    src.write_bytes(body)
    (case_dir/'oracle.txt').write_bytes(oracle)
    info.update(input=sha(src),oracle=sha(case_dir/'oracle.txt'),samples=args.rounds*8)
    if previous:
        require(len(info['frontend'])==len(previous) and info['input']==baseline['arithmetic']['input']
                and info['oracle']==baseline['arithmetic']['expected'], 'arithmetic reference mismatch')
    for label,exe in tools.items():
        for backend in (['c'] if label=='seed-c' else ['c','llvm']):
            tag=label+'-'+backend
            generated=case_dir/(tag+('.c' if backend=='c' else '.ll'))
            binary=case_dir/tag
            run([exe,'build',src,'--sysroot',sdk,'--backend',backend,'--emit-'+backend,'-O0','-o',generated],tag+'-emit')
            run([cc,'-O2',generated,'-lm','-o',binary],tag+'-link')
            p=run([binary],tag+'-run')
            (case_dir/(tag+'.stdout')).write_bytes(p.stdout)
            require(p.stdout==oracle and not p.stderr,'arithmetic mismatch '+tag)
            info['arithmetic'][tag]=sha(generated)
    for fmt in ('c','llvm'):
        require(info['arithmetic']['core-'+fmt]==info['arithmetic']['native-'+fmt],fmt+' emitter disagreement')
    return info

def changes():
    suite=repo/'tests/consolidation041'
    runner=[sys.executable,'-B']
    def test(label,script,*tail):
        run([*runner,script,*tail,'--work-dir',out], 'suite-'+label, timeout=900)
    test('diagnostics',suite/'diagnostics.py','--compiler',sdk/'aethc-native','--seed',sdk/'aethc')
    d=data(next(out.glob('diagnostics-*/results.json')))
    require(len(d['results'])==72 and d['rejected']==52 and d['edits']==18,'diagnostic coverage')
    test('records',suite/'closure_records.py','--native',sdk/'aethc-native','--seed',sdk/'aethc',
         '--sysroot',sdk,*(['--execute'] if args.execute_records else []))
    records=data(next(out.glob('records-*/records.json')))
    require(len(records)==132,'record coverage')
    if args.execute_records:
        require(sum('ran' in row for row in records)==48,'record execution coverage')
    # closure_returns.py derives sysroot from its own path. Give it an SDK-only
    # root, with copies of the exact test harness and fixtures it expects.
    stage=out/'return-root'
    sub=stage/'tests/consolidation041'
    sub.mkdir(parents=True)
    (stage/'stdlib').symlink_to(sdk/'stdlib',target_is_directory=True)
    (stage/'tests/regressions').symlink_to(repo/'tests/regressions',target_is_directory=True)
    for name in ('closure_returns.py','secret_scope.aeth'): shutil.copyfile(suite/name,sub/name)
    test('returns',sub/'closure_returns.py','--compiler',sdk/'aethc','--compiler',sdk/'aethc-native')
    require('96/96' in (out/'suite-returns.stdout').read_text(),'return coverage')
    result=dict(archive=d['archive'],cli=len(d['results']),edits=d['edits'],rejected=d['rejected'],
                records=len(records),executions=2*sum('ran' in row for row in records),returns=96)
    if args.old:
        archive=data(repo/'docs/results/language04/attributes.json')
        mismatches=[]
        for case in archive['cases']:
            if case['file'] not in archive['remaining_code_or_span_differences']: continue
            path=out/case['file']
            path.write_text(case['source'])
            pair=[]
            for name in ('aethc-native','aethc'):
                p=run([old/name,'check','--error-format','json',path], 'before-'+name+'-'+path.name,expect=(1,))
                err=json.loads(p.stderr or p.stdout)
                loc=err['location']
                pair.append([1,err['code'],loc['start'],loc['end']])
            require(pair==case['diagnostics'][2:] and pair[0]!=pair[1],f'old diagnostics changed {path.name}: {pair}')
            mismatches.append(dict(file=path.name,before=pair,after=d['results'][path.name]))
        require(len(mismatches)==9,'old diagnostic differences')
        result['old_mismatches']=mismatches
    return result

def cross():
    require(args.old is not None,'cross requires --old')
    # Cross the seed with the other SDK's exact compiler source and libraries.
    # Compare outputs with the compiler corresponding to that source, not the seed.
    result={}
    for direction,builder,target,meta in [('old-new',old,sdk,manifest),('new-old',sdk,old,old_manifest)]:
        lanes=[('aethc-c' if b=='c' else 'aethc',b) for b in args.cross_backends]
        if args.cross_native: lanes.append(('aethc-native','llvm'))
        for name,backend in lanes:
            label=direction+'-'+name+'-'+backend
            exe=builder/name
            built=out/(label+'-stage1')
            driver=meta['regular_compiler']
            env={**clean,'CC':str(builder/'aether-cc'),'AETHER_IR_CC':str(builder/'aether-cc')}
            run([exe,'build',target/driver['entry'],'--backend',backend,'-O2','--sysroot',target,'-o',built],
                label+'-build',timeout=600,env=env)
            result[label]=dict(seed=sha(exe),source=meta['source_commit'],binary=sha(built),
                               outputs=check_emit(built,target,driver,label))
    return result

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ('sdk','package-work','work-dir'):
        parser.add_argument('--'+key,type=Path,required=True)
    parser.add_argument('--repo',type=Path,default=Path.cwd())
    parser.add_argument('--old',type=Path)
    parser.add_argument('--steps',nargs='+',choices=['emit','diff','changes','llvm','cross'],default=[])
    parser.add_argument('--execute-records',action='store_true')
    parser.add_argument('--cross-backends',nargs='+',choices=['llvm','c'],default=['llvm','c'])
    parser.add_argument('--cross-native',action='store_true',help='also build each peer from its counterpart native compiler')
    parser.add_argument('--rounds',type=int,default=32)
    parser.add_argument('--seed',type=int,default=20261226)
    args=parser.parse_args()
    if 'cross' in args.steps and not args.old: parser.error('cross requires --old')
    require(__debug__ and 1<=args.rounds<=1024,'run without -O, 1..1024 rounds')
    sdk,package,repo=(x.resolve(strict=True) for x in (args.sdk,args.package_work,args.repo))
    work=args.work_dir.resolve()
    require(all(not work.is_relative_to(p) for p in (repo,sdk,package) if p),'use a separate external work directory')
    if args.old:
        old=args.old.resolve(strict=True)
        require(not work.is_relative_to(old),'work directory inside old SDK')
    work.mkdir(parents=True,exist_ok=True)
    out=Path(tempfile.mkdtemp(prefix='sdk-bootstrap-',dir=work))
    print(out,flush=True)
    cc=sdk/'aether-cc'
    require(cc.is_file(),'macOS package missing aether-cc')
    clean={k:v for k,v in os.environ.items() if not k.startswith(('AETHER_','LLVM_SYS_','DYLD_','RUST','CARGO_'))
           and k not in ('AETHC','SEED','JXZ','PYTHONPATH','PYTHONOPTIMIZE','CPATH','LIBRARY_PATH','C_INCLUDE_PATH')}
    clean.update(TMPDIR=str(out),PYTHONDONTWRITEBYTECODE='1',CC=str(cc),AETHER_IR_CC=str(cc),
                 PATH='/usr/bin:/bin:/usr/sbin:/sbin')
    sys.path.insert(0,str(repo/'tests/engineering04'))
    report={'complete':False,'commands':[],'steps':args.steps}
    def save():
        (out/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    try:
        manifest,source,report['sdk']=validate_sdk(sdk)
        report['package']=receipts(sdk,package,manifest,source)
        if args.old:
            old_manifest,_,report['old']=validate_sdk(old)
        print('Package receipt and fixed-point evidence verified',flush=True)
        save()
        for name,func in [('emit',emit),('diff',diff),('changes',changes),('llvm',llvm),('cross',cross)]:
            if name in args.steps:
                report[name]=func()
                save()
                print(name,'passed',flush=True)
        report['complete']=True
    except Exception as e:
        report['error']=str(e)
        raise
    finally: save()
