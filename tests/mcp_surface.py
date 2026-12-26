#!/usr/bin/env python3
"""Check opt-in Surface tools and isolation on an actual MCP stdio session."""
import argparse
import json
from pathlib import Path
import shutil
import sys

from mcp_systems import wire, ROOT


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sdk",type=Path,required=True)
    p.add_argument("--work-dir",type=Path,required=True)
    p.add_argument("--compiler",default="aethc-native")
    p.add_argument("--server",type=Path,default=ROOT/"tools/mcp/aether_mcp.py")
    a=p.parse_args()
    if not __debug__:
        p.error("run without -O")
    sdk=a.sdk.resolve(strict=True)
    work=a.work_dir.resolve()
    if work==sdk or sdk in work.parents:
        p.error("choose a work directory outside the SDK")
    root=work/"sample project"
    root.mkdir(parents=True)
    for name in ("commit.ap","xml/wayland.xml","xml/xdg-shell.xml","paint.xml","routes.atr","input.aip"):
        shutil.copyfile(sdk/"examples"/name,root/Path(name).name)
    (root/"bad.xml").write_text("<protocol/>")
    (root/"bad.atr").write_text("bad route")
    (root/"bad.aip").write_text("invalid")
    (root/"large.aip").write_bytes(b"a"*16385)
    (work/"unrelated.xml").write_bytes((root/"wayland.xml").read_bytes())
    (root/"outside.xml").symlink_to(work/"unrelated.xml")
    (root/"data.xml").symlink_to(root/"commit.ap")
    def content():
        return {x.name:x.read_bytes() for x in root.iterdir()}
    before=content()
    xml,compat,transport,inputs=("wayland_check","wayland_compat","transport_check","input_check")
    command=[sys.executable,"-B",a.server,"--root",root,"--compiler",a.compiler,"--no-graphics"]
    valid=[(xml,dict(file="paint.xml")),
           (xml,dict(file="wayland.xml",dependencies=["xdg-shell.xml","paint.xml"])),
           (compat,dict(file="wayland.xml",revision="wayland.xml")),
           (transport,dict(file="commit.ap",routes="routes.atr")),
           (inputs,dict(file="input.aip"))]
    invalid=[(xml,dict(file=f)) for f in ("../unrelated.xml","outside.xml","data.xml","bad.xml",str(root/"paint.xml"))]
    invalid.extend((xml,dict(file="paint.xml",dependencies=deps))
                   for deps in (["outside.xml"],["bad.xml"],["paint.xml"],["../unrelated.xml"],
                                ["bad.xml"]*16,[1],[None],"bad.xml"))
    invalid.extend([(compat,dict(file="wayland.xml",revision="paint.xml")),
                    (compat,dict(file="wayland.xml",revision="outside.xml")),
                    (transport,dict(file="commit.ap",routes="bad.atr")),
                    (transport,dict(file="commit.ap",routes="../foo.atr")),
                    (inputs,dict(file="large.aip")),(inputs,dict(file="bad.aip")),
                    (inputs,dict(file="input.aip",out="unused"))])
    base,denied=wire(command,valid[:1])
    assert len(base)==4 and denied[0]["error"]["code"]==-32602
    cases=valid+invalid+valid[:1]
    tools,replies=wire([*command,"--surface-sdk",sdk],cases)
    assert list(tools)==[*base,xml,compat,transport,inputs]
    for name in (xml,compat,transport,inputs):
        assert tools[name]["annotations"]=={"readOnlyHint":True,"openWorldHint":False}
    results=[]
    for i,((name,_),reply) in enumerate(zip(cases,replies)):
        payload=reply["result"]
        result=payload["structuredContent"]
        assert json.loads(payload["content"][0]["text"])==result
        if len(valid)<=i<len(valid)+len(invalid):
            assert payload["isError"] and result["error"] and str(work) not in result["error"],reply
        else:
            assert not payload["isError"] and set(tools[name]["outputSchema"]["oneOf"][0]["required"])<=result.keys()
            results.append(result)
    assert results[0]==results[-1] and results[0]["unresolved_references"]==1
    assert results[1]["interfaces"]==29 and results[1]["unresolved_references"]==0
    assert results[2]=={"compatible":True}
    assert results[3]["messages"]==3 and results[3]["routes"]==2 and results[3]["fixed"]==0
    assert results[4]["kinds"]==14 and results[4]["schema"]=="AIN1"
    assert content()==before
    print(json.dumps(dict(tools=list(tools)[4:],accepted=len(results),rejected=len(invalid),unchanged=True)))


if __name__=="__main__":
    main()
