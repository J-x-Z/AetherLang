"""Native LLVM cache invalidation, concurrent publishers and ABI fallback."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

from measure import ROOT,checksum,sample

SUMMARY=re.compile(rb"incremental units=(\d+) hits=(\d+) compiled=(\d+) jobs=(\d+) link=1")
DETAIL=re.compile(rb"^jxz: unit (\d+) ([\w-]+)$",re.M)

def parse(data):
    total,hits,compiled,jobs=map(int,SUMMARY.search(data).groups())
    detail=[(int(n),r.decode()) for n,r in DETAIL.findall(data)]
    assert total==hits+compiled and [n for n,r in detail]==list(range(1,total+1))
    assert sum(r=="hit" for n,r in detail)==hits
    return dict(total=total,hits=hits,compiled=compiled,jobs=jobs,reasons=[r for _,r in detail])

def run(a):
    work=a.work_dir.resolve()
    work.mkdir(exist_ok=True,parents=True)
    d=Path(tempfile.mkdtemp(prefix="cache Ω=",dir=work))
    project=d/"consumer"
    src=project/"src"
    src.mkdir(parents=True)
    exe=project/"target"/"calc"
    cache=project/"target/.jxz-llvm-v1"
    jxz=a.jxz.resolve()
    cc=Path(shutil.which(os.environ.get("CC","clang"))).absolute()
    env=dict(os.environ,AETHC=str(a.compiler.resolve()),AETHER_PATH=str(ROOT/"stdlib"),
             AETHER_BACKEND="llvm",CC=str(cc))
    def write(file,data):
        (src/file).write_text(data)
    def foreign(n):
        sample([cc,"-x","c","-c","-","-o",project/"foreign.o"],stdin=f"int extra(void){{return {n};}}\n".encode())
    (project/"Jxz.toml").write_text("""[package]
name = 'calc'
version = '1.0.0'
[build]
link_objects=['foreign.o']
""")
    write("main.aeth",r'''use ops::{value,pick};
use generated::generated;
extern "C"{fn extra()->i32;fn printf(s:*u8,...)->i32;}
const LOCAL:i32=5;
static mut TOTAL:i32=0;
fn remember(n:i32){TOTAL=n;}
fn helper()->i32{4}
fn main()->i32{
    remember(pick(11 as i32,14 as i32)+generated()+helper()+LOCAL);
    let narrow:u8=pick(2 as u8,3 as u8);
    printf("value=%d\n",TOTAL+(narrow as i32)+value(4)+extra());
    0
}
''')
    write("generated.aeth","pub fn generated()->i32{7}\n")
    write("ops.aeth","pub fn value(x:i32)->i32{(x as i32)+2}\npub fn pick<T>(a:T,b:T)->T{a}\n")
    foreign(10)
    rows=[]
    def edit(name,s,t):
        file=src/name
        old=file.read_text()
        assert old.count(s)==1
        file.write_text(old.replace(s,t))
    def check(name,value,reason=None,*,release=False,extra=None,min_hits=0,misses=None):
        local={**env,**(extra or {})}
        flags=["--release"] if release else []
        cmd=[jxz,"build","--frozen",*flags]
        log,meta=sample([*cmd,"--incremental","--jobs=3","--explain"],cwd=project,env=local)
        data=parse(log)
        if reason:assert reason in data["reasons"],(name,data)
        if misses is not None:assert data["compiled"]==misses,(name,data)
        assert data["hits"]>=min_hits and data["jobs"]==3,(name,data)
        inc=checksum(exe)
        output,_=sample([exe])
        assert output==f"value={value}\n".encode(),(name,output)
        graph=(cache/"graph.txt").read_text()
        assert any(line.startswith("R ") and line.endswith(" helper") for line in graph.splitlines())
        assert any(line.startswith("R ") and line.endswith(" LOCAL") for line in graph.splitlines())
        assert graph.count("\nK ")==data["total"]
        assert len([s for s in graph.splitlines() if s.startswith("F ") and " pick " in s and int(s.split()[4])])==2
        _,clean=sample(cmd,cwd=project,env=local)
        observed,_=sample([exe])
        assert observed==output,(name,observed,output)
        rows.append(dict(case=name,**data,sha256=inc,incremental=meta,clean=clean,
                         graph=checksum(cache/"graph.txt"),value=value))
    check("cold",45,"missing")
    count=rows[-1]["total"]
    check("warm",45,"hit",misses=0)
    assert rows[-1]["sha256"]==rows[-2]["sha256"]
    edit("main.aeth","->i32{4}","->i32{8}")
    check("private",49,"definition",misses=1)
    edit("ops.aeth","value(x:i32)","value(x:i64)")
    check("public",49,"dependency-abi",min_hits=1)
    edit("ops.aeth","->T{a}","->T{b}")
    check("generic",53,"definition",misses=2)
    edit("generated.aeth","{7}","{8}")
    check("generated",54,"definition",misses=1)
    edit("main.aeth","LOCAL:i32=5","LOCAL:i32=6")
    check("constant",55,"definition",min_hits=1)
    foreign(11)
    check("link-input",56,"hit",misses=0)
    (project/"Jxz.lock").write_bytes(b"JXZ-REGISTRY-LOCK-1\n")
    check("lock",56,"manifest-or-lock",misses=count)
    check("release",56,"options",release=True,misses=count)
    salt={"JXZ_BUILD_SALT":"cpu=v2"}
    check("abi-salt",56,"options",extra=salt,release=True,misses=count)
    check("release-warm",56,"hit",extra=salt,release=True,misses=0)
    (cache/"u002.o").write_bytes(b"damaged")
    (cache/"u001.stamp").write_bytes(b"short")
    check("corruption",56,"bad-object",extra=salt,release=True,misses=2)
    assert "bad-stamp" in rows[-1]["reasons"]
    # Simulate power loss between publishing the new object and the new stamp.
    shutil.copyfile(cache/"u003.o",cache/"u002.o")
    check("torn-write",56,"bad-object",extra=salt,release=True,misses=1)
    alternate=d/"other clang"
    def wrapper(code):
        alternate.write_text('#!/bin/sh\nset -eu\n'+code+'\nexec "$REAL_CC" "$@"\n')
        alternate.chmod(0o755)
    tool={"CC":str(alternate),"REAL_CC":str(cc)}
    wrapper("# version 1")
    check("tool",56,"toolchain",extra=tool,misses=count)
    wrapper("# version 2")
    check("same-version-new-tool-bytes",56,"toolchain",extra=tool,misses=count)
    check("tool-warm",56,"hit",extra=tool,misses=0)
    # Same executable bytes, version and triple. A response file can still
    # change target code generation without changing any of those inputs.
    options=d/"clang options.rsp"
    wrapper('case " $* " in *" -x ir "*) set -- "$@" "@$OPTIONS";; esac')
    configured={**tool,"OPTIONS":str(options)}
    options.write_text("-O0\n")
    check("driver-config",56,"toolchain",extra=configured,misses=count)
    before_flags=[checksum(f) for f in sorted(cache.glob("u*.o"))]
    options.write_text("-O2\n")
    check("driver-flags",56,"options",extra=configured,misses=count)
    after_flags=[checksum(f) for f in sorted(cache.glob("u*.o"))]
    check("driver-warm",56,"hit",extra=configured,misses=0)
    rows[-2]["different_objects"]=sum(x!=y for x,y in zip(before_flags,after_flags))
    assert rows[-2]["different_objects"]>0, "fixture must change native code"
    failures=[]
    cmd=[jxz,"build","--frozen","--incremental"]
    def reject(case,override=None,flags=(),contains=None):
        old=checksum(exe)
        p=subprocess.run([*cmd,*flags],cwd=project,env={**env,**(override or {})},capture_output=True,timeout=20)
        assert p.returncode>0 and checksum(exe)==old,(case,p)
        if contains:assert contains in p.stderr,(case,p)
        failures.append(case)
    wrapper('if [ "$1" = "-O0" ] && [ "$3" = "-x" ];then exit 9; fi')
    reject("child-error",tool)
    wrapper('if [ "$1" = "-###" ];then echo "missing plan" >&2;exit 0;fi')
    reject("unsupported-dry-run",tool,contains=b"code generation options")
    wrapper('if [ "$1" = "-O0" ] && [ "$3" = "-x" ];then printf "successful but invalid fake object data" > "$8";exit 0;fi')
    reject("garbage-object",tool)
    # Wrong-target objects must be rejected before they can replace a slot.
    # Linking would reject them too, which would hide an already damaged cache.
    keep={file:checksum(file) for file in cache.glob("u*.o")}
    bad=d/"wrong.o"
    wrapper('if [ "$1" = "-O0" ] && [ "$3" = "-x" ];then cp "$BAD" "$8";exit 0;fi')
    image=bytearray((project/"foreign.o").read_bytes())
    if image[:4]==b"\x7fELF":
        image[18]=183 if image[18]==62 else 62
    else:
        assert image[:4]==b"\xcf\xfa\xed\xfe"
        image[4]=7 if image[4]==12 else 12
    for name,payload in (("wrong-isa",image),("short-object", (project/"foreign.o").read_bytes()[:64])):
        bad.write_bytes(payload)
        reject(name,{**tool,"BAD":str(bad)})
        assert keep=={file:checksum(file) for file in cache.glob("u*.o")},name
    wrapper('if [ "$1" = "-O0" ] && [ "$3" != "-x" ];then for x;do last="$x";done; printf "bad link\\n" > "$last"; chmod +x "$last";exit 0;fi')
    reject("garbage-link",tool)
    reject("seed-does-not-emit-units",{"AETHC":"/usr/bin/true"})
    reject("backend-conflict",{"AETHER_BACKEND":"c"},contains=b"native LLVM")
    reject("cross",flags=["--target","x86_64-w64-windows-gnu"],contains=b"native LLVM")
    for n in ["0","17","-1","1x","99999999"]:
        reject("jobs-"+n,flags=[f"--jobs={n}"],contains=b"jobs=")
    edit("main.aeth","->i32{8}","->i32{false}")
    reject("bad-source")
    edit("main.aeth","->i32{false}","->i32{8}")
    target=d/"private";target.write_text("keep")
    (cache/"danger").symlink_to(target)
    reject("cache-symlink",contains=b"unsafe build cache")
    (cache/"danger").unlink()
    assert target.read_text()=="keep"
    os.mkfifo(cache/"pipe")
    reject("cache-fifo",contains=b"unsafe build cache")
    (cache/"pipe").unlink()
    assert not [f.name for f in cache.iterdir() if f.name.startswith(".")]
    # Block real, overlapping Clang children. Another driver must not publish
    # while this writer holds the target lock.
    wrapper('if [ "$1" = "-O0" ] && [ "$3" = "-x" ];then touch "$SYNC/ready.$$"; while [ ! -e "$SYNC/go" ];do sleep .02;done;fi')
    p=subprocess.Popen([*cmd,"--jobs=3","--explain"],cwd=project,env={**env,**tool,"SYNC":str(d)},stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    try:
        deadline=time.monotonic()+15
        while p.poll() is None and len(list(d.glob("ready.*")))<3 and time.monotonic()<deadline:time.sleep(.02)
        assert p.poll() is None and len(list(d.glob("ready.*")))==3
        reject("second-writer",contains=b"busy")
    finally:
        (d/"go").touch()
        stdout,stderr=p.communicate(timeout=30)
    assert not p.returncode and parse(stdout)["compiled"]==count,(p.returncode,stdout,stderr)
    assert sample([exe])[0]==b"value=56\n"
    check("concurrent-recovery",56,"hit",extra={**tool,"SYNC":str(d)},misses=0)
    for name in [".plan-Ab3d5e.tmp.123456",".ir-A2bc45",".obj-123abc",".stamp-abcdef",".index-123456"]:
        (cache/name).write_bytes(b"interrupted")
    (cache/"unrelated").write_bytes(b"user")
    check("orphan-recovery",56,"hit",extra={**tool,"SYNC":str(d)},misses=0)
    assert not list(cache.glob(".*"))
    record={"compiler":checksum(a.compiler),"driver":checksum(jxz),"comparisons":rows,
            "parallel":3,"preserved":failures,"cache_bytes":sum(p.stat().st_size for p in cache.iterdir())}
    sample([jxz,"clean"],cwd=project,env=env)
    assert not exe.exists() and [x.name for x in cache.iterdir()]==["unrelated"]
    assert (cache/"unrelated").read_bytes()==b"user" and (project/"Jxz.lock").is_file()
    sample([jxz,"clean"],cwd=project,env=env)
    reject_unowned=subprocess.run(cmd,cwd=project,env=env,timeout=15,capture_output=True)
    assert reject_unowned.returncode>0 and (cache/"unrelated").read_bytes()==b"user"
    (work/"incremental.json").write_text(json.dumps(record,indent=2)+"\n")
    print(f"{len(rows)} clean-equivalent builds, {len(failures)} failed builds preserved output, 3 overlapping compilations")

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ["compiler","jxz","work-dir"]:parser.add_argument("--"+key,type=Path,required=True)
    run(parser.parse_args())
