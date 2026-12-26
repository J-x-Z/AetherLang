"""Both compilers must resolve names relative to the importing package."""
import argparse
import json
import os
from pathlib import Path
from measure import ROOT,sample,checksum


def mapping(name,directory,path=""):
    return f"{name}@{len(os.fsencode(directory))}:{directory}={path}"


def run(a):
    root=a.work_dir.resolve()/"scope Ω@x=y"
    root.mkdir(exist_ok=True,parents=True)
    def file(name,body):
        p=root/name
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_text(body)
        return p
    src=file("src/main.aeth","use left as a;use right as b;fn main()->i32{a::get()*10+b::get()-42}")
    edges=[]
    for label,v in (("left",4),("right",2)):
        lib=file(label+"/src/lib.aeth","use helper::read;pub fn get()->i32{read()}")
        file(label+"/src/helper.aeth","use common::value;pub fn read()->i32{value()}")
        dep=file(f"{label}/deps/{v}/lib.aeth",f"pub fn value()->i32{{{v}}}")
        edges.extend([mapping(label,root,lib),mapping("common",root/label,dep),
                      mapping("",dep.parent)])
    hidden=file("left/deps/4/hidden.aeth","use right::get;fn main()->i32{get()}")
    sibling=file("leftover/main.aeth","use common::value;fn main()->i32{value()}")
    bad=file("bad.aeth","use common::value;fn main()->i32{value()}")
    local=file("left/src/bad.aeth","mod common{} fn main()->i32{0}")
    rows=[]
    for driver in (a.seed,a.compiler):
        def command(name,code,action,source,bindings,extra=()):
            options=[arg for item in bindings for arg in ("--module",item)]
            stdout,info=sample([driver,action,source,"--sysroot",ROOT,*options,*extra],accepted=(code,))
            rows.append(dict(name=name,compiler=checksum(driver),**info))
        for order,bindings in enumerate([edges,list(reversed(edges))]):
            command(f"check-{order}",0,"check",src,bindings)
            for backend in ("llvm","c"):
                exe=root/(driver.name+backend)
                command(f"{backend}-{order}",0,"build",src,bindings,["--backend",backend,"-O2","-o",exe])
                _,m=sample([exe])
                rows.append(dict(name="run",binary=checksum(exe),**m))
        for source,label in ((hidden,"leaf"),(sibling,"prefix"),(bad,"ancestor"),(local,"inline")):
            command(label,1,"check",source,edges)
        for i,negative in enumerate([edges[0],"left@99999999:abc=foo.aeth","left@3:x=oops","@0:=",
                                     "left@0:=lib.aeth","@2:./=bad.aeth","@3:./="]):
            command(f"malformed-{i}",1,"check",src,[*edges,negative])
    (root/"scopes.json").write_text(json.dumps(rows,indent=2)+"\n")
    print(len(rows),"scoped package checks")


if __name__=="__main__":
    p=argparse.ArgumentParser()
    for key in ("seed","compiler","work-dir"):
        p.add_argument("--"+key,type=Path,required=True)
    run(p.parse_args())
