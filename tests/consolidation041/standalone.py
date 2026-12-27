"""AW1 acceptance on a local WAMR host or a single, explicitly named Android model.

Uses the existing host and examples documented in docs/WEB.md. Reference
outputs never leave the work volume. No app install, browser or GPU required.
"""
import argparse
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile

from cpu import HERE, checksum, dump

ROOT = HERE.parents[1]
FIXTURES = ROOT/"tests/web/standalone/fixtures.cjs"


def call(*args, cwd=ROOT, timeout=240):
    return subprocess.check_output(args, cwd=cwd, timeout=timeout, text=True).strip()


def remote(a, cases, items, info):
    # Pin one live transport for the entire invocation, including cleanup.
    # A reconnect must never silently redirect an in-progress test.
    ids=re.findall(r"\bdevice\b.*?\btransport_id:(\d+)\b",call("adb","devices","-l"))
    if len(ids)!=1:
        raise ValueError("expected one connected Android device")
    def adb(*words):
        return call("adb","-t",ids[0],*words)
    def shell(*words):
        return adb("shell",*words)
    if adb("get-state")!="device" or shell("getprop","ro.product.model")!=a.android:
        raise ValueError("expected an authorized Android device of the specified model")
    info.update(model=a.android,os=shell("getprop","ro.build.version.release"),
                arch=shell("getprop","ro.product.cpu.abi"),transport="ADB")
    if info["arch"]!="arm64-v8a":
        raise ValueError("expected Android arm64")
    folder=shell("mktemp","-d","/data/local/tmp/aether041.XXXXXXXX")
    if not re.fullmatch(r"/data/local/tmp/aether041\.[a-zA-Z0-9]{8}",folder):
        raise ValueError("expected a fresh on-device temporary directory")
    # Names are relative to newly-created staging and case directories.
    completed=False
    try:
        for path in ("aw1-host","inputs","public","inventory"):
            adb("push",str(cases/path),folder+"/"+path)
        prefix="cd "+folder+" && "
        lines=shell(prefix+"sha256sum -c inventory").splitlines()
        if len(lines)!=len(items) or not all(line.endswith(": OK") for line in lines):
            raise ValueError("device transfer incomplete")
        info["verified_inputs"]=len(lines)
        shell(prefix+"chmod 700 aw1-host && sh inputs/run.sh")
        adb("pull",folder+"/results",str(cases/"results"))
        completed=True
    finally:
        # Only this invocation owns the fresh directory. Never traverse a
        # caller's project or any shared Android test directory.
        if completed:
            shell("rm","-r",folder)
        else:
            print("incomplete public fixture retained at",folder)


def main():
    if not __debug__:
        raise SystemExit("run without -O")
    ap=argparse.ArgumentParser(description=__doc__)
    for name in ("host","web","work-dir"):
        ap.add_argument("--"+name,required=True,type=Path)
    ap.add_argument("--android",metavar="MODEL",help="use one ADB device of this model")
    ap.add_argument("--host-sha256",required=True,help="independently pinned WAMR host")
    ap.add_argument("--web-sha256",required=True,help="pin of web SHA256SUMS")
    a=ap.parse_args()
    web=a.web.resolve(strict=True)
    if checksum(a.host)!=a.host_sha256 or checksum(web/"SHA256SUMS")!=a.web_sha256:
        ap.error("build identity mismatch")
    call("sh","scripts/build_web.sh","verify",web)
    a.work_dir.mkdir(parents=True,exist_ok=True)
    out=Path(tempfile.mkdtemp(dir=a.work_dir.resolve(),prefix="aw1-"))
    cases=out/"cases"
    call("node",FIXTURES,"prepare",web,cases)
    shutil.copy2(a.host,cases/"aw1-host")
    shutil.copytree(web/"public",cases/"public")
    items={}
    for top in ("aw1-host","inputs","public"):
        entry=cases/top
        for f in ([entry] if entry.is_file() else sorted(entry.rglob("*"))):
            name=f.relative_to(cases).as_posix()
            if f.is_symlink() or not re.fullmatch(r"[-a-zA-Z0-9_./]+",name):
                raise ValueError("expected ordinary AW1 fixture path")
            if f.is_file():
                items[name]=checksum(f)
    if items["aw1-host"]!=a.host_sha256:
        raise ValueError("WAMR host changed during transfer")
    (cases/"inventory").write_text("".join(f"{h}  {n}\n" for n,h in items.items()))
    report=dict(host=a.host_sha256,web=a.web_sha256,fixtures=checksum(FIXTURES),
                public_files=sum(x.startswith("public/") for x in items),
                inputs=checksum(cases/"inventory"),engine="WAMR scalar CPU")
    if a.android:
        remote(a,cases,items,report)
    else:
        report.update(os=platform.platform(),file=call("file","-b",cases/"aw1-host"))
        call("sh","inputs/run.sh",cwd=cases)
    print(call("node",FIXTURES,"check",web,cases))
    data=json.loads((cases/"standalone.json").read_bytes())
    report.update(rows=len(data["rows"]),exact=sum(x["exact"] for x in data["rows"]),
                  budget_status=data["limit"]["code"],results=checksum(cases/"standalone.json"))
    assert report["rows"]==11 and report["budget_status"]==402
    dump(out/"report.json",report)
    print(out)


if __name__=="__main__":
    main()
