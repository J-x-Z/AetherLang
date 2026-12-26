"""Compile a Wayland bundle and exercise real host bindings and lifecycle rules."""
import hashlib
import json
from pathlib import Path
import shutil
import sys
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "systems"))
from support import Check, options, ROOT

NATIVE = ROOT / "runtime/surface"
TOOLS = ROOT / "tools/protocol"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def protocol_checks(t, tool, inputs, dst, extra):
    sources = [inputs / "xml" / p for p in ("wayland.xml", "xdg-shell.xml", "viewporter.xml",
                                          "fractional-scale-v1.xml")] + [inputs / "paint.xml"]
    xml = [tool, "wayland"]
    t.run(*xml, "check", *sources)
    check = json.loads(t.run(*xml,"check",sources[-1]))
    assert check["unresolved_references"] == 1
    t.run(*xml,"generate",sources[-1],"--out",dst,expect=1)
    t.run(*xml,"generate",sources[0],sources[0],"--out",dst,expect=1)
    assert not dst.exists()
    summary = json.loads(t.run(*xml, "generate", *sources, "--out", dst))
    assert summary["interfaces"]==33 and summary["messages"]==189 and not summary["unresolved_references"]
    files = {f.name:digest(f) for f in dst.iterdir()}
    assert set(files)=={"protocol.ir.json","protocol.c","protocol.h","protocol.hpp","protocol.aeth",
                        "protocol.rs","module.modulemap","Protocol.swift","fixtures.json"}
    t.run(*xml,"generate",*sources,"--out",dst,expect=1)
    assert files == {f.name:digest(f) for f in dst.iterdir()}
    ir = json.loads((dst/"protocol.ir.json").read_text())
    assert ir["schema"]=="aether.protocol.ir.v1" and ir["wire"]=="wayland"
    assert ir["header"]==8 and len(ir["enums"])==42
    assert sum(len(x["entries"]) for x in ir["enums"])==278
    assert sum(len(x["args"]) for x in ir["messages"])==297
    fixtures=json.loads((dst/"fixtures.json").read_text())["messages"]
    assert len(fixtures)==len(ir["messages"])
    assert next(m for m in fixtures if m["name"]=="bind")["signature"]=="usun"
    assert next(m for m in fixtures if m["name"]=="import")["signature"]=="?onh?safiu"
    assert len([m for m in ir["messages"] if m["flags"]&1])>=20
    assert any(e["name"]=="options" and e["bitfield"]==1 for e in ir["enums"])
    invalid=[
        b'<protocol name="p"/>',b'<protocol name="p"><bad/></protocol>',
        b'<!DOCTYPE protocol [<!ENTITY v "x">]><protocol name="p"><interface name="&v;" version="1"><request name="x"/></interface></protocol>',
        b'<protocol name="p">\0</protocol>',
        b'<protocol name="p"><interface name="x" version="0"/></protocol>',
    ]
    boundaries=['<arg name="id" type="uint"/>','<request name="x" extra="bad"/>',
                '<request name="x" since="4"/>','<request name="x"/><request name="x"/>',
                '<event name="x" type="unsupported"/>','<event name="x" since="2"/><event name="y"/>',
                '<enum name="x" bitfield="maybe"/>','<enum name="x"><entry name="n" value="4294967296"/></enum>',
                '<request name="bad-name"/>','<request name="bad&quot;name"/>',
                '<request name="r"><arg type="uint" name="v" allow-null="true"/></request>',
                '<request name="r"><arg type="double" name="v"/></request>',
                '<request name="r"><arg type="uint" name="v" enum="undefined"/></request>',
                '<request name="r"><arg type="new_id" name="one"/><arg type="new_id" name="two"/></request>',
                '<request name="r"><arg type="object" name="id" interface="missing"/></request>',
                '<request name="r">'+''.join(f'<arg name="arg{i}" type="int"/>' for i in range(33))+'</request>']
    def document(body):
        return ('<protocol name="p"><interface name="x" version="3">'+body+'</interface></protocol>').encode()
    invalid.extend(map(document,boundaries))
    invalid.extend([
        document('<request name="go_request_next"/></interface>'
                 '<interface name="x_request_go" version="1"><request name="next"/>'),
        document('<enum name="a"><entry name="b_c" value="0"/></enum>'
                 '<enum name="a_b"><entry name="c" value="1"/></enum>'),
        document('<request name="r"/></interface><interface name="id_x" version="1"><request name="r"/>'),
        document('<event name="delete_id" type="destructor"><arg name="id" type="uint"/></event>')
            .replace(b'name="x"',b'name="wl_display"'),
        document('<event name="error"><arg name="object" type="object"/><arg name="code" type="uint"/>'
                 '<arg name="message" type="string" allow-null="true"/></event>')
            .replace(b'name="x"',b'name="wl_display"'),
    ])
    bad=dst.parent/"bad.xml"
    for data in invalid:
        bad.write_bytes(data)
        t.run(*xml,"generate",bad,"--out",dst.parent/"invalid",expect=1)
        assert not (dst.parent/"invalid").exists()
    t.run(*xml,"compat",sources[0],sources[0])
    original=dst.parent/"before.xml"
    original.write_bytes(document('<event name="ready"><arg name="v" type="int"/></event>'))
    for change in ('<event name="ready"><arg name="v" type="uint"/></event>',
                   '<event name="ready"><arg name="v" type="int"/></event><event name="new"/>'):
        bad.write_bytes(document(change))
        t.run(*xml,"compat",original,bad,expect=1)
    bad.write_bytes(document('<event name="ready"><arg name="v" type="int"/></event>'
                             '<event name="new" since="4"/>').replace(b'version="3"',b'version="4"'))
    t.run(*xml,"compat",original,bad)
    reference={}
    if extra:
        # Independent parse of all installed extension documents, including
        # versions which deliberately redefine an earlier interface name.
        for file in sorted(extra.rglob("*.xml")):
            parsed=ET.parse(file)
            got=json.loads(t.run(*xml,"check",file))
            for name,tag in (("interfaces","interface"),("arguments","arg"),("entries","entry"),("enums","enum")):
                assert got[name]==len(list(parsed.iter(tag)))
            assert got["messages"]==sum(len(list(parsed.iter(t))) for t in ("request","event"))
            reference[str(file.relative_to(extra))] = digest(file)
        assert reference
    return dict(summary=summary,files=files,rejections=len(invalid),extra=reference)


def main():
    parser=options(__doc__)
    parser.add_argument("--xml-root",type=Path)
    parser.add_argument("--require-hosts",action="store_true")
    args=parser.parse_args()
    t=Check(args)
    inc=t.sdk/"include" if t.sdk else NATIVE
    examples=t.sdk/"examples" if t.sdk else ROOT/"examples/surface"
    reports={}
    outputs=None
    for backend in t.backends:
        work=t.out/backend
        work.mkdir()
        gen=work/"gen"
        if t.sdk:
            tool=t.sdk/"bin/aether-protocol"
            lib=t.sdk/"lib/libaether_wayland.a"
        else:
            reader=work/"xml.o"
            t.run(*t.cc,"-c",TOOLS/"xml_reader.c","-o",reader)
            tool=t.build(TOOLS/"driver.aeth",backend,"aether-protocol",False,["--link-object",reader,"-l","expat"])
            lib=t.library("wayland","sys_wayland",backend)
        result=protocol_checks(t,tool,examples,gen,args.xml_root)
        assert not outputs or outputs==result["files"]
        outputs=result["files"]
        bindings=work/"protocol.o"
        t.run(*t.cc,"-I",inc,"-c",gen/"protocol.c","-o",bindings)
        t.run(*t.cc,"-I",inc,"-I",gen,HERE/"wayland.c",bindings,lib,"-o",work/"check")
        result["runtime"]=json.loads(t.run(work/"check"))
        assert result["runtime"]["messages"]==150000
        t.run("clang++","-std=c++17","-Werror","-Wall","-Wextra","-O2","-I",inc,"-I",gen,
              examples/"wayland.cpp",bindings,lib,"-o",work/"cpp")
        t.run(work/"cpp")
        hosts=["c","cpp"]
        if not t.sdk:
            shutil.copyfile(examples/"wayland.aeth",gen/"wayland.aeth")
            exe=t.build(gen/"wayland.aeth",backend,"example",False,["--link-object",bindings])
            t.run(exe)
            hosts.append("aether")
        if shutil.which("rustc"):
            rust_src=(t.sdk/"rust/wayland" if t.sdk else NATIVE/"rust")/"lib.rs"
            rust=["rustc","--edition=2021","-O","-D","warnings"]
            runtime=work/"libaether_wayland.rlib"
            crate=work/"libwayland_generated.rlib"
            t.run(*rust,"--crate-type=rlib","--crate-name=aether_wayland",rust_src,"-o",runtime,timeout=240)
            t.run(*rust,"--crate-type=rlib","--crate-name=wayland_generated","--extern",
                  f"aether_wayland={runtime}",gen/"protocol.rs","-o",crate,timeout=240)
            t.run(*rust,"--extern",f"wayland_generated={crate}","-L",work,examples/"wayland.rs",
                  "-C",f"link-arg={bindings}","-C",f"link-arg={lib}","-o",work/"rs",timeout=240)
            t.run(work/"rs")
            hosts.append("rust")
        if shutil.which("swiftc"):
            t.run("swiftc","-parse-as-library","-O","-warnings-as-errors","-I",gen,"-I",inc,
                  gen/"Protocol.swift",examples/"wayland.swift",bindings,lib,"-o",work/"swift",timeout=240)
            t.run(work/"swift")
            hosts.append("swift")
        if args.require_hosts:
            assert "rust" in hosts and "swift" in hosts
        result["hosts"]=hosts
        reports[backend]=result
    t.save("wayland",reports)


if __name__=="__main__":
    main()
