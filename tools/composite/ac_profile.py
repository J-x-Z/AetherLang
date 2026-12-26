"""Project-local content-addressed trials. Imported measurements carry no executable code."""
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile

from ac_registry import ROOT, digest, identity, save

HEX=re.compile("[0-9a-f]{64}")
FORMAT="aether.trial.1"


def read(path):
    if path.stat().st_size>32<<20: raise ValueError("trial data exceeds 32 MiB")
    def invalid(s): raise ValueError("non-finite JSON constant "+s)
    return json.loads(path.read_bytes(),parse_constant=invalid)


def put(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".ac-",dir=path.parent) as tmp:
        f=Path(tmp)/"new.json"
        save(f,data)
        os.replace(f,path)


def validate(doc):
    if doc.get("format")!=FORMAT or doc.get("key")!=identity(doc["conditions"]):
        raise ValueError("trial key does not match its inputs")
    if doc.get("digest")!=identity(doc["measurements"]):
        raise ValueError("corrupt trial")
    sh=doc["measurements"]
    co=doc["conditions"]
    if sh["elements"]!=co["n"] or not 1<=sh["elements"]<=4194240:
        raise ValueError("inconsistent measurement shape")
    if type(sh["rounds"]) is not int or sh["rounds"]!=co["rounds"] or not 3<=sh["rounds"]<=501:
        raise ValueError("invalid sample count")
    if any(sh[k]!=co[k] for k in ("seed","offset","warmup")):
        raise ValueError("inconsistent calibration parameters")
    if any(k not in co["verified"] for k in sh["measurements"]):
        raise ValueError("unidentified backend")
    from ac_bench import summary
    def check(sample,rounds):
        xs=sample["samples_ns"]
        if not rounds<=len(xs)<=rounds*256 or any(type(x) not in (int,float) or
            not math.isfinite(x) or not 0<=x<1e15 for x in xs) or not any(xs):
            raise ValueError("invalid timing")
        for k,v in summary(xs).items():
            if sample[k]!=v: raise ValueError("summary does not match raw samples")
    for key,m in sh["measurements"].items():
        if m["resident"] is not bool(co["verified"][key]["domain"]):
            raise ValueError("inconsistent memory domain")
        check(m,sh["rounds"])
        if len(m["samples_ns"])!=sh["rounds"]: raise ValueError("incomplete measurement")
    for key,directions in sh["transfers"].items():
        if key not in ("1","2") or set(directions)!={"upload","read"}:
            raise ValueError("invalid transfer sample")
        for m in directions.values(): check(m,sh["rounds"])
    for key in sh["measurements"]:
        d=co["verified"][key]["domain"]
        if d and str(d) not in sh["transfers"]: raise ValueError("missing transfer measurement")
    return doc


def conditions(build,ref,n):
    a=build.args
    verified={str(c["id"]):{k:c[k] for k in
              ("functions","backend","features","lanes","rewritten","sha256","domain")}
              for c in build.candidates if c["verified"] and c["backend"]!="wasm"}
    providers={str(d):dict(provider=digest(p),device_ids=sorted({c["verification"]["device"]["device_id"]
               for c in build.candidates if c["domain"]==d and c["verified"]}))
               for d,p in build.providers.items() if any(c["domain"]==d and c["verified"] for c in build.candidates)}
    return dict(abi=1,toolchain=build.versions,source=digest(build.source),verified=verified,
                engines=providers,graph=ref.graph,n=n,kind=ref.dtype,layout="contiguous32",offset=a.offset,
                precision="strict" if not a.ulp else "bounded",ulp=a.ulp,seed=a.seed,
                rounds=a.rounds,warmup=a.warmup,memory=a.memory,
                recipe=identity([digest(p) for p in sorted((ROOT/"tools/composite").glob("ac_*.py"))]))


def trial(build,ref,library,n):
    from ac_bench import measure
    a=build.args
    co=conditions(build,ref,n)
    key=identity(co)
    path=a.database/"trials"/(key+".json") if a.database else None
    if path and path.is_file() and not a.refresh:
        item=validate(read(path))
        if item["conditions"]!=co: raise ValueError("trial identity mismatch")
        shape=item["measurements"]
        source="reused"
    else:
        if a.offline_match: raise ValueError("no exact cached measurements for size %d"%n)
        shape=measure(build,ref,library,n)
        item=validate(dict(format=FORMAT,key=key,conditions=co,measurements=shape,digest=identity(shape)))
        if path:
            # Preserve successive calibrations as distinct observations.
            put(path.parent.parent/"observations"/key/(item["digest"]+".json"),item)
            put(path,item)
        source="measured"
    return dict(shape,profile_key=key,profile_source=source)


def database(args):
    path=args.database/"trials"
    incoming=[]
    if args.load:
        raw=read(args.load)
        if raw.get("format")!="aether.trials.1": raise ValueError("unsupported trial collection")
        incoming=[validate(item) for item in raw["trials"]]
        for item in incoming:
            put(args.database/"observations"/item["key"]/(item["digest"]+".json"),item)
            put(path/(item["key"]+".json"),item)
    entries=[validate(read(f)) for f in sorted(path.glob("*.json")) if HEX.fullmatch(f.stem)]
    if args.export:
        if args.export.exists(): raise ValueError("choose a new trial export path")
        put(args.export,dict(format="aether.trials.1",trials=entries))
    return dict(format="aether.trials.index.1",imported=len(incoming),records=[
        dict(key=r["key"],n=r["conditions"]["n"],hardware=r["conditions"]["toolchain"]["machine"]["cpu_model"],
             llvm=r["conditions"]["toolchain"]["llvm"],candidates=len(r["measurements"]["measurements"]))
        for r in entries])


def object_cache(build,src,path,backend,names,compile_one):
    """Only a trusted local build cache contains objects. Never import them with trials."""
    root=build.args.cache
    if not root or backend in ("vulkan","metal","wasm"):
        compile_one()
        return "built"
    if backend=="rust" and "rust" not in build.versions:
        build.versions["rust"]=build.run("rustc","-vV").strip()
    # Keep compiler inputs and dependency versions separate from observation IDs.
    toolchain={k:v for k,v in build.versions.items() if k!="rust" or backend=="rust"}
    key=identity(dict(abi=1,backend=backend,toolchain=toolchain,recipe=digest(ROOT/"tools/composite/ac_registry.py"),
                      source=digest(build.source),names=names,emission=digest(src),suffix=src.suffix))
    target=root/"objects"/key
    if (target/"entry.json").is_file():
        item=read(target/"entry.json")
        if item.get("key")!=key or digest(target/"native.o")!=item["object"]:
            raise ValueError("local object cache is corrupt: "+key)
        shutil.copyfile(target/"native.o",path)
        if backend=="direct-llvm":
            if not (target/"ir").is_dir(): raise ValueError("local IR cache is incomplete")
            shutil.copytree(target/"ir",src.with_suffix(".ir"))
        return "local-hit"
    compile_one()
    target.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".ac-object-",dir=target.parent) as root_tmp:
        tmp=Path(root_tmp)/"pending"
        tmp.mkdir()
        shutil.copyfile(path,tmp/"native.o")
        if backend=="direct-llvm": shutil.copytree(src.with_suffix(".ir"),tmp/"ir")
        save(tmp/"entry.json",dict(key=key,object=digest(path)))
        try: tmp.rename(target)
        except OSError:
            if not (target/"entry.json").is_file(): raise
    return "built"
