"""Small native harnesses with one work tree per invocation."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

ROOT = Path(__file__).resolve().parents[2]
NATIVE = ROOT / "runtime/systems"
EXAMPLES = ROOT / "examples/systems"
TESTS = Path(__file__).resolve().parent


def options(description):
    p = argparse.ArgumentParser(description=description)
    p.add_argument("--compiler", default=os.environ.get("AETHC","aethc-native"))
    p.add_argument("--work-dir",type=Path,required=True)
    p.add_argument("--sdk",type=Path,help="macOS or Linux native Systems SDK, no compiler needed")
    return p


class Check:
    def __init__(self, args):
        if not __debug__:
            raise SystemExit("run without -O")
        self.sdk = args.sdk.resolve(strict=True) if args.sdk else None
        self.out = args.work_dir.resolve()
        if self.sdk and (self.out == self.sdk or self.sdk in self.out.parents):
            raise ValueError("work directory must be outside the SDK")
        self.out.mkdir(parents=True,exist_ok=True)
        if any(self.out.iterdir()):
            raise ValueError("use an empty work directory")
        self.logs = []
        tmp = self.out/"tmp"
        tmp.mkdir()
        self.env = dict(os.environ,TMPDIR=str(tmp),CLANG_MODULE_CACHE_PATH=str(tmp/"clang"),
                        SWIFT_MODULE_CACHE_PATH=str(tmp/"swift"),PYTHONDONTWRITEBYTECODE="1")
        self.compiler = Path(shutil.which(args.compiler) or args.compiler).resolve() if not self.sdk else None
        self.cc = [os.environ.get("CC","clang"), "-O2","-std=c11","-Wall","-Wextra","-Werror"]
        if self.sdk:
            self.cc += ["-I",self.sdk/"include"]
        else:
            self.cc += ["-I",NATIVE,"-I",ROOT/"runtime/graphics"]
        self.backends = ["sdk"] if self.sdk else ["c","llvm"]

    def run(self,*cmd,expect=0,cwd=None,timeout=120,env=None):
        before = time.perf_counter()
        p = subprocess.run(list(map(str,cmd)),capture_output=True,cwd=cwd or self.out,
                           timeout=timeout,env=dict(self.env,**(env or {})),text=True)
        self.logs.append(dict(command=p.args,exit=p.returncode,seconds=time.perf_counter()-before,
                              stdout=p.stdout,stderr=p.stderr))
        (self.out/"commands.json").write_text(json.dumps(self.logs,indent=2)+"\n")
        if p.returncode != expect:
            raise RuntimeError(f"{p.args} returned {p.returncode}\n{p.stdout[-1000:]}\n{p.stderr[-2000:]}")
        return p.stdout

    def build(self, source, backend, name=None, obj=True, flags=()):
        dest=self.out/((name or Path(source).stem)+"-"+backend+(".o" if obj else ""))
        self.run(self.compiler,"build",source,"--sysroot",ROOT,"--backend",backend,
                 "-O2",*(["--emit-obj"] if obj else []),*flags,"-o",dest)
        return dest

    def library(self, name, unit, backend):
        if self.sdk:
            return self.sdk/"lib"/("libaether_"+name+".a")
        return self.build(ROOT/"stdlib"/(unit+".aeth"),backend)

    def save(self, name, report):
        (self.out/(name+".json")).write_text(json.dumps(report,indent=2)+"\n")
        print(json.dumps(report,ensure_ascii=False))


def sdk_session(p, a):
    '''Isolated SDK test commands, replayable logs and an incremental report.'''
    import hashlib
    import sys
    compiler = Path(shutil.which(a.compiler) or a.compiler).resolve(strict=True)
    graphics = a.graphics_sdk.resolve(strict=True) if a.graphics_sdk else None
    work = a.work_dir.resolve()
    sdk = a.sdk.resolve(strict=True) if a.sdk else work/"sdk"
    if any(folder and (folder == work or folder in work.parents) for folder in (sdk,graphics)):
        p.error("choose a work directory outside both SDKs")
    work.mkdir(parents=True, exist_ok=True)
    if any(work.iterdir()):
        p.error("use an empty work directory")
    tmp = work/"tmp"
    tmp.mkdir()
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", TMPDIR=str(tmp))
    for key in ("AETHER_PATH", "AETHER_BACKEND", "PYTHONOPTIMIZE"):
        env.pop(key, None)
    report = dict(compiler=hashlib.sha256(compiler.read_bytes()).hexdigest(), hardware=a.hardware, tasks=[], status="running")

    def save():
        (work/"checks.json").write_text(json.dumps(report,indent=2)+"\n")

    def run(name, *cmd, timeout=480):
        args = list(map(str, (sys.executable, "-B", *cmd)))
        rec = dict(name=name, argv=args)
        report["tasks"].append(rec)
        save()
        start = time.monotonic()
        log = work/(name+".log")
        with log.open("xb") as stream:
            proc = subprocess.run(args, cwd=ROOT, env=env, stdout=stream, stderr=subprocess.STDOUT, timeout=timeout)
        rec.update(seconds=round(time.monotonic()-start, 4), exit=proc.returncode)
        if proc.returncode:
            report["status"] = "failed"
            save()
            raise SystemExit(name+" failed in "+str(log)+"\n"+log.read_bytes()[-2200:].decode(errors="replace"))
        save()
        print("Passed", name, flush=True)

    return compiler, graphics, work, sdk, report, run, save
