"""Use the pre-generated SDK in standalone CMake, Swift and Aether projects."""
import json
from pathlib import Path
import shutil
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "systems"))
from support import Check, options
from wire_vectors import write


def check_receipt(t):
    # Mutate a private copy only. Check both the independent pin and invariants
    # that should still hold if somebody supplies a new, self-consistent receipt.
    sdk=t.out/"damaged"
    shutil.copytree(t.sdk,sdk)
    check=[sys.executable,"-B",t.sdk/"verify.py","--sdk",sdk,"--native"]
    t.run(*check,"--sha256","0"*64,expect=2)
    header=sdk/"include/awayland.h"
    old=header.read_bytes()
    header.write_bytes(old+b" ")
    t.run(*check,expect=2)
    header.write_bytes(old)
    marker=sdk/"extra"
    marker.symlink_to(header)
    t.run(*check,expect=2)
    marker.unlink()
    manifest=sdk/"sdk.json"
    original=manifest.read_bytes()
    data=json.loads(original)
    data["features"]["posix"]=False
    manifest.write_text(json.dumps(data))
    t.run(*check,expect=2)
    manifest.write_bytes(original)
    t.run(*check)
    return 4


def standalone(t, compiler, hosts, codecs):
    sdk=t.sdk
    inc=sdk/"include"
    wl=sdk/"protocols/wayland"
    lib=sdk/"lib"
    session={"aether":[], "hosts":[], "rejected_packages":check_receipt(t)}
    # A host should only need to pick the components it actually imports.
    project=t.out/"host project"
    project.mkdir()
    (project/"CMakeLists.txt").write_text("""cmake_minimum_required(VERSION 3.19)
project(SurfaceConsumer LANGUAGES C CXX)
include("${SDK}/cmake/AetherSurface.cmake")
include("${SDK}/cmake/AetherSurface.cmake")
add_executable(sync "${SDK}/examples/wayland.cpp")
target_compile_features(sync PRIVATE cxx_std_17)
target_link_libraries(sync PRIVATE AetherSurface::wayland_protocol)
add_executable(transport "${SDK}/examples/transport.c")
target_link_libraries(transport PRIVATE AetherSurface::transport)
add_executable(plan "${SDK}/examples/plan.c")
target_link_libraries(plan PRIVATE AetherSurface::surface_plan)
""")
    if shutil.which("cmake"):
        build=t.out/"build"
        t.run("cmake","-S",project,"-B",build,"-DSDK="+str(sdk))
        t.run("cmake","--build",build,"--parallel","1")
        t.run(build/"sync")
        t.run(build/"transport",4)
        t.run(build/"plan")
        session["hosts"].append("cmake")
    elif hosts:
        raise ValueError("missing cmake")
    if shutil.which("swiftc"):
        sample=project/"surface.swift"
        sample.write_text("""import CAetherSurface
import CAW_wayland
precondition(asc_abi() == 1 && ain_abi() == 1 && atr_abi() == 1)
precondition(asurf_abi() == 1 && asurf_plan_abi() == 1 && adelta_abi() == 1)
let client = aw_open(awp_wayland_schema(), UInt32(AW_CLIENT), 4)!
precondition(aw_abi() == 1)
aw_close(client)
""")
        libs=[lib/f"libaether_{unit}.a" for unit in ("wayland_protocol","wayland","commit","input",
                                                      "transport","surface_plan","surface","delta")]
        if codecs:
            libs.extend(["-L",codecs/"lib","-llz4","-lzstd"])
        t.run("swiftc","-warnings-as-errors","-I",inc,"-I",wl,sample,*libs,"-o",t.out/"swift",timeout=240)
        t.run(t.out/"swift")
        session["hosts"].append("swift-module")
    elif hosts:
        raise ValueError("missing swiftc")
    if compiler:
        vectors=t.out/"vectors"
        write(vectors)
        registry=t.out/"registry.o"
        t.run(*t.cc,"-c",wl/"protocol.c","-o",registry)
        # Nothing may leak in through a local stdlib path or through checkout imports.
        t.env.pop("AETHER_PATH",None)
        for name in ("commit","wayland"):
            src=project/name
            src.mkdir()
            entry=src/(name+".aeth")
            shutil.copyfile(sdk/"examples"/entry.name,entry)
            shutil.copyfile(sdk/"protocols"/name/"protocol.aeth",src/"protocol.aeth")
            options=["--link-object",registry] if name=="wayland" else []
            args=sorted(vectors.glob("*.apr")) if name=="commit" else []
            for backend in ("llvm","c"):
                exe=t.out/(name+"-"+backend)
                t.run(compiler,"build",entry,"--sysroot",sdk,"--backend",backend,"-O2",*options,"-o",exe)
                t.run(exe,*args)
                session["aether"].append(exe.name)
    return session


def main():
    parser=options(__doc__)
    parser.add_argument("--require-hosts",action="store_true")
    parser.add_argument("--codec-prefix",type=Path)
    parser.add_argument("--without-aether",action="store_true",help="use foreign consumers only")
    args=parser.parse_args()
    if not args.sdk:
        parser.error("provide the installed Surface SDK")
    t=Check(args)
    compiler=None if args.without_aether else Path(shutil.which(args.compiler) or args.compiler).resolve(strict=True)
    t.save("standalone",standalone(t,compiler,args.require_hosts,args.codec_prefix))


if __name__=="__main__":
    main()
