#!/usr/bin/env python3
"""Read-only MCP wire tests with fixtures and optional real AC1 inputs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from mcp_systems import ROOT, wire

LLVM, SDK, REPORT = "llvm_toolchain", "composite_sdk", "competition_explain"


def fixtures(work):
    tool = work/"aether04"
    tool.write_text("""#!/bin/sh
[ "$#" -eq 1 ] && [ "$1" = --toolchain ] || exit 3
printf 'startup\\n' >> calls
cat <<'OUTPUT'
compiler=aethc 0.4.0-dev (self-hosted)
seed_llvm=21.1.8
llvm=23.1.8
prefix=/private/tool chain
target=arm64-apple-darwin27.3.0
cpu=apple-m4
clang=/private/tool chain/bin/clang
opt=/private/tool chain/bin/opt
llvm-mca=unavailable
OUTPUT
""")
    tool.chmod(0o700)
    sdk = work/"composite kit"
    names = ("aether-codegen", "aether-opt", "aethc-native", "aether-ir", "aether-cc", "llvm-select.sh")
    kit = dict(schema="aether.composite.sdk.v1", abi=1, system="Darwin", arch="aarch64", backend="llvm",
               target="native", tools=dict.fromkeys(names,"fixture"), archives={"composite":["comp_plan.o"]},
               files={})
    danger = work/"unexpected-execution"
    for file in [*(f"include/ac_{name}.h" for name in ("plan","host","run","bundle","device")),
                 *("bin/"+n for n in names), "lib/libaether_composite.a", "lib/libaether_composite.dylib",
                 "verify.py"]:
        dest = sdk/file
        dest.parent.mkdir(parents=True, exist_ok=True)
        if file=="verify.py":
            dest.write_text(f'from pathlib import Path\nPath({str(danger)!r}).touch()\n')
        elif file.startswith("bin/"):
            dest.write_text(f'#!/bin/sh\ntouch "{danger}"\nexit 1\n')
            dest.chmod(0o700)
        else:
            dest.write_text("fixture\n")
        kit["files"][file] = hashlib.sha256(dest.read_bytes()).hexdigest()
    (sdk/"sdk.json").write_text(json.dumps(kit))

    candidates = []
    for i, (backend, parts) in enumerate([("llvm",["mix"]),("isa",["mix","apply"]),
                                          ("metal",["mix"]),("llvm",["apply"])], 1):
        candidates.append(dict(id=i, backend=backend, functions=parts, lanes=4, verified=i!=3,
                               verification={"status":"differentially_tested" if i!=3 else "unavailable"},
                               object=str(sdk/"bin/aether-opt"), source=str(sdk/"verify.py")))
    sample = dict(p50_ns=2.125, p95_ns=3.75, p99_ns=4, samples_ns=[1,2,3])
    data = dict(format="aether.competition.1", toolchain=dict(llvm="23.1.8",cpu="apple-m4",prefix=str(work)),
                hardware=dict(architecture="arm64",feature_bits=1,features=["asimd"]),
                graph=[dict(function="mix",x=0xffffffff,y=0xfffffffd,no_fuse=False),
                       dict(function="apply",x=0,y=0xfffffffd,no_fuse=False)],
                backends=[dict(name=b) for b in ("llvm","isa","metal")], candidates=candidates,
                rejections=[dict(functions=["mix"],backend="metal",reason="no provider"),
                            dict(functions=["mix"],backend="wasm",reason=str(danger))],
                shapes={}, command=[str(sdk/"bin/aether-opt")])
    for shape, choices in ((64,[(2,2),(0,0)]), (4096,[(1,1),(4,1)])):
        steps = [dict(id=i, span=span, domain=0, flags=3, start_ns=0, finish_ns=4,
                      transfer_ns=0) for i,span in choices]
        data["shapes"][str(shape)] = dict(plan=dict(steps=steps,explanation="choice "*500,
                                            totals=dict(latency_ns=4, groups=2, transfer_ns=0), metric="p95_ns"),
                                           measurements=dict.fromkeys(["1","2","4"],sample))
    report = work/"report.json"
    report.write_text(json.dumps(data))
    return tool, sdk, report


def check_result(tools, name, reply, failed=False):
    result = reply["result"]
    record = result["structuredContent"]
    assert result["isError"] is failed and json.loads(result["content"][0]["text"])==record, reply
    if failed:
        assert record["error"]
    else:
        assert set(tools[name]["outputSchema"]["oneOf"][0]["required"]) <= record.keys()
    return record


def startup_error(command, *opts):
    process = subprocess.run([*command,*opts], input=b"", capture_output=True, timeout=10)
    assert process.returncode==2 and not process.stdout and b"Traceback" not in process.stderr, process


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work-dir", required=True, type=Path)
    p.add_argument("--server", type=Path, default=ROOT/"tools/mcp/aether_mcp.py")
    p.add_argument("--compiler", default=os.environ.get("AETHC","aethc-native"))
    p.add_argument("--sdk", type=Path, help="also query this native Composite SDK")
    p.add_argument("--toolchain", type=Path, help="also query this installed aether04")
    p.add_argument("--report", type=Path, help="also query this competition report")
    a = p.parse_args()
    if not __debug__ or os.name!="posix":
        p.error("use POSIX Python without -O for executable fixtures")
    work = a.work_dir.resolve()
    if a.sdk and work.is_relative_to(a.sdk.resolve()):
        p.error("use a work directory outside the SDK")
    work.mkdir(parents=True,exist_ok=True)
    if any(work.iterdir()):
        p.error("use an empty work directory")
    project = work/"unrelated project"
    project.mkdir()
    (project/"Jxz.toml").write_text("no compiler analysis required")
    tool, sdk, report = fixtures(work)
    cmd = [sys.executable,"-B",a.server,"--root",project,"--compiler",a.compiler,"--no-graphics"]
    opts = ["--toolchain",tool,"--composite-sdk",sdk,"--competition-report",report]
    valid = [(LLVM,{}), (SDK,{}), (REPORT,{"limit":1}), (REPORT,{"limit":1,"offset":1}),
             (REPORT,{"candidate":3}), (REPORT,{"candidate":4,"shape":4096}), (LLVM,{})]
    invalid = [(LLVM,{"command":"build"}), (LLVM,{"prefix":str(work)}), (SDK,{"path":str(sdk)}),
               (SDK,{"verify":True}), (REPORT,{"file":str(report)}), (REPORT,{"entry":"another.json"}),
               (REPORT,{"candidate":0}), (REPORT,{"candidate":999}), (REPORT,{"shape":True}),
               (REPORT,{"shape":1}), (REPORT,{"limit":17}), (REPORT,{"offset":-1})]
    base, denied = wire(cmd, valid[:3])
    assert len(base)==4 and all(r["error"]["code"]==-32602 for r in denied)
    calls = valid+invalid+valid[:1]
    tools, replies = wire([*cmd,*opts], calls)
    assert list(tools)==[*base,LLVM,SDK,REPORT]
    for name in (LLVM,SDK,REPORT):
        assert tools[name]["annotations"]==dict(readOnlyHint=True,openWorldHint=False)
        assert not tools[name]["inputSchema"]["additionalProperties"]
    assert (work/"calls").read_text()=="startup\n"
    assert str(work) not in json.dumps(replies) and "/private/tool chain" not in json.dumps(replies)
    out = [check_result(tools,name,reply,len(valid)<=i<len(valid)+len(invalid))
           for i, ((name,_),reply) in enumerate(zip(calls,replies))]
    assert out[0]==out[6]==out[-1] and out[0]["llvm"]=="23.1.8" and out[0]["seed_llvm"]=="21.1.8"
    assert out[0]["tools"]=={"clang":True,"opt":True,"llvm-mca":False}
    assert out[1]["manifestMatches"] and not out[1]["mismatchCount"]
    assert out[2]["verifiedCount"]==3 and out[2]["candidates"]["nextOffset"]==1
    assert out[2]["plan"]["steps"][1]=={"id":0,"coveredBy":0} and out[2]["plan"]["explanationTruncated"]
    assert out[2]["rejections"]["items"][0]["reason"]=="no provider"
    item = out[3]["candidates"]["items"][0]
    assert item["selected"] and item["id"]==2 and item["measurement"]==dict(p50_ns=2.125,p95_ns=3.75,p99_ns=4)
    assert not out[4]["candidates"]["items"][0]["verified"] and out[4]["candidates"]["items"][0]["measurement"] is None
    assert out[5]["shape"]==4096 and out[5]["candidates"]["items"][0]["selected"]
    (sdk/"lib/libaether_composite.a").write_text("changed")
    tools, replies = wire([*cmd,"--composite-sdk",sdk], [(SDK,{})])
    mismatch = check_result(tools,SDK,replies[0])
    assert len(tools)==5 and not mismatch["manifestMatches"] and mismatch["mismatchCount"]==1
    metadata = sdk/"sdk.json"
    original = metadata.read_bytes()
    manifest = json.loads(original)
    manifest["files"]["../aether04"] = hashlib.sha256(tool.read_bytes()).hexdigest()
    metadata.write_text(json.dumps(manifest))
    startup_error(cmd,"--composite-sdk",sdk)
    metadata.write_bytes(original)
    startup_error(cmd,"--toolchain","aether04")
    startup_error(cmd,"--competition-report","report.json")
    link = work/"link.json"
    link.symlink_to(report)
    startup_error(cmd,"--competition-report",link)
    bad = work/"bad.json"
    for raw in ('{"x":1,"x":2}', '{"x":NaN}', '{"x":1e999}', '{"format":"unknown"}', '['*1500):
        bad.write_text(raw)
        startup_error(cmd,"--competition-report",bad)
    with bad.open("wb") as f:
        f.truncate((16<<20)+1)
    startup_error(cmd,"--competition-report",bad)
    broken = json.loads(report.read_bytes())
    broken["shapes"]["64"]["plan"]["steps"][1]["id"]=4
    bad.write_text(json.dumps(broken))
    tools, replies = wire([*cmd,"--competition-report",bad],[(REPORT,{}),(REPORT,{"shape":4096})])
    check_result(tools,REPORT,replies[0],True)
    check_result(tools,REPORT,replies[1])
    broken.update(mode="verify", shapes={})
    bad.write_text(json.dumps(broken))
    tools, replies = wire([*cmd,"--competition-report",bad],[(REPORT,{}),(REPORT,{"shape":4096})])
    verification = check_result(tools,REPORT,replies[0])
    assert verification["shape"] is None and verification["plan"] is None
    assert verification["verifiedCount"]==3 and not verification["shapes"]
    check_result(tools,REPORT,replies[1],True)
    broken["rejections"] = [dict(functions=["x"*128]*128, backend="isa", reason="too large")]*8
    bad.write_text(json.dumps(broken))
    tools, replies = wire([*cmd,"--competition-report",bad],[(REPORT,{}),(REPORT,{"limit":1})])
    assert "64 KiB" in check_result(tools,REPORT,replies[0],True)["error"]
    assert check_result(tools,REPORT,replies[1])["rejections"]["nextOffset"]==1
    assert not (work/"unexpected-execution").exists() and len(list(project.iterdir()))==1
    actual = {}
    for name, flag, selected in [(LLVM,"--toolchain",a.toolchain), (SDK,"--composite-sdk",a.sdk),
                                  (REPORT,"--competition-report",a.report)]:
        if selected is None:
            continue
        tools, replies = wire([*cmd,flag,selected.absolute()], [(name,{})])
        assert list(tools)==[*base,name]
        record = check_result(tools,name,replies[0])
        if name==SDK:
            assert record["manifestMatches"]
        if name==REPORT:
            assert record["reportSha256"]==hashlib.sha256(selected.read_bytes()).hexdigest()
        actual[name] = record
    summary = dict(defaultTools=len(base), optIn=[LLVM,SDK,REPORT], rejectedCalls=len(invalid),
                   manifestMismatchDetected=True, actual=actual)
    (work/"checked.json").write_text(json.dumps(summary,indent=2)+"\n")
    print(json.dumps(dict(defaultTools=len(base), rejectedCalls=len(invalid), actual=list(actual))))


if __name__=="__main__":
    main()
