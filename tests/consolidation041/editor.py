"""Interactive native LSP checks. --bench interleaves fresh servers by arm.
Measure stdio from writing the preframed request through reading its final body.
Use a separate, untimed run for RSS snapshots (--curve). No workspace install.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import threading
import time

from cpu import HERE, PROTOCOL, checksum, compare, dump, identity, stats
from editor_parity import RECORD, Requests, frame, labels, points_to, pos, span


def notification(method, path, **fields):
    return dict(method='textDocument/'+method, params=dict(textDocument=dict(uri=path.as_uri(),**fields)))


def change(path,version,edits):
    msg=notification('didChange',path,version=version)
    msg['params']['contentChanges']=edits
    return msg


class Server:
    def __init__(self,compiler,work,timed=False,curve=False):
        self.compiler,self.work=compiler,work
        self.timed,self.curve=timed,curve
        self.ns,self.memory,self.digest={},[],sha256()
        self.ident=1

    def __enter__(self):
        self.p=subprocess.Popen([self.compiler,'lsp'],cwd=self.work,stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        self.timer=threading.Timer(120,self.p.kill)
        self.timer.start()
        return self

    def __exit__(self,kind,_,tb):
        try:
            if kind:
                self.p.kill()
                self.p.wait()
                return
            reply=self.exchange('shutdown',dict(id=0,method='shutdown'))
            assert reply['id']==0 and reply['result'] is None
            self.p.stdin.write(frame(dict(method='exit')))
            self.p.stdin.close()
            if hasattr(os,'wait4'):
                _,status,usage=os.wait4(self.p.pid,0)
                self.p.returncode=os.waitstatus_to_exitcode(status)
                self.peak=usage.ru_maxrss*(1 if sys.platform=='darwin' else 1024)
            else:
                self.p.wait()
                self.peak=None
            errors=self.p.stderr.read()
            assert self.p.returncode==0 and not errors and not self.p.stdout.read(),errors[:400]
        finally:
            self.timer.cancel()
            if self.p.returncode is None:
                self.p.kill()
                self.p.wait()
            for stream in (self.p.stdin,self.p.stdout,self.p.stderr):
                stream.close()

    def snapshot(self,phase):
        if self.curve:
            kib=int(subprocess.check_output(['ps','-p',str(self.p.pid),'-o','rss=']))
            self.memory.append([phase,kib*1024])

    def exchange(self,phase,msg):
        payload=frame(msg)
        start=time.perf_counter_ns() if self.timed else 0
        self.p.stdin.write(payload)
        self.p.stdin.flush()
        header=self.p.stdout.readline()
        assert header.startswith(b'Content-Length: ') and self.p.stdout.readline()==b'\r\n',header
        size=int(header.split(b':')[1])
        assert 0<size<=64*1024*1024
        data=self.p.stdout.read(size)
        if self.timed:
            self.ns.setdefault(phase,[]).append(time.perf_counter_ns()-start)
        assert len(data)==size
        result=json.loads(data)
        assert result.get('jsonrpc')=='2.0' and 'error' not in result,(phase,str(result)[:300])
        if 'id' in msg:
            assert result['id']==msg['id']
        if phase!='initialize':
            self.digest.update(data)
        return result

    def start(self,path,text):
        reply=self.exchange('initialize',dict(id=1,method='initialize',params=dict(
            rootUri=self.work.as_uri(),capabilities={})))
        assert reply['result']['capabilities']['positionEncoding']=='utf-16'
        self.p.stdin.write(frame(dict(method='initialized',params={})))
        self.p.stdin.flush()
        self.snapshot('ready')
        self.diagnostics('open',notification('didOpen',path,languageId='aether',version=1,text=text))
        self.snapshot('open')

    def diagnostics(self,phase,msg,broken=False):
        reply=self.exchange(phase,msg)
        assert reply['method']=='textDocument/publishDiagnostics'
        assert reply['params']['uri']==msg['params']['textDocument']['uri']
        errors=[v for v in reply['params']['diagnostics'] if v['severity']==1]
        assert len(errors)==int(broken),(phase,errors[:2])

    def query(self,phase,method,path,position=None):
        self.ident+=1
        msg=notification(method,path)
        if position is not None:
            msg['params']['position']=position
        return self.exchange(phase,dict(msg,id=self.ident))

    def complete(self,phase,path,text,field,other='capacity'):
        reply=self.query(phase,'completion',path,pos(text,field+'+'))
        labels({self.ident:reply},self.ident,{field:5,other:5})

    def result(self):
        return dict(ns=self.ns,peak_bytes=self.peak,rss_curve_bytes=self.memory,
                    response_sha256=self.digest.hexdigest())


def fixture(root,functions,modules,width):
    root.mkdir()
    imports,terms=[],[]
    for n in range(modules):
        name=f'chunk{n:03}'
        imports.append('use '+name+';\n')
        terms.append(f'{name}::helper00000()')
        (root/(name+'.aeth')).write_text(''.join(
            f'pub fn helper{i:05}()->i32{{return {i};}}\n' for i in range(width)))
    text=''.join(imports)+'struct Packet {size:i32,capacity:i32}\r\n'
    text+=''.join(f'fn item{i:05}()->i32{{return {i};}}\n' for i in range(functions))
    text+='fn main()->i32{let p:Packet=Packet{size:7,capacity:1};/*🌱*/return p.size+'
    text+='+'.join(terms+['0'])+';}\n'
    path=root/'main.aeth'
    path.write_bytes(text.encode())
    return path,text


def exercise(compiler,source,functions,steps,timed=False,curve=False):
    path,initial=source
    with Server(compiler,path.parent,timed,curve) as server:
        text,field=initial,'size'
        server.start(path,text)
        reply=server.query('symbols','documentSymbol',path)
        entries=reply['result']
        names={entry['name'] for entry in entries}
        assert {f'item{i:05}' for i in range(functions)}<=names and {'main','Packet','size'}<=names
        spans={json.dumps(e['range'],sort_keys=True) for e in entries}
        assert len(spans)==len(entries)
        server.snapshot('indexed')
        server.complete('first_completion',path,text,field)
        for i in range(steps):
            new='bits' if field=='size' else 'size'
            edits=[dict(range=span(text,field+after,4),text=new) for after in (':i32',':7','+')]
            server.diagnostics('incremental',change(path,i+2,edits))
            text,field=text.replace(field,new),new
            server.complete('completion',path,text,field)
            server.complete('repeat_completion',path,text,field)
            reply=server.query('definition','definition',path,pos(text,field+'+'))
            points_to({server.ident:reply},server.ident,path,text,field+':i32',4)
            if i==0 or (i+1)%max(1,steps//8)==0:
                server.snapshot('edit-'+str(i+1))
        # Diagnostics on the damaged buffer and its repair must not see the old graph.
        where=span(text,field+'+',4)
        server.diagnostics('broken',change(path,steps+2,[dict(range=where,text='gone')]),True)
        server.diagnostics('repair',change(path,steps+3,[dict(range=where,text=field)]))
        # An older complete replacement must leave the latest version intact.
        server.diagnostics('stale',change(path,steps+2,[dict(text='fn bad(')]))
        server.complete('recovered',path,text,field)
        server.diagnostics('save',notification('didSave',path))
        server.complete('saved',path,text,field)
        server.diagnostics('close',notification('didClose',path))
        server.snapshot('closed')
        disk=initial.replace('size','kind')
        path.write_bytes(disk.encode())
        server.complete('closed_disk',path,disk,'kind')
        path.write_bytes(initial.encode())
        server.diagnostics('reopen',notification('didOpen',path,languageId='aether',version=1,text=initial))
        server.complete('reopened',path,initial,'size')
        server.snapshot('reopened')
        other=path.parent/'other.aeth'
        other.write_bytes(disk.encode())
        server.complete('other',other,disk,'kind')
        server.complete('original',path,initial,'size')
    assert path.read_bytes()==initial.encode()
    return server.result()


def external(compiler,work):
    work.mkdir(exist_ok=True)
    lib=work/'lib.aeth'
    path=work/'root.aeth'
    initial='pub struct Packet {size:i32,capacity:i32}\n'
    text='use lib::Packet;\nfn read(p:&Packet)->i32{return p.size+1;}\nfn main()->i32{return 0;}\n'
    path.write_text(text)
    lib.write_text(initial)
    with Server(compiler,work) as server:
        server.start(path,text)
        server.complete('before',path,text,'size')
        # This edit occurs outside the client. No didSave or didChange notification.
        lib.write_text(initial.replace('capacity','mass'))
        server.complete('disk_change',path,text,'size','mass')
        lib.write_text(initial)
        server.complete('disk_restore',path,text,'size')
    return server.result()


def collision(compiler,work):
    # Same column, exactly 1024 lines apart. Also enter and leave a second overlay.
    work.mkdir()
    src='fn first()->i32{return 1;}'+'\n'*1024+'fn second()->i32{return 2;}\n'+RECORD
    req=Requests(work/'collision.aeth',src)
    req.ask(2,'documentSymbol','first')
    aux=work/'other.aeth'
    aux.write_text('fn other()->i32{return 1;}\n')
    req.messages.append(notification('didOpen',aux,languageId='aether',version=1,text=aux.read_text()))
    req.ask(3,'completion','长度+长度')
    req.messages.append(notification('didClose',aux))
    req.ask(4,'documentSymbol','first')
    req.ask(5,'completion','长度+长度')
    replies,diags=req.run(compiler)
    assert not any(diags)
    for ident in (3,5):
        labels(replies,ident,{'长度':5,'capacity':5,'total':2})
    entries=replies[2]['result']
    assert entries==replies[4]['result'] and {'first','second'}<={v['name'] for v in entries}
    return entries


def summarize(rows):
    arms=rows[0]['results']
    first=next(iter(arms.values()))
    result={'phases':{},'peak_bytes':{}}
    for key in arms:
        peaks=[row['results'][key]['peak_bytes'] for row in rows]
        if None not in peaks:
            result['peak_bytes'][key]=stats(peaks)
    for phase in first['ns']:
        measurements={}
        for key in arms:
            groups=[r['results'][key]['ns'][phase] for r in rows]
            measurements[key]=dict(ns=stats([t for group in groups for t in group]),
                                   means=[sum(group)/len(group) for group in groups],peak_bytes=None)
        result['phases'][phase]=dict(arms=measurements)
        if 'C' in arms and 'D' in arms:
            result['phases'][phase]['CD']=compare(measurements,'C','D')
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--frozen',type=Path,required=True,help='kit directory or native LSP executable')
    parser.add_argument('--candidate',type=Path)
    parser.add_argument('--work-dir',type=Path,required=True)
    parser.add_argument('--bench',action='store_true')
    parser.add_argument('--curve',action='store_true')
    parser.add_argument('--pairs',type=int,default=PROTOCOL['target_pairs'])
    parser.add_argument('--steps',type=int,default=16)
    parser.add_argument('--functions',type=int,default=1200)
    parser.add_argument('--modules',type=int,default=8)
    parser.add_argument('--width',type=int,default=128)
    a=parser.parse_args()
    if not __debug__ or not (1<=a.pairs<=40 and 1<=a.steps<=512 and 1<=a.functions<=8192
                            and 1<=a.modules<=32 and 1<=a.width<=1024):
        parser.error('use Python without -O and a bounded editor workload')
    a.work_dir.mkdir(exist_ok=True,parents=True)
    d=Path(tempfile.mkdtemp(dir=a.work_dir.resolve(),prefix='editor-'))
    print(d,flush=True)
    tools={}
    for key,root in [('C',a.frozen),('D',a.candidate)]:
        if root:
            tool=(root/'aethc-native' if root.is_dir() else root).resolve(strict=True)
            tools[key]=tool
    rounds=a.pairs if a.bench else 1
    meta=dict(schema=1,host=platform.platform(),script=checksum(__file__),
              protocol=checksum(HERE/'protocol.json'),pairs=rounds,steps=a.steps,bench=a.bench,curve=a.curve,
              programs={k:identity(v) if v.name=='aethc-native' else dict(sha256=checksum(v))
                        for k,v in tools.items()},cases={})
    cases={}
    for name,modules in [('single',0),('project',a.modules)]:
        path,text=fixture(d/name,a.functions,modules,a.width)
        files=list(path.parent.glob('*.aeth'))
        meta['cases'][name]=dict(main_bytes=len(text.encode()),functions=a.functions,
                                 modules=modules,width=a.width,project_bytes=sum(x.stat().st_size for x in files),
                                 source={x.name:checksum(x) for x in files})
        cases[name]=(path,text)
    dump(d/'context.json',meta)
    summary={}
    symbols=[collision(tool,d/('collision-'+key)) for key,tool in tools.items()]
    assert all(items==symbols[0] for items in symbols)
    disk={key:external(tool,d/'dependency') for key,tool in tools.items()}
    assert len({v['response_sha256'] for v in disk.values()})==1
    dump(d/'dependency.json',disk)
    with (d/'raw.jsonl').open('w') as raw:
        for index,(name,src) in enumerate(cases.items()):
            rows=[]
            expected=None
            for n in range(rounds):
                order=list(tools)
                if (index+n)%2:
                    order.reverse()
                results={k:exercise(tools[k],src,a.functions,a.steps,a.bench) for k in order}
                row=dict(case=name,round=n,order=order,results=results)
                raw.write(json.dumps(row,separators=(',',':'))+'\n')
                raw.flush()
                for result in results.values():
                    if expected is None:
                        expected=result['response_sha256']
                    assert result['response_sha256']==expected,(name,n,'LSP reply changed')
                rows.append(row)
            summary[name]=summarize(rows)
            summary[name]['response_sha256']=expected
            dump(d/'summary.json',summary)
            print('checked',name,rounds,'rounds',flush=True)
    if a.curve:
        curves={}
        for name,src in cases.items():
            curves[name]={k:exercise(v,src,a.functions,a.steps,curve=True) for k,v in tools.items()}
            assert all(v['response_sha256']==summary[name]['response_sha256'] for v in curves[name].values())
        dump(d/'curve.json',curves)


if __name__=='__main__':
    main()
