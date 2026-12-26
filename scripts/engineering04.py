#!/usr/bin/env python3
"""Rebuild and exercise the local 0.4 development candidate without installing it.

The default cpu profile needs Rust, Clang, a POSIX host and Python 3.11+.
No optional Python package, solver, GPU SDK or LLVM SDK is needed there.
Each invocation writes a fresh, private run directory and a replay log.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time

ROOT=Path(__file__).resolve().parents[1]
DRIVERS=ROOT/"scripts"
SUITES=ROOT/"tests/engineering04"
PROFILES=("cpu","language","full","web","device","graphics","systems","surface","composite","long","scale","crypto","references","quality","kernel","linux")


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


class Session:
    def __init__(self,args):
        self.args=args
        if args.out:
            args.out.mkdir(parents=True,exist_ok=True)
        self.out=Path(tempfile.mkdtemp(prefix=args.profile+"-",dir=args.out)).resolve()
        print("Evidence",self.out,flush=True)
        tmp=self.out/"tmp"
        tmp.mkdir()
        self.env={k:v for k,v in os.environ.items() if k not in
                  ("AETHC","AETHER_VERIFY","AETHER_PATH","AETHER_PROOF_OPT","JXZ_ARENA_MIB","PYTHONOPTIMIZE")}
        self.env.update(TMPDIR=str(tmp),PYTHONDONTWRITEBYTECODE="1",AETHER_BACKEND="llvm",
                        CLANG_MODULE_CACHE_PATH=str(tmp/"modules"),OMP_NUM_THREADS="1",
                        OPENBLAS_NUM_THREADS="1",VECLIB_MAXIMUM_THREADS="1",MKL_NUM_THREADS="1")
        self.env.setdefault("CARGO_TARGET_DIR",str(self.out/"cargo"))
        self.env["CARGO_TARGET_DIR"]=str(Path(self.env["CARGO_TARGET_DIR"]).resolve())
        requested = getattr(args, "llvm", None)
        if requested:
            self.env["AETHER_LLVM_VERSION"] = requested
            self.env.pop("AETHER_LLVM_PREFIX", None)
        if requested or self.env.get("AETHER_LLVM_PREFIX") or self.env.get("AETHER_LLVM_VERSION") or (ROOT/".aether-llvm").exists():
            selection = subprocess.check_output(["sh","-ec",
                '. "$1/llvm-select.sh"; aether_find_llvm driver; printf "%s\\n%s\\n" "$AETHER_LLVM_VERSION" "$AETHER_LLVM_PREFIX"',
                'select',str(DRIVERS)],
                cwd=ROOT,env=self.env,text=True).splitlines()
            version,prefix=selection
            self.env.update(AETHER_LLVM_VERSION=version,AETHER_LLVM_PREFIX=prefix,
                            AETHER_IR_CC=str(DRIVERS/"aether-cc"),
                            PATH=prefix+"/bin"+os.pathsep+self.env["PATH"])
            if requested or "CC" not in self.env:
                self.env["CC"]=self.env["AETHER_IR_CC"]
        self.env.setdefault("CC","clang")
        self.py=[sys.executable,"-B"]
        self.report=dict(profile=args.profile,host=platform.platform(),python=platform.python_version(),
                         status="running",tools={},steps=[])
        if (ROOT/".git").exists() and shutil.which("git"):
            self.report["head"]=subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True).strip()
            self.report["dirty"]=bool(subprocess.check_output(["git","status","--porcelain"],cwd=ROOT))
        self.save()

    def save(self):
        temp=self.out/"run.tmp"
        temp.write_text(json.dumps(self.report,indent=2)+"\n")
        temp.replace(self.out/"run.json")

    def call(self,name,*command,timeout=900,extra=None,cwd=ROOT):
        argv=list(map(str,command))
        log=self.out/(name+".log")
        rec=dict(name=name,argv=argv,cwd=str(cwd),log=log.name)
        self.report["steps"].append(rec)
        self.save()
        print("Run",name,flush=True)
        start=time.monotonic()
        try:
            with log.open("xb") as f:
                done=subprocess.run(argv,cwd=cwd,env={**self.env,**(extra or {})},stdout=f,
                                    stderr=subprocess.STDOUT,timeout=timeout)
            rec["exit"]=done.returncode
            if done.returncode:
                raise RuntimeError(f"{name} exited {done.returncode}")
        except (OSError,RuntimeError,subprocess.TimeoutExpired):
            if log.exists():
                print(log.read_bytes()[-2400:].decode(errors="replace"),file=sys.stderr)
            raise
        finally:
            rec["wall_s"]=round(time.monotonic()-start,4)
            self.save()
        print(f"OK  {name}  {rec['wall_s']:.2f}s",flush=True)

    def prepare(self):
        a=self.args
        self.seed=a.seed.resolve(strict=True) if a.seed else None
        needs_seed=a.profile in ("language","full","quality","kernel")
        backend=a.seed_backend or ("llvm" if needs_seed else "c")
        if not self.seed and (not a.compiler or needs_seed):
            self.call("seed","sh","scripts/build.sh","auto" if backend=="llvm" else backend)
            self.seed=Path(self.env["CARGO_TARGET_DIR"])/"release/aethc"
        if a.compiler:
            self.compiler=a.compiler.resolve(strict=True)
        else:
            sdk=self.out/"dev"
            self.call("bootstrap","sh","scripts/build_native_sdk.sh",sdk,
                      extra={"AETHC_SEED":str(self.seed),"AETHER_SEED_BACKEND":backend})
            self.compiler=sdk/"bin/aethc-native"
        self.env.update(AETHC=str(self.compiler),AETHER_PATH=str(ROOT/"stdlib"),
                        AETHER_VERIFY=str(ROOT/"tools/verify/aether-verify"))
        if a.jxz:
            self.jxz=a.jxz.resolve(strict=True)
        elif a.compiler:
            self.jxz=self.out/"bin/jxz"
            self.call("jxz","sh","jxz/build.sh",self.jxz)
        else:
            self.jxz=self.compiler.with_name("jxz")
        # Source companions use /usr/bin/env python3. A versioned invocation
        # must not silently switch back to an older system interpreter.
        path=os.pathsep.join((str(self.jxz.parent),str(self.compiler.parent),self.env["PATH"]))
        # Do not move an entire Python or Homebrew bin directory ahead of
        # the development tools. It might contain another aethc or JXZ.
        if shutil.which("python3", path=path) != sys.executable:
            shim=self.out/"python-bin"
            shim.mkdir()
            (shim/"python3").symlink_to(sys.executable)
            path=str(shim)+os.pathsep+path
        self.env["PATH"]=path
        for name,path in (("compiler",self.compiler),("jxz",self.jxz),("seed",self.seed)):
            if path:
                self.report["tools"][name]=dict(path=str(path),sha256=digest(path))
        self.save()
        self.jargs=["--jxz",self.jxz]

    def suite(self,test,*args,alias=None,timeout=900):
        src=SUITES/(test+".py")
        if not src.is_file():
            src=ROOT/"tests"/(test+".py")
        name=alias or test
        self.call(name,*self.py,src,"--compiler",self.compiler,"--work-dir",self.out/name,
                  *args,timeout=timeout)

    def cpu(self):
        self.suite("smoke",*self.jargs)
        self.suite("source_tools",*self.jargs)
        self.suite("symbols",*(["--quick"] if self.args.profile=="cpu" else []))
        self.suite("host_abi",*(["--seed",self.seed] if self.seed else []),
                   *(["--quick"] if self.args.profile=="cpu" else []))
        self.suite("script_parity",*(["--seed",self.seed] if self.seed else []),
                   *(["--quick"] if self.args.profile=="cpu" else []))
        self.suite("gradients","--backends","llvm")
        self.suite("operators","--backends","llvm","--opt","2")
        self.suite("assembly")
        self.suite("task_compute04")
        if self.args.profile=="cpu":
            self.suite("training","--backend","c","--quick")

    def language(self):
        """Source and editor compatibility. Reuse the CPU steps inside full."""
        seed=["--seed",self.seed]
        fast=["--quick"] if self.args.quick else []
        matrix=["--backends","llvm","--opts","0"] if self.args.quick else []
        for name in ("declarations","type_language"):
            self.suite(name,*seed,*fast)
        self.suite("editor_parity",*seed)
        if self.args.profile=="language":
            self.suite("script_parity",*seed,*fast)
        for name in ("ordinary_language","numerical_language"):
            self.suite(name,*seed,*matrix)
        self.suite("contract_language",*self.jargs)
        self.suite("deployment_types",*seed)
        if not self.args.quick:
            self.suite("legacy_examples",*seed)
            # Keep the Rust/C++ peer toolchains optional for a prebuilt SDK.
            if self.args.profile=="language":
                self.suite("control_flow",*seed)
                self.suite("language_compare")

    def full(self):
        self.cpu()
        self.language()
        for test in ("contracts","control_flow","scopes","language_memory","language_patterns",
                     "language_interfaces","async_combinations"):
            sanitize = ["--sanitize"] if test in ("language_memory","async_combinations") else []
            self.suite(test,"--seed",self.seed,*sanitize,timeout=2400)
        for test in ("verify","workspace","incremental"):
            self.suite(test,*self.jargs,*(["--seed",self.seed] if test=="workspace" else []))
        for test in ("graph","units","editor04","stdlib_surface"):
            self.suite(test)
        self.call("seed-stdlib",*self.py,SUITES/"stdlib_surface.py",
                  "--compiler",self.seed,"--seed","--work-dir",self.out/"seed-stdlib")
        self.suite("simd_values","--selfhost")
        self.suite("checkpoint","--seed",self.seed,"--sanitize")
        self.suite("training")
        self.suite("joint","--models",self.out/"training")
        self.suite("shots","--models",self.out/"training","--seed",self.seed,"--sanitize","--elapsed")
        self.suite("deploy","--models",self.out/"training")
        for backend in ("llvm","c"):
            self.suite("service","--models",self.out/"training","--backend",backend,alias="service-"+backend)
        self.suite("bb84","--backends","llvm","c")
        self.suite("mps04","--legacy")
        self.suite("layer_device","--sanitize")
        self.suite("qisa04","--backends","llvm","c","--clang",shutil.which("clang"))
        self.suite("task_compute04","--backends","llvm","c","--sanitize",alias="tasks-sanitized")
        self.suite("playground04","--backends","llvm","c")

    def references(self):
        self.suite("verification_cost",*self.jargs)
        self.suite("gradients","--reference","torch")
        self.suite("operators","--reference")
        self.suite("tensor04","--legacy")
        self.suite("training")
        self.call("curves",*self.py,SUITES/"curves.py","--work-dir",self.out/"training")
        for name in ("deploy","service_bench"):
            more=["--onnx"] if name=="deploy" else self.jargs
            self.suite(name,"--models",self.out/"training",*more)
        if self.args.plugins:
            self.suite("qisa04","--backends","llvm","c","--bench","3","--env",
                       self.args.plugins.resolve(),"--plugins","stim","aer","--clang",shutil.which("clang"))

    def quality(self):
        compare=[]
        if self.args.reference_compiler:
            compare=["--reference-compiler",self.args.reference_compiler.resolve(strict=True)]
            if self.args.max_slowdown is not None:
                compare+=["--max-slowdown",self.args.max_slowdown]
        self.suite("quality","--seed-compiler",self.seed,*compare)
        self.suite("bootstrap_memory","--sanitize")
        self.suite("profile04","--revision",self.report.get("head","archive"),alias="profile")
        for test in ("language_memory","async_combinations"):
            self.suite(test,"--seed",self.seed,"--sanitize",timeout=2400)
        self.call("debug-info",*self.py,ROOT/"tests/debug04.py","--compiler",self.compiler,
                  "--work",self.out/"debug","--report",self.out/"debug.json")

    def kernel(self):
        self.suite("assembly","--cross")
        self.call("seed-assembly",*self.py,SUITES/"assembly.py","--compiler",self.seed,
                  "--seed","--cross","--work-dir",self.out/"seed-assembly")
        zig=["--zig",self.args.zig] if self.args.zig else []
        # A cross Clang may not have a native macOS SDK. Keep CC for host
        # builds and select the guest compiler only for foreign objects.
        cross=self.env.get("AETHER_DEBUG_CC",self.env["CC"])
        self.suite("cross_hosted","--seed",self.seed,"--qemu","--cc",cross,*zig)
        if self.args.zig:
            self.call("jxz-cross",*self.py,ROOT/"jxz/tests/cross.py","--jxz",self.jxz,
                      "--aethc",self.compiler,"--work-dir",self.out/"jxz-cross",
                      extra={"CC":cross,"ZIG":str(self.args.zig)})
        self.suite("bootstrap_kernel_target","--qemu","--arm-qemu","--cc",cross,"--seed",self.seed)
        self.suite("freestanding","--selfhost","--qemu",alias="self-freestanding")
        self.call("seed-freestanding",*self.py,ROOT/"tests/freestanding.py",
                  "--compiler",self.seed,"--qemu","--work-dir",self.out/"seed-freestanding")
        self.call("kernel-timer",*self.py,ROOT/"tests/kernel_timer.py","--seed",self.seed,
                  "--selfhost",self.compiler,"--cc",cross,"--work-dir",self.out/"kernel-timer")
        self.call("guest-debug",*self.py,ROOT/"tests/debug04.py","--compiler",self.compiler,
                  "--work",self.out/"guest-debug","--report",self.out/"guest.json","--emulated")

    def linux(self):
        self.suite("linux_guest","--linux-dir",self.args.linux_dir.resolve(),
                   "--zig",self.args.zig or "zig",timeout=1200)

    def web(self):
        browsers=["--browsers",*self.args.browsers]
        self.suite("bb84","--web",*browsers)
        self.suite("hybrid_web",*browsers)
        gpu=["--require-gpu",self.args.require_gpu] if self.args.require_gpu else []
        self.suite("playground04","--web","--backends","llvm","c",*browsers,*gpu)
        from engineering04_web import collect
        try:
            self.report["offline"] = collect(self.out, self.out/"offline", self.report)
        except (KeyError, ValueError) as e:
            raise RuntimeError(f"cannot collect offline pages: {e}") from e
        print("Offline", self.out/"offline/index.html", flush=True)

    def graphics(self):
        devicec=self.out/"devicec"
        self.call("devicec",self.compiler,"build",ROOT/"src_aether/core/devicec.aeth",
                  "--sysroot",ROOT,"--backend","llvm","-O2","-o",devicec)
        self.call("graphics",*self.py,ROOT/"tests/graphics/check.py","--compiler",self.compiler,
                  "--devicec",devicec,"--hardware",self.args.hardware,"--work-dir",self.out/"regression",
                  *(["--rotation"] if self.args.rotation else []),timeout=1800)

    def systems(self):
        self.host_sdk("systems",self.args.systems_sdk)

    def surface(self):
        self.host_sdk("surface",self.args.surface_sdk,*(["--quick"] if self.args.quick else []))

    def composite(self):
        sdk=self.args.composite_sdk or self.compiler.parent/"composite"
        if not self.args.composite_sdk and not (sdk/"sdk.json").is_file():
            sdk=self.out/"sdk"
            self.call("build-sdk",*self.py,DRIVERS/"build_composite.py","--compiler",self.compiler,"--out",sdk)
        sdk=sdk.resolve(strict=True)
        tests=ROOT/"tests/composite"
        self.call("clients",*self.py,tests/"sdk.py","--sdk",sdk,"--work-dir",self.out/"clients")
        self.call("word-permutations",*self.py,tests/"permutation.py","--sdk",sdk,
                  "--work-dir",self.out/"permutations")
        self.call("oracle",*self.py,tests/"plan.py","--library",sdk/"lib/libaether_composite.a",
                  "--include",sdk/"include","--cases",128,"--work-dir",self.out/"plans")
        self.call("competition",*self.py,tests/"competition.py","--sdk",sdk,
                  "--hardware",self.args.hardware,"--bin-dir",self.compiler.parent,
                  "--work-dir",self.out/"tuning",timeout=1800)
        self.call("queries",*self.py,ROOT/"tests/mcp_composite.py","--compiler",self.compiler,
                  "--work-dir",self.out/"queries","--sdk",sdk,"--report",self.out/"tuning/online/report.json")

    def host_sdk(self,profile,sdk,*extra):
        options=[]
        for name,path in ((profile,sdk),("graphics",self.args.graphics_sdk)):
            sibling=self.compiler.parent/name
            if not path and (sibling/"sdk.json").is_file():
                path=sibling
            if path:
                options.extend(["--sdk" if name==profile else "--graphics-sdk",path.resolve(strict=True)])
        self.call(profile,*self.py,ROOT/"tests"/profile/"check.py","--compiler",self.compiler,
                  "--work-dir",self.out/"regression","--hardware",self.args.hardware,*options,*extra,timeout=2400)

    def device(self):
        if sys.platform!="darwin":
            raise RuntimeError("the native device profile requires a real Metal device on macOS")
        provider=self.out/"metal.dylib"
        self.call("provider",self.env["CC"],"-fobjc-arc","-O2","-dynamiclib","runtime/metal/provider.m",
                  "runtime/metal/bridge.m","-framework","Foundation","-framework","Metal","-o",provider)
        self.suite("task_compute04","--metal","--sanitize","--backends","llvm","c")
        self.suite("tensor04","--metal-provider",provider)
        self.suite("layer_device","--device","metal","--provider",provider,"--backends","llvm","c")
        self.suite("hetero04","--provider",provider,"--metal","--widths",6,12,16,20,22,"--samples",5)

    def long(self):
        if self.args.openssl or self.args.libcrypto:
            self.suite("locker",*self.jargs,*self.crypto_inputs(),"--soak-seconds",3600,timeout=4200)
        else:
            self.suite("service","--soak-seconds",3600,timeout=4000)

    def scale(self):
        self.suite("real_builds",*self.jargs,timeout=2400)
        self.suite("scale",*self.jargs,"--sizes",10000,100000,500000,1000000,timeout=5400)

    def crypto_inputs(self):
        if not all(self.jxz.with_name(tool).exists() for tool in ("qisac","vqobserve")):
            folder=self.out/"qisa-tools"
            self.call("qisa-tools","sh","scripts/build_qisa.sh",folder)
            self.env["AETHER_QISAC"]=str(folder/"qisac")
            self.env["PATH"]=str(folder)+os.pathsep+self.env["PATH"]
        pair=["--openssl",self.args.openssl.resolve(),"--libcrypto",self.args.libcrypto.resolve()]
        self.env["JXZ_OPENSSL"]=str(self.args.openssl.resolve())
        return pair

    def crypto(self):
        pair=self.crypto_inputs()
        self.suite("locker",*self.jargs,*pair)
        self.suite("security_assets",*self.jargs,*pair)
        gate=self.out/"gate"
        shutil.copytree(ROOT/"examples/security/gate",gate,ignore=shutil.ignore_patterns("target"))
        self.call("state-transitions",self.jxz,"run","--frozen",cwd=gate)
        self.call("gate-proof",self.jxz,"verify","--strict","--json",cwd=gate)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("profile",choices=PROFILES,nargs="?",default="cpu")
    for opt in ("compiler","seed","jxz","libcrypto","openssl","out","plugins"):
        p.add_argument("--"+opt,type=Path)
    p.add_argument("--seed-backend",choices=["c","llvm"],help="seed backend to build or use for the first stage")
    p.add_argument("--llvm",help="host LLVM major or exact patch, e.g. 23 or 23.1.8")
    p.add_argument("--reference-compiler",type=Path,help="quality profile only, alternate with this self-hosted compiler")
    p.add_argument("--max-slowdown",type=float,help="maximum median candidate/reference wall-time ratio in quality")
    p.add_argument("--linux-dir",type=Path,help="verified offline amd64 and arm64 kernel, BusyBox and libc trees")
    p.add_argument("--zig",help="Zig executable for the Linux guest and kernel cross-link tests")
    names=["chromium","firefox","webkit"]
    p.add_argument("--browsers",nargs="+",choices=names,default=names)
    p.add_argument("--require-gpu",choices=names)
    p.add_argument("--hardware",choices=["none","metal","vulkan","both"],default="none",
                   help="real hardware backends for graphics, systems, surface or composite")
    p.add_argument("--systems-sdk",type=Path,help="host SDK for the systems profile")
    p.add_argument("--graphics-sdk",type=Path,help="graphics SDK used by the systems and surface profiles")
    p.add_argument("--surface-sdk",type=Path,help="host SDK for the surface profile")
    p.add_argument("--composite-sdk",type=Path,help="native SDK for the composite profile")
    p.add_argument("--quick",action="store_true",help="short language or surface checks without the full matrix")
    p.add_argument("--rotation",action="store_true",help="also run two 3,000-frame Metal rotation workloads")
    a=p.parse_args()
    if a.profile not in ("graphics","systems","surface","composite") and a.hardware!="none":
        p.error("--hardware requires graphics, systems, surface or composite")
    if a.profile!="composite" and a.composite_sdk:
        p.error("--composite-sdk requires composite")
    if a.profile=="surface" and a.hardware not in ("none","metal"):
        p.error("the optional surface hardware path uses Metal")
    if a.profile!="graphics" and a.rotation:
        p.error("--rotation requires graphics")
    if a.profile!="systems" and a.systems_sdk:
        p.error("--systems-sdk requires systems")
    if a.profile!="surface" and a.surface_sdk:
        p.error("--surface-sdk requires surface")
    if a.profile not in ("surface","language") and a.quick:
        p.error("--quick requires surface or language")
    if a.profile not in ("systems","surface") and a.graphics_sdk:
        p.error("--graphics-sdk requires systems or surface")
    if a.profile=="crypto" or a.openssl or a.libcrypto:
        if a.profile not in ("crypto","long"):
            p.error("OpenSSL options require crypto or long")
        if not a.openssl or not a.libcrypto:
            p.error("protected runs require both --openssl and --libcrypto from the same installation")
    if a.profile=="linux" and (not a.linux_dir or not a.linux_dir.is_dir()):
        p.error("linux requires --linux-dir with the offline guest files")
    if not __debug__:
        p.error("run tests without -O")
    if sys.version_info<(3,11):
        p.error("use Python 3.11 or later")
    if a.require_gpu and a.require_gpu not in a.browsers:
        p.error("required GPU engine must be among the selected browsers")
    if a.max_slowdown is not None and (not a.reference_compiler or not math.isfinite(a.max_slowdown) or a.max_slowdown<=0):
        p.error("--max-slowdown needs a positive finite ratio and --reference-compiler")
    if a.reference_compiler and a.profile!="quality":
        p.error("--reference-compiler requires the quality profile")
    s=Session(a)
    try:
        s.prepare()
        getattr(s,a.profile)()
    except (RuntimeError,OSError,subprocess.TimeoutExpired) as e:
        s.report.update(status="failed",reason=str(e))
        s.save()
        raise SystemExit(str(e))
    s.report.update(status="passed")
    s.save()
    print("Passed",a.profile,s.out/"run.json")


if __name__=="__main__":
    main()
