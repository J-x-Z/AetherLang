#!/usr/bin/env python3
"""Check a moved native Composite SDK without using repository source modules."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"scripts"))
from verify_composite import digest, verify_sdk

SOURCE = "pub fn mix(x:u32,y:u32)->u32{return (x^y)+7;}\n"
CLIENT = r'''#include "ac_bundle.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
extern void ac_slow(const void *,const void *,void *,uint64_t);
extern void ac_fast(const void *,const void *,void *,uint64_t);

int main(void) {
    assert(acp_abi()==1 && acd_abi()==1 && acx_abi()==1);
    enum { N=17 };
    uint32_t x[N+1], y[N], z[N+1];
    for (unsigned i=0;i<N;i++) {x[i]=UINT32_MAX-i*7u;y[i]=i*37u;}
    z[N]=0x23ad;
    int32_t rc=1, why=1;
    ACXStep step={.x=ACP_X,.y=ACP_Y,.domain=ACP_CPU,
                  .flags=ACP_AVAILABLE|ACP_VERIFIED,.cpu=ac_fast};
    ACXStep slow=step;
    slow.cpu=ac_slow;
    ACBVariant portable={.steps=&slow,.count=1};
    ACBVariant fixed={.n=N,.steps=&step,.count=1};
    ACBOptions opts={.budget=1024,.flags=ACB_CPU_ONLY};
    ACBModel model={.abi=1,.kind=ACD_U32,.count=1,.host=acb_host(),
                    .variants=&fixed,.portable=&portable};
    assert(model.host);
    for (int i=0;i<2;i++) {
        ACBSession *s=acb_open(&model,N,&opts,&rc);
        assert(s && !rc && acb_selection(s,&why)==1-i && why==(i?ACB_HOST:0));
        assert(acb_run(s,x,y,x+1,N)==ACX_ALIAS);
        assert(!acb_run(s,x,y,z,N));
        for (unsigned j=0;j<N;j++) assert(z[j]==(x[j]^y[j])+7u);
        assert(z[N]==0x23ad);
        ACXStats stats={0};
        assert(!acb_stats(s,&stats) && stats.runs==1 && stats.calls==1 && !stats.dispatches);
        acb_close(s);
        model.host=0;
    }
    opts.flags=ACB_REQUIRE_MATCH;
    assert(!acb_open(&model,N,&opts,&rc) && rc==ACB_HOST);
    step.flags=ACP_AVAILABLE;
    assert(!acx_prepare(&step,1,ACD_U32,N,1024,NULL,NULL,&rc) && rc==ACX_VERIFY);
    char info[AC_HOST_INFO_CAP];
    int32_t length=ac_host_info(info,sizeof info);
    assert(length>0 && strlen(info)==(size_t)length);
    puts(info);
    return 0;
}
'''

CMAKE = r'''cmake_minimum_required(VERSION 3.19)
project(CompositeClient C)
include("${KIT}/cmake/AetherComposite.cmake")
include("${KIT}/cmake/AetherComposite.cmake")
foreach(mode IN ITEMS composite shared)
  add_executable(check-${mode} client.c slow.o fast.o)
  target_link_libraries(check-${mode} PRIVATE AetherComposite::${mode})
endforeach()
'''


def kernels(kit, work, run):
    tools = kit/"bin"
    compiler, generator = tools/"aethc-native", tools/"aether-codegen"
    # Resolve a bundled stdlib module independently of the generated wrappers.
    (work/"stdlib_test.aeth").write_text(
        "use comp_plan::acp_abi; fn main()->i32 {if acp_abi()!=1{return 1;}0}\n")
    run(compiler, "build", "stdlib_test.aeth", "-O2", "--sysroot", kit, "--backend", "c",
        "--cc", tools/"aether-cc", "-o", "stdlib-test")
    run(work/"stdlib-test")
    source = work/"ac_source.aeth"
    source.write_text(SOURCE)
    checked = run(compiler, "proof-ir", source, "-O0", "--backend", "llvm", "--sysroot", kit)
    assert json.loads(checked)["format"] == "aether.checked.1"
    (work/"checked.json").write_text(checked)
    os_name = "darwin" if sys.platform == "darwin" else "linux"
    for kind, name, symbol, lanes in (("standard","slow.aeth","ac_slow",1), ("llvm","fast.ll","ac_fast",4)):
        run(generator, "emit", kind, "checked.json", name, symbol, str(lanes), os_name,
            "original" if lanes == 1 else "saturate", "mix")
    run(compiler, "build", "slow.aeth", "-O2", "--sysroot", kit, "--backend", "llvm",
        "--cc", tools/"aether-cc", "--emit-obj", "-o", "slow.o")
    run(tools/"aether-ir", "verify", "fast.ll")
    run(tools/"aether-ir", "build", "fast.ll", "-O2", "--emit-obj", "-o", "fast.o")


def clients(kit, work, run, cc):
    native = kit/"lib/libaether_composite.a"
    shared = kit/"lib"/("libaether_composite.dylib" if sys.platform=="darwin" else "libaether_composite.so")
    deps = ["-lm"] if sys.platform=="darwin" else ["-lm", "-ldl"]
    if sys.platform == "darwin":
        assert run("otool","-D",shared).splitlines()[-1] == "@rpath/"+shared.name
    (work/"client.c").write_text(CLIENT)
    reports = {}
    for mode, library in (("static", native), ("shared", shared)):
        flags = ["-Xlinker","-rpath","-Xlinker",kit/"lib"] if mode=="shared" else []
        run(cc, "-std=c11", "-O2", "-UNDEBUG", "-Wall", "-Wextra", "-Werror", "-I", kit/"include",
            "client.c", "fast.o", "slow.o", library, *flags, *deps, "-o", mode)
        reports[mode] = json.loads(run(work/mode))
    assert reports["static"] == reports["shared"]
    if shutil.which("cmake"):
        (work/"CMakeLists.txt").write_text(CMAKE)
        run("cmake","-S",".","-B","build","-DKIT="+str(kit),"-DCMAKE_C_COMPILER="+str(cc))
        run("cmake","--build","build","--parallel","1")
        for name in ("composite", "shared"):
            assert json.loads(run(work/"build"/("check-"+name))) == reports["static"]
        reports["cmake"] = ["composite","shared"]
    if sys.platform == "darwin" and shutil.which("swiftc"):
        (work/"app.swift").write_text("import CAetherComposite\n"
                                      "precondition(acp_abi()==1 && acd_abi()==1 && acx_abi()==1)\n")
        run("swiftc","-I",kit/"include","app.swift",native,"-o","swift-client")
        run(work/"swift-client")
        reports["swift"] = True
    return reports


def optimizer(kit, work, run, cc):
    command = kit/"bin/aether-opt"
    examples = kit/"examples/composite"
    output = work/"tuned model"
    hardware = json.loads(run(command, "hardware-info", "--json"))
    data = run(command, "tune", examples/"pixels.aeth", "--functions", "swizzle,blend",
               "--sizes", "17,4097", "--backends", "llvm,c,direct-llvm,isa",
               "--output", output, "--symbol", "demo", "--rounds", "7", "--warmup", "2", "--json")
    profile = json.loads(data)
    assert profile == json.loads((output/"report.json").read_bytes())
    assert profile["format"] == "aether.competition.1" and set(profile["shapes"]) == {"17", "4097"}
    assert profile["hardware"] == hardware
    assert profile["toolchain"]["compiler_sha256"] == digest(kit/"bin/aethc-native")
    assert profile["toolchain"]["generator_sha256"] == digest(kit/"bin/aether-codegen")
    assert profile["toolchain"]["driver_sha256"] == digest(kit/"bin/aether-cc")
    verified = {c["backend"] for c in profile["candidates"] if c["verified"]}
    assert {"llvm","c","direct-llvm","isa"} <= verified, profile["rejections"]
    assert all((output/name).stat().st_size for name in ("demo.h","libdemo.a","demo.c"))
    libs = ["-lm"] if sys.platform=="darwin" else ["-lm","-ldl"]
    run(cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2", "-I", kit/"include", "-I", output,
        examples/"client.c", output/"libdemo.a", kit/"lib/libaether_composite.a", *libs, "-o", "pixels")
    result = run(work/"pixels").strip()
    assert result.startswith("matched=4097 selection=") and "selection=0 " not in result
    return {"hardware": hardware, "client": result, "model_sha256": digest(output/"libdemo.a"),
            "verified": sorted(verified)}


def negative_tests(copy, expected):
    """Only touch the disposable SDK copy, and restore it after each mutation."""
    rejected = []
    def reject(label, pin=expected):
        try:
            verify_sdk(copy, pin, native=True)
        except ValueError:
            rejected.append(label)
        else:
            raise AssertionError("accepted "+label)

    reject("manifest digest", "f"*64)
    source = copy/"tools/verify/machine.py"
    original = source.read_bytes()
    try:
        source.write_bytes(original+b"# altered\n")
        reject("changed dependency")
        source.unlink()
        reject("missing dependency")
        source.symlink_to("kernel.py")
        reject("symlink")
    finally:
        source.unlink(missing_ok=True)
        source.write_bytes(original)
    tool = copy/"bin/aether-codegen"
    mode = tool.stat().st_mode
    try:
        tool.chmod(0o644)
        reject("tool permissions")
    finally:
        tool.chmod(mode)
    manifest = copy/"sdk.json"
    archive = copy/"lib/libaether_composite.a"
    data, library = manifest.read_bytes(), archive.read_bytes()
    try:
        # A consistently rehashed but malformed archive must also fail.
        archive.write_bytes(library[:-16])
        record = json.loads(data)
        record["files"]["lib/libaether_composite.a"] = digest(archive)
        manifest.write_text(json.dumps(record))
        reject("truncated archive", None)
    finally:
        archive.write_bytes(library)
        manifest.write_bytes(data)
    verify_sdk(copy, expected, native=True)
    return rejected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--cc", help="compiler for native C clients, default SDK aether-cc")
    parser.add_argument("--sha256", help="expected SHA-256 of the external SDK manifest")
    args = parser.parse_args()
    if not __debug__:
        parser.error("verification requires assertions")
    sdk = args.sdk.resolve(strict=True)
    package = verify_sdk(sdk, args.sha256, native=True)
    pin = digest(sdk/"sdk.json")
    work = args.work_dir.resolve()
    if work == sdk or sdk in work.parents:
        parser.error("keep the test directory outside the SDK")
    work.mkdir(parents=True, exist_ok=True)
    if any(work.iterdir()):
        parser.error("choose an empty work directory")
    kit = work/"relocated Ω"/"Composite SDK"
    shutil.copytree(sdk, kit)
    verify_sdk(kit, pin, native=True)
    tmp = work/"tmp"
    tmp.mkdir()
    cc = Path(shutil.which(args.cc) or args.cc).absolute() if args.cc else kit/"bin/aether-cc"
    env = dict(os.environ, TMPDIR=str(tmp), CC=str(kit/"bin/aether-cc"), AETHER_IR_CC=str(kit/"bin/aether-cc"),
               AETHER_PYTHON=sys.executable, PATH=str(kit/"bin")+os.pathsep+os.environ["PATH"],
               CLANG_MODULE_CACHE_PATH=str(tmp/"modules"), SWIFT_MODULE_CACHE_PATH=str(tmp/"swift"))
    for key in ("AETHC", "AETHER_PATH", "AETHER_BACKEND", "AETHER_SYSROOT", "PYTHONPATH"):
        env.pop(key, None)
    def run(*cmd):
        return subprocess.check_output(cmd, env=env, cwd=work, text=True, timeout=300)
    verified = json.loads(run(sys.executable,"-I","-B",kit/"verify.py","--native","--sha256",pin))
    assert verified["sha256"] == pin
    kernels(kit, work, run)
    (work/"add.ll").write_text("define i8 @add(i8 %x) {\n  %a = add i8 %x, 0\n  ret i8 %a\n}\n")
    (work/"id.ll").write_text("define i8 @add(i8 %x) {\n  ret i8 %x\n}\n")
    comparison = json.loads(run(kit/"bin/aether-ir", "compare", "add.ll", "id.ll", "--function", "add",
                                "--mode", "bounded", "--json"))
    assert comparison["status"] == "bounded_verification"
    report = {"sdk": pin, "backend": package["backend"], "files": len(package["files"]),
              "comparison": comparison["status"], "clients": clients(kit, work, run, cc),
              "tuning": optimizer(kit, work, run, cc)}
    verify_sdk(kit, pin, native=True)
    report["rejected"] = negative_tests(kit, pin)
    (work/"sdk-test.json").write_text(json.dumps(report, indent=2, sort_keys=True)+"\n")
    print(json.dumps({"sdk": pin, "backend": package["backend"], "clients": sorted(report["clients"]),
                      "pixels": report["tuning"]["client"], "rejections": len(report["rejected"])}))


if __name__ == "__main__":
    main()
