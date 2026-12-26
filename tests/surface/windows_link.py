#!/usr/bin/env python3
"""Cross-compile Windows Surface SDK consumers, link PE32+ and inspect them without executing."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import struct
import sys

TESTS=Path(__file__).resolve().parent
sys.path.insert(0,str(TESTS.parent/"systems"))
sys.path.insert(0,str(TESTS.parents[1]/"scripts"))
from support import Check
from abi_inventory import client, declarations, symbols
from verify_surface import digest, verify_sdk


MACHINES={"x86_64":0x8664,"aarch64":0xaa64}
LIBS=("surface_plan","surface","input","commit","delta","wayland_protocol","wayland",
      "transport","protocol_io","protocol","region","ir","pool","transfer")
STUBS={"atr_create":"ATR_UNAVAILABLE","atr_import_fd":"ATR_UNAVAILABLE",
       "atr_export_fd":"ATR_UNAVAILABLE","atr_send_fd":"ATR_UNAVAILABLE",
       "atr_receive_fd":"ATR_UNAVAILABLE","ap_socket_transport":"AP_UNSUPPORTED"}
EXAMPLES=("surface","plan","input","delta")


def archives(t,reader,manifest):
    arch=manifest["arch"]
    assert manifest["system"]=="Windows" and manifest["target"]==arch+"-pc-windows-gnu"
    assert not manifest["tools"] and not (t.sdk/"bin").exists()
    features=manifest["features"]
    assert not features["posix"] and not features["iosurface"] and not features["video"]
    assert not features["codecs"]
    assert not (t.sdk/"include/awayland_io.h").exists()
    assert not (t.sdk/"include/adelta_video.h").exists()
    assert set(LIBS)==set(manifest["archives"])
    paths={name:t.sdk/"lib"/("libaether_"+name+".a") for name in LIBS}
    assert set(paths.values())==set((t.sdk/"lib").glob("*.a"))
    report=t.run(reader,"--file-headers",*paths.values())
    expected=Counter((lib,obj) for lib,objs in manifest["archives"].items() for obj in objs)
    members=Counter(re.findall(r"^File: .*libaether_(\w+)\.a\(([^)]+)\)$",report,re.M))
    assert expected==members,(expected-members,members-expected)
    machines=re.findall(r"Machine: \S+ \((0x\w+)\)",report)
    assert len(machines)==sum(members.values()) and all(int(x,16)==MACHINES[arch] for x in machines)
    return paths,len(machines)


def inventory(t,args,manifest,paths):
    # Parse the Windows declarations, including _WIN32 conditional sections.
    # These headers need only Clang's freestanding stdint.h and stddef.h.
    flags=[args.clang,"--target="+manifest["target"],"-ffreestanding","-std=c11",
           "-Wno-pragma-once-outside-header","-I",t.sdk/"include"]
    headers=sorted((t.sdk/"include").glob("*.h"))
    headers.remove(t.sdk/"include/asurface_plan_graphics.h")  # requires the companion Graphics SDK
    headers.extend(t.sdk/"protocols"/name/"protocol.h" for name in ("wayland","commit"))
    table={p.relative_to(t.sdk).as_posix():declarations(t,flags,p) for p in headers}
    names={fn for group in table.values() for fn in group["functions"]}
    assert {"awp_wayland_schema","aw_decode","asys_abi","asys_execute","asc_encode","ain_take",
            "asurf_commit","asurf_plan_stage","adelta_encode","atr_attach","atr_bind_ring",
            "ag_pool_new","ag_transfer_plan","ag_pace_new","ap_publish",*STUBS}<=names
    assert not {"atr_import_surface","atr_send_surface","atr_receive_surface"}&names
    providers={name:sorted(names & symbols(t,args.nm,path,{"T","W"})) for name,path in paths.items()}
    present={fn for entries in providers.values() for fn in entries}
    result=dict(headers=table,providers=providers,missing=sorted(names-present),
                unused=sorted(k for k,v in providers.items() if not v))
    (t.out/"public-api.json").write_text(json.dumps(result,indent=2)+"\n")
    assert not result["missing"] and not result["unused"],(result["missing"],result["unused"])
    return names,client(t,headers,sorted(names))


def relocations(t,reader,objects):
    report=t.run(reader,"--relocations",*objects)
    return set(re.findall(r"IMAGE_REL_\w+ (\w+) \(",report))


def verify_pe(t,reader,exe,arch):
    data=exe.read_bytes()
    assert data[:2]==b"MZ"
    offset,=struct.unpack_from("<I",data,60)
    assert data[offset:offset+4]==b"PE\0\0"
    machine,sections=struct.unpack_from("<HH",data,offset+4)
    assert machine==MACHINES[arch] and sections>0
    report=t.run(reader,"--file-headers","--coff-imports",exe)
    assert "Magic: 0x20B" in report and "IMAGE_SUBSYSTEM_WINDOWS_CUI" in report
    assert "IMAGE_FILE_EXECUTABLE_IMAGE" in report and "IMAGE_FILE_DLL " not in report
    assert int(re.search(r"AddressOfEntryPoint: (0x\w+)",report)[1],16)
    imports={}
    for block in re.findall(r"Import \{([^}]+)\}",report):
        dll=re.search(r"Name: (\S+)",block)[1].lower()
        imports[dll]=re.findall(r"Symbol: (\S+)",block)
    crt={symbol for dll,items in imports.items() for symbol in items
         if dll.startswith("api-ms-win-crt-") or dll in ("msvcrt.dll","ucrtbase.dll")}
    assert {"calloc","free"}<=crt and {"_assert","_wassert"} & crt,crt
    assert all(not dll.startswith(("aether","libaether","expat","libexpat","libwayland",
                                   "liblz4","libzstd","ws2_32.")) for dll in imports)
    return dict(machine=hex(machine),sections=sections,bytes=len(data),sha256=digest(exe),imports=imports)


def stub_values(t,tool,arch,paths):
    # Linkability alone cannot distinguish portable adapters from Windows stubs.
    # Verify the actual constant return in the two supported COFF targets.
    report=t.run(tool,"--no-show-raw-insn","--disassemble",
                 paths["transport"],paths["protocol_io"])
    literal=r"movl\s+\$(-?(?:0x)?[0-9a-f]+),\s*%eax" if arch=="x86_64" else \
            r"mov\s+w0,\s*#(-?(?:0x)?[0-9a-f]+)"
    values={}
    for name,status in STUBS.items():
        body=re.search(rf"(?ms)^[0-9a-f]+ <{name}>:(.*?\bretq?\b)",report)
        assert body and not re.search(r"<[^>]+>:",body[1]),name
        immediates=re.findall(literal,body[1],re.I)
        assert len(immediates)==1,(name,body[1])
        code=-8 if status=="ATR_UNAVAILABLE" else -13
        assert int(immediates[0],0)&0xffffffff==code&0xffffffff,(name,immediates)
        values[name]=dict(status=status,code=code)
    return values


def build(t,args,m,paths,names,inventory_source):
    arch=m["arch"]
    target=arch+"-windows-gnu"
    inc=t.sdk/"include"
    cc=[args.zig,"cc","-target",target,"-O2","-UNDEBUG","-std=c11","-Wall","-Wextra",
        "-Werror","-I",inc,"-I",t.sdk,"-I",t.sdk/"protocols"]
    # Keep all CRT and linker work serial even on a cold Zig cache.
    link=[args.zig,"build-exe","-j1","-target",target,"-lc","-O","ReleaseFast","-fstrip",
          "--subsystem","console"]
    inv=t.out/"inventory.obj"
    t.run(*cc,"-Dmain=windows_inventory","-c",inventory_source,"-o",inv)
    missing=names-relocations(t,args.readobj,[inv])
    assert not missing,sorted(missing)
    objects=[]
    for example in EXAMPLES:
        obj=t.out/(example+".obj")
        t.run(*cc,"-Dmain=windows_"+example,"-c",t.sdk/f"examples/{example}.c","-o",obj)
        objects.append(obj)
    obj=t.out/"windows_client.obj"
    t.run(*cc,"-c",TESTS/"windows_client.c","-o",obj)
    objects.append(obj)
    used=relocations(t,args.readobj,objects)
    required={"windows_"+k for k in EXAMPLES}|{"windows_inventory","asys_abi","atr_bind_ring",
        "ap_acquire","awp_wayland_schema","aw_open","aw_decode","asurf_commit","asurf_plan_stage",
        "ain_take","adelta_encode","atr_attach",*STUBS}
    assert required<=used,sorted(required-used)
    exe=t.out/"surface.exe"
    t.run(*link,*objects,inv,*paths.values(),"-femit-bin="+str(exe),timeout=900)
    pe=verify_pe(t,args.readobj,exe,arch)
    assert {"QueryPerformanceCounter","QueryPerformanceFrequency"}<=set(pe["imports"]["kernel32.dll"])
    # The installed C++17 Wayland example exercises the generated RAII wrappers
    # and schema, without relying on a host compositor or POSIX sockets.
    cpp=t.out/"wayland.obj"
    t.run(args.zig,"c++","-target",target,"-std=c++17","-fno-exceptions","-fno-rtti",
          "-O2","-UNDEBUG","-I",inc,"-I",t.sdk/"protocols/wayland",
          "-c",t.sdk/"examples/wayland.cpp","-o",cpp,timeout=300)
    cpp_used=relocations(t,args.readobj,[cpp])
    assert {"awp_wayland_schema","aw_open","aw_close","aw_encode","aw_decode"}<=cpp_used
    exe=t.out/"wayland.exe"
    t.run(*link,cpp,paths["wayland_protocol"],paths["wayland"],"-femit-bin="+str(exe),timeout=900)
    return dict(c=pe,cpp=verify_pe(t,args.readobj,exe,arch),calls=sorted(used&names),
                cpp_calls=sorted(cpp_used&names))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sdk",type=Path,required=True)
    p.add_argument("--work-dir",type=Path,required=True)
    p.add_argument("--zig",default="zig")
    p.add_argument("--clang",default="clang")
    p.add_argument("--nm",default="llvm-nm")
    p.add_argument("--readobj",default="llvm-readobj")
    p.add_argument("--objdump",default="llvm-objdump")
    args=p.parse_args()
    t=Check(args)
    m=verify_sdk(t.sdk)
    paths,members=archives(t,args.readobj,m)
    names,src=inventory(t,args,m,paths)
    stubs=stub_values(t,args.objdump,m["arch"],paths)
    linked=build(t,args,m,paths,names,src)
    report=dict(target=m["target"],backend=m["backend"],sdk_sha256=digest(t.sdk/"sdk.json"),
                archives=len(paths),members=members,public_functions=len(names),examples=list(EXAMPLES),
                client=linked,stub_returns=stubs,features=m["features"],target_execution=False,
                posix_examples_excluded=["routes.c","transport.c"],host_tools_included=False,
                optional_graphics_header_excluded="asurface_plan_graphics.h",
                zig=t.run(args.zig,"version").strip(),compiler=m["compiler"],
                clang=t.run(args.clang,"--version").splitlines()[0])
    (t.out/"windows_link.json").write_text(json.dumps(report,indent=2)+"\n")
    print(json.dumps(dict(target=m["target"],backend=m["backend"],archives=len(paths),members=members,
                          public_functions=len(names),client_functions=len(linked["calls"]),
                          c_sha256=linked["c"]["sha256"],cpp_sha256=linked["cpp"]["sha256"],
                          target_execution=False)))


if __name__=="__main__":
    main()
