"""Offline public ACVP cases for the OpenSSL-backed Aether provider.

--sources DIR optionally verifies the excerpts against already downloaded
DIR/<revision>/<folder>/{prompt.json,expectedResults.json}. Each original
URL prefix and SHA-256 is in pqkat.json alongside the full NIST notice.
No signing or decapsulation keys, CMS or certification checks.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import tempfile

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
FIXTURE=HERE/'pqkat.json'
PIN='f8289f34f4c7522565e97a2fd97463342d9648b4a5aa7988181a823317d8f795'


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def verify_sources(c,root):
    base=root/c['revision']/c['folder']
    for file,field in [('prompt.json','input'),('expectedResults.json','answer')]:
        data=(base/file).read_bytes()
        assert sha256(data).hexdigest()==c['sha256'][file],(base,file)
        doc=json.loads(data)
        group,=[g for g in doc['testGroups'] if g['tgId']==c['tgId']]
        assert doc['isSample']==c['isSample']
        if field=='input':
            if c['tgId']==3:
                assert (group['parameterSet'],group['signatureInterface'],group['preHash'])==(
                    'ML-DSA-65','external','pure')
            else:
                assert (group['parameterSet'],group['function'])==('ML-KEM-768','encapsulation')
        row,=[v for v in group['tests'] if v['tcId']==c['tcId']]
        assert row==dict(tcId=c['tcId'],**c[field]),(base,file,c['tcId'])


def prepare(work,sources):
    data=FIXTURE.read_text(encoding='utf-8')
    assert sha256(data.encode()).hexdigest()==PIN,'public fixture digest changed'
    cases=json.loads(data)['cases']
    assert [(c['tgId'],c['tcId']) for c in cases]==[(3,35),(3,40),(2,26)]
    for c in cases:
        if sources:
            verify_sources(c,sources)
        if c['tgId']==3:
            assert c['answer']=={'testPassed':c['tcId']==35} and c['input']['context']==''
            fields={'pk':1952,'signature':3309,'message':1554 if c['tcId']==35 else 909}
            suffix=str(c['tcId'])
        else:
            fields={'ek':1184,'m':32,'c':1088,'k':32}
            suffix=''
        values={**c['input'],**c['answer']}
        for name,n in fields.items():
            value=bytes.fromhex(values[name])
            assert len(value)==n
            (work/(name+suffix)).write_bytes(value)
    return [{k:c[k] for k in ('url','sha256','tgId','tcId')} for c in cases]


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('compiler','libcrypto','work-dir','sources'):
        p.add_argument('--'+name,type=Path,required=name!='sources')
    p.add_argument('--backend',choices=('llvm','c'),default='llvm')
    a=p.parse_args()
    if not __debug__:
        p.error('use normal Python without -O')
    compiler=a.compiler.resolve(strict=True)
    library=a.libcrypto.resolve(strict=True)
    src=HERE/'pqkat.aeth'
    a.work_dir.mkdir(parents=True,exist_ok=True)
    env=dict(os.environ)
    for name in ('AETHER_PATH','AETHER_SYSROOT','AETHER_BACKEND','AETHC'):
        env.pop(name,None)
    with tempfile.TemporaryDirectory(dir=a.work_dir.resolve()) as folder:
        w=Path(folder)
        cases=prepare(w,a.sources)
        exe=w/('pqkat.exe' if os.name=='nt' else 'pqkat')
        subprocess.run([compiler,'build',src,'--sysroot',ROOT,'-I',ROOT/'examples/security',
                        '--backend',a.backend,'-O2','--link-object',library,'-o',exe],
                       env=env,check=True,timeout=120)
        result=subprocess.run([exe],cwd=w,capture_output=True,timeout=15)
        version=result.stdout.decode().strip()
        if result.returncode==77:
            print('OpenSSL provider does not expose the requested key type')
            raise SystemExit(77)
        if result.returncode or not version:
            raise RuntimeError(('ACVP provider verification failed',result.returncode))
        record=dict(compiler=digest(compiler),library=digest(library),version=version,backend=a.backend,
                    executable=digest(exe),source=digest(src),provider=digest(ROOT/'stdlib/crypto_provider.aeth'),
                    fixture=PIN,checked_original_files=bool(a.sources),cases=cases,
                    ml_dsa_65=dict(pure_empty_context=True,accepted=[35],rejected=[40]),
                    ml_kem_768=dict(encapsulation=26,ciphertext_bytes=1088,shared_output_bytes=32),
                    cms='not exercised',certification=False)
    report=a.work_dir/'pqkat-report.json'
    report.write_text(json.dumps(record,indent=2)+'\n')
    print(version,a.backend,'ACVP ML-DSA-65 35/40 and ML-KEM-768 26 passed',report)


if __name__=='__main__':
    main()
