"""Check schema diagnostics, generated static models, MMIO, snapshots and Rust FFI."""
from support import Check, EXAMPLES, ROOT, TESTS, options
import copy
import csv
import hashlib
import json
import shutil
import statistics


def invalid_schemas(t, tool, model, out):
    target=out/"bad.json"
    def refuse(val):
        target.write_text(val if isinstance(val,str) else json.dumps(val))
        result=t.run(tool,"generate",target,"--out",out/"not-created",expect=1)
        assert not (out/"not-created").exists() and "aether-vdevice" in result
    cases=0
    for p,k,v in [
            (0,"name","a__b"),(0,"name","a\0b"),(0,"name","a-1"),(0,"mask",3),
            (1,"offset",10),(1,"offset",0),(1,"access","wo"),(1,"width",3),
            (1,"name","identity"),(1,"role","id"),(1,"typo",1),(2,"reset",5),
            (3,"offset",4096),(3,"access","read"),(4,"role","unknown"),
            (5,"role","length"),(6,"role","offset"),(8,"width",1<<32)]:
        obj=copy.deepcopy(model)
        obj["registers"][p][k]=v
        refuse(obj);cases+=1
    for k,v in [("depth",0),("depth",257),("depth",9),("base",-1),("base",2**64),
                ("base",10),("span",4095),("required",8),("endian","native"),
                ("pci",{}),("version",0),("shared",32),("registers",[]),
                ("extra",1),("name","a"*33),("name","unsafe name")]:
        refuse(dict(model,**{k:v}));cases+=1
    refuse('{"name":"a","name":"b"}')
    refuse('{')
    return cases+2


def bank(t, tool, backend, work, libs, src, rows):
    schema=json.loads(src.read_text())
    schema.update(name="bank",features=0,required=0,registers=[
        dict(name=f"r{i}",offset=i*4,width=4,role="storage",access="rw") for i in range(64)])
    (work/"bank.json").write_text(json.dumps(schema))
    out=work/"bank"
    t.run(tool,"generate",work/"bank.json","--out",out)
    obj=t.build(out/"device.aeth",backend,"bank")
    t.run(*t.cc,"-I",out,TESTS/"device_bench.c",obj,*libs,"-o",work/"bench")
    samples={}
    for trial,kind,n,elapsed in csv.reader(t.run(work/"bench").splitlines()):
        serial=samples.setdefault(kind,[])
        assert int(trial)==len(serial) and int(elapsed)>0 and int(n)==524288
        serial.append(int(elapsed)/int(n))
        rows.append([backend,trial,kind,n,elapsed])
    assert set(samples)=={"lookup","static","c_bank"} and all(len(v)==31 for v in samples.values())
    return {k:round(statistics.median(v),4) for k,v in samples.items()}


def main():
    p=options(__doc__)
    p.add_argument("--bench",action="store_true")
    args=p.parse_args()
    t=Check(args)
    src=(t.sdk/"examples" if t.sdk else EXAMPLES)/"devices"
    cases,outputs,rows={},{},[]
    names=("console","input","timer","sensor","shared_mem","gpu")
    for b in t.backends:
        work=t.out/b
        work.mkdir()
        inc=work/"devices"
        inc.mkdir()
        tool=t.sdk/"bin/aether-vdevice" if t.sdk else t.build(ROOT/"tools/systems/main.aeth",b,"aether-vdevice",False)
        assert "AVD1" in t.run(tool,"--version")
        report=dict(rejected=invalid_schemas(t,tool,json.loads((src/"console.json").read_bytes()),work))
        lib=t.library("device","sys_device",b)
        libs=[t.sdk/"lib/libaether_devices.a"] if t.sdk else []
        for name in names:
            path=src/(name+".json")
            out=inc/name
            check=t.run(tool,"check",path)
            assert check==t.run(tool,"generate",path,"--out",out)
            t.run(tool,"generate",path,"--out",out,expect=1)
            assert json.loads(check)["name"]==name and len(list(out.iterdir()))==5
            for f in out.iterdir():
                key=(name,f.name)
                digest=hashlib.sha256(f.read_bytes()).hexdigest()
                assert outputs.setdefault(key,digest)==digest
                if t.sdk and f.name=="device.h":
                    assert f.read_bytes()==(t.sdk/"include/devices"/name/f.name).read_bytes()
            if not t.sdk:
                libs.append(t.build(out/"device.aeth",b,name))
            t.run(*t.cc,out/"fixture.c",*libs,lib,"-o",work/name)
            t.run(work/name)
        libs.append(lib)
        t.run(*t.cc,"-I",work,TESTS/"device.c",*libs,"-o",work/"test")
        report["devices"]=json.loads(t.run(work/"test"))
        if shutil.which("rustc"):
            shutil.copyfile(src/"host.rs",inc/"console/host.rs")
            t.run("rustc","--edition=2021","-A","dead_code","-O",inc/"console/host.rs",
                  *[a for libfile in libs for a in ("-C","link-arg="+str(libfile))],"-o",work/"rust")
            report["rust"]=t.run(work/"rust").strip()
            assert report["rust"]=="console 32 31"
        if args.bench and not t.sdk:
            report["ns_per_access"]=bank(t,tool,b,work,[lib],src/"console.json",rows)
        cases[b]=report
    if rows:
        with (t.out/"mmio.csv").open("w",newline="") as f:
            w=csv.writer(f)
            w.writerow(["backend","trial","mode","accesses","elapsed_ns"])
            w.writerows(rows)
    assert len(outputs)==30
    t.save("device",cases)


if __name__=="__main__":
    main()
