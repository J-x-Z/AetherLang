"""Throughput and process RSS for committed CMS files using the stream.py fixture.

Only public synthetic data, ephemeral identities and a new scratch directory.
This measures an entire process including SQLite and every validation step.
"""
import argparse
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile
import time

from stream import CHUNK, Fixtures, checksum, data_file, framed


def trial(r, op, generation, arg, source, path, key, expected):
    logfile = r.w / "time"
    darwin = platform.system() == "Darwin"
    flags = ["-l"] if darwin else ["-f", "%M maximum resident set size"]
    command = ["/usr/bin/time", *flags, "-o", logfile, r.bin, op, "data.db",
               str(generation), str(arg), source, path]
    t = time.perf_counter_ns()
    proc = subprocess.run(command, cwd=r.w, input=key, capture_output=True, timeout=180)
    dt = time.perf_counter_ns() - t
    if proc.returncode or proc.stdout != f"{expected}\n".encode() or proc.stderr:
        raise RuntimeError((op,proc.returncode,"expected bytes",expected,
                            "stdout and stderr lengths",len(proc.stdout),len(proc.stderr)))
    usage = re.search(r"(\d+)\s+maximum resident set size",logfile.read_text())
    assert usage and int(usage[1]) > 0
    return dict(ns=dt,peak_rss_bytes=int(usage[1])*(1 if darwin else 1024),
                db_bytes_after_close=sum(p.stat().st_size for p in r.w.glob("data.db*")))


def measure(exe, openssl, dest, rounds, before):
    # Select fresh keys before measuring. Nothing below writes a private key.
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        setup = Fixtures(Path(tmp), openssl, exe)
        first, second = setup.recipient("local"), setup.recipient("next")
        signer = setup.generate("ED25519", "issuer.pub")
        replacement = setup.generate("ML-DSA-65", "new.pub")
        sizes = [CHUNK, 17*CHUNK+7, 128*CHUNK+7]
        if shutil.disk_usage(dest).free < 12 * max(sizes):
            raise RuntimeError("need headroom for input, SQLite, WAL and system reserve")
        programs = {"after":exe} if before is None else {"before":before,"after":exe}
        data = dict(schema="aether.stream-scale/2",platform=platform.platform(),
                    programs={key:checksum(p) for key,p in programs.items()},
                    openssl=setup.tool("version").decode().strip(),warmup_round=0,
                    bytes_per_chunk=CHUNK,rounds=rounds,measurements=[])
        for i in range(rounds+1):
            sequence = list(programs) if i%2 else list(reversed(programs))
            for n in (sizes if i%2 else sizes[::-1]):
                with tempfile.TemporaryDirectory(dir=dest) as work:
                    source = Path(work)/"input"
                    data_file(source,n)
                    for arm in sequence:
                        with tempfile.TemporaryDirectory(dir=work) as sub:
                            r = Fixtures(Path(sub),openssl,programs[arm])
                            for p in ("issuer.pub","new.pub","local.der","next.der"):
                                shutil.copyfile(setup.w/p, r.w/p)
                            obs = dict(round=i,arm=arm,bytes=n)
                            obs["write"] = trial(r,"write",1,n,"local.der",source,signer,0)
                            obs["read"] = trial(r,"read",1,1,"issuer.pub","-",first,n)
                            obs["rotate"] = trial(r,"rotate",1,2,"issuer.pub","next.der",
                                                  framed(first,replacement),0)
                            obs["read_new"] = trial(r,"read",2,2,"new.pub","-",second,n)
                            data["measurements"].append(obs)
                            print(i,arm,n,*[round(n*1e9/obs[k]["ns"]/CHUNK,2)
                                            for k in ("write","read","rotate","read_new")],flush=True)
                            (dest/"scale.json").write_text(json.dumps(data,indent=2)+"\n")


def enforce(path, mib):
    rows = json.loads(path.read_bytes())["measurements"]
    peaks = [row[op]["peak_rss_bytes"] for row in rows if row["arm"]=="after"
             for op in ("write","read","rotate","read_new")]
    if mib < 1 or not peaks or max(peaks)>mib*CHUNK:
        raise SystemExit(f"process RSS outside {mib} MiB budget")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    for opt in ("program","openssl","work-dir"):
        p.add_argument("--"+opt,type=Path,required=True)
    p.add_argument("--rounds",type=int,default=6)
    p.add_argument("--before",type=Path,help="optional control built from the same public fixture")
    p.add_argument("--max-rss-mib",type=int,help="optional local process RSS limit for every candidate operation")
    a=p.parse_args()
    if not __debug__ or not 5<=a.rounds<=12 or platform.system() not in ("Darwin","Linux"):
        p.error("use normal Python on Darwin or Linux with /usr/bin/time and 5..12 rounds")
    a.work_dir.mkdir(parents=True,exist_ok=True)
    root=Path(tempfile.mkdtemp(prefix="stream-scale-",dir=a.work_dir.resolve()))
    print(root,flush=True)
    measure(a.program.resolve(strict=True),a.openssl.resolve(strict=True),root,a.rounds,
            a.before.resolve(strict=True) if a.before else None)
    if a.max_rss_mib is not None:
        enforce(root/"scale.json",a.max_rss_mib)
