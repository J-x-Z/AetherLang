"""Measure one child, keeping tool invocation and program execution separate."""
import hashlib
import os
from pathlib import Path
import platform
import re
import subprocess
import time

ROOT=Path(__file__).resolve().parents[2]


def checksum(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def sdk_environment():
    # AETHER_PATH takes precedence over --sysroot on both front ends.
    return dict(os.environ, AETHER_PATH=str(ROOT / "stdlib"))


def sample(command, *, cwd=None, env=None, timeout=120, accepted=(0,), stdin=None):
    system=platform.system()
    cmd=list(map(str,command))
    trace=[]
    if Path("/usr/bin/time").exists():
        if system=="Darwin":
            trace=["/usr/bin/time","-l"]
        elif system=="Linux" and subprocess.run(["/usr/bin/time","--version"],capture_output=True).returncode==0:
            trace=["/usr/bin/time","-f","maxrss %M"]
    start=time.perf_counter()
    p=subprocess.run(trace+cmd,cwd=cwd,env=env,input=stdin,timeout=timeout,capture_output=True)
    elapsed=(time.perf_counter()-start)*1000
    err=p.stderr.decode(errors="replace")
    if p.returncode not in accepted:
        raise RuntimeError((cmd,p.returncode,p.stdout[-500:],err[:1800]))
    peak=None
    if trace:
        if system=="Darwin":
            match=re.search(r"(\d+)\s+maximum resident set size",err)
            if match:
                peak=int(match[1])
        else:
            match=re.search(r"maxrss (\d+)",err)
            if match:
                peak=int(match[1])*1024
    meta=dict(ms=round(elapsed,3),rss_bytes=peak,exit=p.returncode,
              warnings=[line.strip()[:300] for line in err.splitlines() if "warning:" in line][:25])
    return p.stdout,meta


def build(compiler,source,out,backend="llvm",opt="2",extra=()):
    # A Path strips a leading './'. Execute the same file we fingerprint.
    compiler=Path(compiler).resolve(strict=True)
    options=[compiler,"build",source,"--sysroot",ROOT,"--backend",backend,"-O"+str(opt),*extra,"-o",out]
    _,info=sample(options,env=sdk_environment())
    return dict(**info,compiler=checksum(compiler),source=checksum(source),sha256=checksum(out),
                bytes=out.stat().st_size,backend=backend,opt=str(opt))
