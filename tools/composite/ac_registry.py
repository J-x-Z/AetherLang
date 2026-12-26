"""Bounded AC1 lowering registry. All machine selection is in aether-codegen."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import time

from ac_abi import DOMAINS
from ac_reference import inputs

ROOT=Path(__file__).resolve().parents[2]
ARCH={"aarch64":"arm64","AMD64":"x86_64"}.get(platform.machine(),platform.machine())
SYSTEM=platform.system().lower()
SUFFIX="dylib" if SYSTEM=="darwin" else "so"
SHARED="-dynamiclib" if SYSTEM=="darwin" else "-shared"


def digest(path):
    sha=hashlib.sha256()
    with Path(path).open("rb") as src:
        for chunk in iter(lambda:src.read(1<<20),b""):
            sha.update(chunk)
    return sha.hexdigest()


def identity(data):
    return hashlib.sha256(json.dumps(data,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def save(path,data):
    path.write_text(json.dumps(data,sort_keys=True,indent=2,allow_nan=False)+"\n")


def tool(path):
    return Path(shutil.which(str(path)) or path).absolute()


@dataclass(frozen=True)
class Backend:
    name:str
    emitter:str
    tier:int
    dependency:str
    domain:int=0
    supported:str="u32,f32"
    precision:str="strict"
    runtime:str="native"

    def describe(self):
        return dict(self.__dict__, abi="AC1" if not self.domain else "ADK1",
                    operations="add sub mul and or xor shl_const lshr_const",
                    effects="pointwise read x,y; one output word",
                    memory="host align 1" if not self.domain else "device align 4",
                    verification=["independent checked-tree","differential"],
                    costs="compile and native samples recorded per input shape")


REGISTRY={b.name:b for b in (
    Backend("reference","checked-tree",0,"offline",0,runtime="oracle"),
    Backend("llvm","standard",1,"aethc-native,clang"),
    Backend("c","standard",1,"aethc-native,C11"),
    Backend("direct-llvm","llvm",2,"opt,clang"),
    Backend("isa","host",3,"assembler"),
    Backend("metal","device",3,"aether-device,devicec",1,precision="exact u32; f32 opt-in",runtime="Metal"),
    Backend("vulkan","device",3,"aether-device,devicec,glslc",2,precision="exact u32; f32 opt-in",runtime="Vulkan"),
    Backend("clang","clang",1,"clang"),
    Backend("rust","rust",1,"rustc"),
    Backend("wasm","clang",2,"clang,wasm-ld,node",runtime="WebAssembly"),
)}


class Build:
    def __init__(self,args,work,rt):
        self.args,self.work,self.rt=args,work,rt
        self.env=dict(os.environ,TMPDIR=str(work/"tmp"))
        for k in ("AETHER_PATH","AETHER_BACKEND"):
            self.env.pop(k,None)
        (work/"tmp").mkdir()
        self.cc=tool(self.env.get("CC","clang"))
        self.llvm=Path(self.env["AETHER_LLVM_PREFIX"])/"bin"
        needs=["clang","opt"]
        if args.mode!="inspect-ir": needs+=["llvm-objdump","llvm-size"]
        if args.mode in ("tune","build"): needs+=["llvm-ar"]
        missing=[name for name in needs if not os.access(self.llvm/name,os.X_OK)]
        if missing:
            raise ValueError("missing LLVM tools in %s: %s"%(self.llvm,", ".join(missing)))
        self.ir=self.cc.parent/"aether-ir"
        self.kit=args.bin_dir or (ROOT.parent if (ROOT.parent/"aethc-native").is_file() else ROOT/"bin")
        self.kit=self.kit.resolve()
        # --bin-dir supplies device companions only. It may deliberately
        # point at a kit with an older, incompatible compiler.
        local=ROOT/"bin/aethc-native"
        self.compiler=tool(args.compiler or (local if local.is_file() else os.environ.get("AETHC","aethc-native")))
        self.std=args.sysroot or (ROOT if (ROOT/"stdlib").is_dir() else self.kit)
        self.generator=tool(args.codegen or (ROOT/"bin/aether-codegen" if (ROOT/"bin/aether-codegen").is_file()
                                          else self.compiler.parent/"aether-codegen"))
        self.providers={d:self.kit/"runtime/device"/("metal.dylib" if d==1 else "vulkan.so") for d in (1,2)}
        for d,p in enumerate((args.metal,args.vulkan),1):
            if p: self.providers[d]=p.resolve(strict=True)
        self.features=rt.hardware["feature_bits"]
        self.commands=work/"commands.jsonl"
        self.source=work/"ac_source.aeth"
        shutil.copyfile(args.source,self.source)
        self.checked=work/"checked.json"
        self.compiler_options=["--sysroot",self.std]
        self.checked.write_text(self.run(self.compiler,"proof-ir",self.source,"-O0","--backend","llvm",*self.compiler_options))
        self.tree=json.loads(self.checked.read_bytes())
        self.cpu=self.env.get("AETHER_LLVM_CPU","default")
        self.version=self.env["AETHER_LLVM_VERSION"]
        self.versions={"llvm":self.version,"target":self.run(self.cc,"-dumpmachine").strip(),
                       "cpu":self.cpu,"opt":args.level,"compiler":self.tree["compiler"],
                       "compiler_sha256":digest(self.compiler),"generator_sha256":digest(self.generator),
                       "runtime_sha256":digest(rt.path),"driver_sha256":digest(self.cc),
                       "os":platform.platform(),"machine":rt.hardware}
        self.versions.update(clang_sha256=digest(self.llvm/"clang"),optimizer_sha256=digest(self.llvm/"opt"),
            selector_sha256=digest(self.cc.parent/"llvm-select.sh"),ir_driver_sha256=digest(self.ir),
            environment={k:self.env.get(k) for k in ("MACOSX_DEPLOYMENT_TARGET","SDKROOT","RUSTFLAGS")})
        self.graphs={}
        self.rejections=[]
        self.candidates=[]
        self.serial=0

    def run(self,*args,env=None,stdout=None):
        cmd=list(map(str,args))
        t=time.monotonic_ns()
        p=subprocess.run(cmd,cwd=self.work,env=env or self.env,stdout=subprocess.PIPE if stdout is None else stdout,
                         stderr=subprocess.PIPE,text=True,timeout=self.args.timeout)
        with self.commands.open("a") as log:
            log.write(json.dumps(dict(command=cmd,status=p.returncode,elapsed_ns=time.monotonic_ns()-t,
                                      stderr=p.stderr[-2048:]))+"\n")
        if p.returncode:
            raise ValueError("%s (%d) %s"%(Path(cmd[0]).name,p.returncode,(p.stderr or p.stdout or "")[-680:]))
        return p.stdout or ""

    def emit(self,kind,names,path,symbol="ac_graph",width=1,rewrite=False):
        self.run(self.generator,"emit",kind,self.checked,path,symbol,width,SYSTEM,
                 "saturate" if rewrite else "original",*names)

    def analyze(self,ref,parts):
        x,y=inputs(129,7129,ref.fp)
        for number,names in enumerate(parts):
            entry={}
            for rewrite in (False,True):
                if rewrite and ref.fp: break
                dest=self.work/("graph-%03d-%d.json"%(number,rewrite))
                try:
                    self.emit("plan",names,dest,rewrite=rewrite)
                    dag=json.loads(dest.read_bytes())
                    proof=ref.check_dag(dag,names,x,y)
                    entry[rewrite]=dict(dag=dag,check=proof,path=dest.name)
                except ValueError as exc:
                    if len(names)==1 and not rewrite: raise
                    self.reject(names,"saturate" if rewrite else "fusion",str(exc))
                    break
            if entry: self.graphs[names]=entry

    def reject(self,names,backend,reason):
        self.rejections.append(dict(functions=list(names),backend=backend,reason=reason))

    def variants(self,names,ref):
        table=self.graphs[names]
        normal=table[False]["dag"]
        stats=table.get(True,{}).get("dag",{}).get("rewrite",{})
        reduced=stats.get("after_cost",0)<stats.get("before_cost",0)
        # Cover independent backends before spending the remaining budget on
        # alternative instruction schedules and equivalent expressions.
        for name in self.args.backends:
            if name=="reference": continue
            if name=="isa":
                if ARCH not in ("arm64","x86_64") or not self.features & (1 if ARCH=="arm64" else 2):
                    self.reject(names,name,"no supported host ISA")
                    continue
            if name in ("metal","vulkan"):
                d=REGISTRY[name].domain
                if ref.fp and not self.args.ulp:
                    self.reject(names,name,"strict float GPU contract unavailable")
                    continue
                if not self.providers[d].is_file() or not all((self.kit/t).is_file() for t in ("devicec","aether-device")):
                    self.reject(names,name,"provider or device compiler unavailable")
                    continue
            if name=="rust" and not shutil.which("rustc"):
                self.reject(names,name,"rustc unavailable")
                continue
            if name=="wasm" and not all(shutil.which(t) for t in ("node","wasm-ld")):
                self.reject(names,name,"Node or wasm-ld unavailable")
                continue
            yield name,4 if name=="isa" else 1,False
        if "direct-llvm" in self.args.backends:
            yield "direct-llvm",4,False
        if reduced:
            for backend in ("direct-llvm","isa"):
                if backend in self.args.backends and (backend!="isa" or ARCH in ("arm64","x86_64")):
                    yield backend,4,True
        if self.args.search:
            if "isa" in self.args.backends:
                if ARCH=="arm64":
                    for w in (1,8,16): yield "isa",w,reduced
                elif ARCH=="x86_64" and self.features&4: yield "isa",8,reduced
            if "direct-llvm" in self.args.backends:
                for w in (2,8,16): yield "direct-llvm",w,reduced
            if reduced and len(normal["nodes"])>4:
                for backend in ("metal","vulkan"):
                    if backend in self.args.backends and self.providers[REGISTRY[backend].domain].is_file():
                        yield backend,1,True

    def generate(self,names,backend,width,rewrite):
        b=REGISTRY[backend]
        features=0
        if backend=="isa":
            features=1 if ARCH=="arm64" else (4 if width==8 else 2)
            if self.features&features!=features: raise ValueError("ISA or OS vector state unavailable")
        self.serial+=1
        symbol="ac_%s_%03d"%(self.args.symbol,self.serial)
        emitter=ARCH if b.emitter=="host" else b.emitter
        suffix={"standard":"aeth","host":"s","clang":"c","rust":"rs","device":"device.aeth","llvm":"ll"}[b.emitter]
        src=self.work/(symbol+"."+suffix)
        path=self.work/(symbol+(".adk" if b.domain else ".wasm" if backend=="wasm" else ".o"))
        t=time.monotonic_ns()
        self.emit(emitter,names,src,symbol,width,rewrite)
        level="-"+self.args.level
        opts=["-fPIC","-fno-fast-math","-ffp-contract=off",level]
        from ac_profile import object_cache
        def compile_one():
            if b.emitter=="standard":
                # The fallback is baseline-targeted even when tuning for a specific CPU.
                env=self.env.copy()
                if backend=="llvm" and len(names)==1: env["AETHER_LLVM_CPU"]="generic"
                self.run(self.compiler,"build",src,*self.compiler_options,"--backend",backend,
                         "--cc",self.cc,level,"--emit-obj","-o",path,env=env)
            elif backend=="direct-llvm":
                self.run(self.ir,"build",src,"--emit-obj",level,"--save-temps",self.work/(symbol+".ir"),
                         "--remarks","-o",path)
            elif backend=="isa":
                self.run(self.cc,"-x","assembler","-c",src,"-o",path)
            elif b.domain:
                self.run(self.kit/"aether-device",src,"--target",backend,"--devicec",self.kit/"devicec",
                         "-o",path,"--emit-source",self.work/(symbol+(".metal" if b.domain==1 else ".comp")))
            elif backend=="clang":
                self.run(self.cc,"-std=c11",*opts,"-c",src,"-o",path)
            elif backend=="rust":
                cpu=["-C","target-cpu="+self.cpu] if self.cpu!="default" else []
                if "rust" not in self.versions: self.versions["rust"]=self.run("rustc","-vV").strip()
                self.run("rustc","--edition=2021","--crate-name",symbol,"--crate-type","lib",
                         "-C","opt-level="+level[-1],"-C","panic=abort","-C","relocation-model=pic",
                         *cpu,"--emit=obj",src,"-o",path)
            elif backend=="wasm":
                self.run(self.llvm/"clang","--no-default-config","--target=wasm32-unknown-unknown","-nostdlib",
                         "-Wl,--no-entry","-Wl,--export="+symbol,"-Wl,--export-memory",*opts[1:],src,"-o",path)
            else: raise ValueError("missing compiler adapter "+backend)
        cache=object_cache(self,src,path,backend,names,compile_one)
        elapsed=time.monotonic_ns()-t
        dag=self.graphs[names][rewrite]["dag"]
        out=dict(id=self.serial,functions=list(names),backend=backend,symbol=symbol,lanes=width,
                 domain=b.domain,features=features,rewritten=rewrite,node_count=len(dag["nodes"]),
                 static_cost=dag["rewrite"]["after_cost"] if rewrite else len(dag["nodes"]),
                 source=src.name,object=path.name,sha256=digest(path),bytes=path.stat().st_size,
                 build_ns=elapsed,cache=cache,verified=False)
        if not b.domain and backend!="wasm":
            text=self.run(self.llvm/"llvm-objdump","-d",path)
            (self.work/(symbol+".asm")).write_text(text)
            instructions=re.findall(r"^\s*[0-9a-f]+:\s+.*",text,re.M)
            out["machine"]=dict(instructions=len(instructions),
                branches=sum(bool(re.search(r"\s(?:b(?:\.\w+)?|cbz|cbnz|tbz|tbnz|j[a-z]+)\s",s)) for s in instructions),
                stack_references=sum("[sp" in s or "(%rsp)" in s for s in instructions))
            out["object_text_bytes"]=text_size(self.run(self.llvm/"llvm-size",path))
        return out

    def build_all(self,ref):
        pending={names:list(self.variants(names,ref)) for names in self.graphs}
        if self.args.budget<len(set(n[0] for n in pending if len(n)==1)):
            raise ValueError("budget cannot cover baseline functions")
        # Round robin, not one complete search per node. A rejection counts
        # towards the same bounded search budget as a successful emission.
        while any(pending.values()):
            for names,queue in pending.items():
                if not queue: continue
                if self.serial>=self.args.budget:
                    self.reject(names,"search","budget omitted %d variants"%len(queue))
                    queue.clear()
                    continue
                backend,width,rewrite=queue.pop(0)
                try:
                    self.candidates.append(self.generate(names,backend,width,rewrite))
                except (OSError,ValueError,subprocess.TimeoutExpired) as exc:
                    self.reject(names,backend,str(exc))
                    if backend=="llvm" and len(names)==1: raise
        if not self.candidates: raise ValueError("no compiled candidates")

    def link(self):
        path=self.work/("kernels."+SUFFIX)
        objects=[self.work/q["object"] for q in self.candidates if not q["domain"] and q["backend"]!="wasm"]
        self.run(self.cc,SHARED,*objects,"-o",path)
        return path


def text_size(report):
    for line in report.splitlines()[1:]:
        values=line.split()
        if values and values[0].isdigit(): return int(values[0])
    return None
