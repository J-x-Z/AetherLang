#!/usr/bin/env python3
"""Same-input native LLVM comparison on a macOS host. All builds are serial."""
import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import shlex
import statistics
import subprocess
import sys
import time

from incremental import parse as cache_result
from measure import ROOT,checksum,sample


CORE = r'''use simd::{f32x4_load,f32x4_store,f32x4_add,f32x4_mul,f32x4_splat};
extern "C" { fn sqrt(x:f64)->f64; }

#[no_mangle]
pub fn mx_pixels(s:*u32,d:*u32,n:u32) {
    let mut i:u32=0;
    while i<n {
        let v:u32=s[i];
        d[i]=(v&4278255360)|((v&255)<<16)|((v>>16)&255);
        i+=1;
    }
}
#[no_mangle]
pub fn mx_float(x:*f32,y:*f32,d:*f32,n:u32) {
    let mut i:u32=0;
    while i<n {d[i]=x[i]*0.75+y[i];i+=1;}
}
#[no_mangle]
pub fn mx_simd(x:*f32,y:*f32,d:*f32,n:u32) {
    let stop:u32=n&4294967292;
    let mut i:u32=0;
    let k:f32x4=f32x4_splat(0.75);
    while i<stop {
        f32x4_store(d+i,f32x4_add(f32x4_mul(f32x4_load(x+i),k),f32x4_load(y+i)));
        i+=4;
    }
    while i<n {d[i]=x[i]*0.75+y[i];i+=1;}
}
#[no_mangle]
pub fn mx_copy(s:*u8,d:*u8,n:u32) {
    let mut i:u32=0;
    while i<n {d[i]=s[i];i+=1;}
}
#[no_mangle]
pub fn mx_norm(x:*f32,n:u32)->f64 {
    let mut acc:f64=0.0;let mut i:u32=0;
    while i<n {
        let v:f64=x[i] as f64;
        acc+=sqrt(v*v+1.0);i+=1;
    }
    acc
}
'''

HOST = r'''#include <assert.h>
#include <inttypes.h>
#include <math.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
extern void mx_pixels(const uint32_t *,uint32_t *,uint32_t);
extern void mx_float(const float *,const float *,float *,uint32_t);
extern void mx_simd(const float *,const float *,float *,uint32_t);
extern void mx_copy(const uint8_t *,uint8_t *,uint32_t);
extern double mx_norm(const float *,uint32_t);
enum { N=65539, REPEAT=24, SAMPLES=11, MODES=6 };
static uint32_t src[N+1],dst[N+1];
static float x[N+1],y[N+1],z[N+1];
static double norm,target;
static const char *names[MODES]={"pixels","float","simd","copy","norm","two_threads"};
static uint64_t clockns(void) {return clock_gettime_nsec_np(CLOCK_UPTIME_RAW);}
static uint32_t pixel(uint32_t x) {
    return (x&0xff00ff00u)|((x<<16)&0xff0000u)|((x>>16)&255u);
}
static void verify(int mode,unsigned n) {
    if(mode==3) {
        assert(!memcmp((uint8_t*)src+1,(uint8_t*)dst+1,n));
        assert(((uint8_t*)dst)[0]==0x5a && ((uint8_t*)dst)[n+1]==0x5a);
    } else if(mode==4) {
        assert(!memcmp(&norm,&target,sizeof norm));
    } else if(mode==1 || mode==2) {
        for(unsigned i=0;i<n;i++) {
            float expected=x[i]*0.75f+y[i];
            assert(!memcmp(z+i,&expected,4));
        }
        assert(z[n]==-1111.0f);
    } else {
        for(unsigned i=0;i<n;i++) assert(dst[i]==pixel(src[i]));
        assert(dst[n]==0x5a5a5a5a);
    }
}
typedef struct {unsigned lo,n,repeat;} Slice;
static void *worker(void *arg) {
    Slice *s=arg;
    for(unsigned i=0;i<s->repeat;i++) mx_pixels(src+s->lo,dst+s->lo,s->n);
    return NULL;
}
static uint64_t batch(int mode,unsigned n,unsigned repeat) {
    memset(dst,0x5a,sizeof dst);
    for(unsigned i=0;i<=N;i++) z[i]=-1111.0f;
    if(mode==4) {
        target=0;
        for(unsigned i=0;i<n;i++) target+=sqrt((double)x[i]*x[i]+1.);
    }
    unsigned units=mode==3?n*4:n;
    uint64_t start=clockns();
    if(mode==5) {
        Slice slices[2]={{0,n/2,repeat},{n/2,n-n/2,repeat}};
        pthread_t threads[2];
        for(unsigned i=0;i<2;i++) assert(!pthread_create(threads+i,NULL,worker,slices+i));
        for(unsigned i=0;i<2;i++) assert(!pthread_join(threads[i],NULL));
    } else {
        for(unsigned i=0;i<repeat;i++) {
            if(mode==0) mx_pixels(src,dst,n);
            if(mode==1) mx_float(x,y,z,n);
            if(mode==2) mx_simd(x,y,z,n);
            if(mode==3) mx_copy((const uint8_t*)src+1,(uint8_t*)dst+1,units);
            if(mode==4) norm=mx_norm(x,n);
        }
    }
    uint64_t dt=clockns()-start;
    verify(mode,units);
    return dt;
}
int main(int argc,char **argv) {
    if(argc==1) return 0;
    assert(argc==2 && !strcmp(argv[1],"run"));
    for(unsigned i=0;i<N;i++) {
        src[i]=(i*1664525u+1013904223u)^0x80ff00a5u;
        x[i]=((int)(i%4093)-2000)*0.015625f;
        y[i]=((int)(i%257)-128)*0.03125f;
    }
    const unsigned edge[]={0,1,3,4,5,15,16,17,513};
    for(int mode=0;mode<MODES;mode++)
        for(unsigned j=0;j<sizeof edge/sizeof *edge;j++) batch(mode,edge[j],1);
    puts(__clang_version__);
    puts("trial,operation,units,elapsed_ns");
    for(int t=-1;t<SAMPLES;t++) for(int i=0;i<MODES;i++) {
        int mode=(i+t+MODES)%MODES;
        uint64_t dt=batch(mode,N,REPEAT);
        if(t>=0) printf("%d,%s,%u,%"PRIu64"\n",t,names[mode],N*REPEAT*(mode==3?4:1),dt);
    }
    uint64_t bits;
    memcpy(&bits,&norm,8);
    printf("result,%016"PRIx64",%08x,%08x\n",bits,pixel(src[0]),pixel(src[N-1]));
    return 0;
}
'''

PROJECT = {
    "Jxz.toml": '[package]\nname = "matrix"\nversion = "0.1.0"\n',
    "src/main.aeth": r'''use ops::{id,minus};
use values::number;
extern "C" {fn printf(s:*u8,...)->i32;}
fn main()->i32 {printf("value=%d\n",minus(id(number())));0}
''',
    "src/ops.aeth": "pub fn id<T>(x:T)->T{x} pub fn minus(n:i32)->i32{n-10}\n",
    "src/values.aeth": "pub fn number()->i32{52}\n",
}
CROSS = "#[no_mangle] pub fn weighted(a:u32,b:u32)->u32{a*33+b}\n"
CASES = {
    "script": ("script04/grouping.ath", "你好，Aether! ' []\n".encode()),
    "ffi": ("ffi_variadic.aeth", b""),
    "async_generic": ("async04/generic_composition.aeth", b""),
}
OPS = ("pixels", "float", "simd", "copy", "norm", "two_threads")


def require(test, detail):
    if not test:
        raise RuntimeError(detail)


def artifact(path):
    return {"sha256": checksum(path), "bytes": path.stat().st_size}


def distribution(samples):
    return {"samples": samples, "min": min(samples), "p50": statistics.median(samples),
            "p95": sorted(samples)[math.ceil(.95 * len(samples))-1], "max": max(samples)}


def timings(data, version):
    lines = data.decode().splitlines()
    require(lines[0].split()[0] == version and lines[-1].startswith("result,"), lines[:2])
    raw = {op: [] for op in OPS}
    for row in csv.DictReader(lines[1:-1]):
        op = row["operation"]
        units = int(row["units"])
        ns = int(row["elapsed_ns"])
        require(int(row["trial"]) == len(raw[op]) and ns > 0 and
                units == 65539 * 24 * (4 if op == "copy" else 1), row)
        raw[op].append(round(ns/units, 6))
    require(all(len(v) == 11 for v in raw.values()), "missing trials")
    return lines[-1], {op: distribution(v) for op, v in raw.items()}


def codegen(ir, asm):
    def group(key):
        match = re.search(r'^target '+key+r' = "([^"]+)"', ir, re.M)
        require(match, "missing "+key)
        return match[1]
    result = {"triple": group("triple"), "layout": group("datalayout"), "functions": {}}
    blocks = dict(re.findall(r"^_mx_(\w+):\n(.*?)(?=^_|\Z)", asm, re.M | re.S))
    for name in OPS[:-1]:
        body = re.search(r"^define [^\n]*@mx_"+name+r"\(.*?^}", ir, re.M | re.S)
        require(body and name in blocks, "missing IR or assembly for "+name)
        ops = re.findall(r"^[0-9a-f]+\s+(\S+)", blocks[name], re.M)
        require(ops, "empty assembly for "+name)
        result["functions"][name] = {
            "instructions": len(ops),
            "vector_ir": sorted(set(re.findall(r"<\d+ x \w+>", body[0]))),
            "vector_ops": sorted(set(op for op in ops if re.search(r"\.\d+[bhsd]$", op))),
            "opcode_sha256": hashlib.sha256("\n".join(ops).encode()).hexdigest(),
        }
    require(result["functions"]["simd"]["vector_ops"], "expected SIMD arithmetic")
    return result


def compare(args, work, prefix):
    cc = ROOT / "scripts/aether-cc"
    clang = prefix / "bin/clang"
    version = subprocess.check_output([clang, "-dumpversion"], text=True).strip()
    require(re.fullmatch(r"(21|22|23)\.\d+\.\d+", version), version)
    out = work / version
    out.mkdir()
    env = dict(os.environ, CC=str(cc), AETHER_IR_CC=str(cc), AETHC=str(args.compiler),
               AETHER_LLVM_PREFIX=str(prefix), AETHER_LLVM_VERSION=version,
               AETHER_LLVM_CPU=args.cpu, AETHER_PATH=str(ROOT/"stdlib"), AETHER_BACKEND="llvm",
               PATH=str(prefix/"bin")+os.pathsep+os.environ["PATH"])
    report = {"env": {k: env.get(k) for k in (
        "AETHER_LLVM_PREFIX", "AETHER_LLVM_VERSION", "AETHER_LLVM_CPU", "AETHER_IR_CC",
        "SDKROOT", "AETHER_PATH", "AETHER_BACKEND", "CC", "AETHC", "PATH")},
        "commands": {}, "programs": {}, "cache": {}, "cross": {}}

    def run(label, cmd, *, cwd=out, cross=False, product=None):
        local = env.copy()
        if cross:
            local.pop("AETHER_LLVM_CPU")
        data, meta = sample(cmd, cwd=cwd, env=local, timeout=300)
        info = dict(meta, argv=list(map(str, cmd)), cwd=str(cwd), stdout_sha256=hashlib.sha256(data).hexdigest())
        if cross:
            info["unset"] = ["AETHER_LLVM_CPU"]
        if product:
            info["product"] = artifact(product)
        report["commands"][label] = info
        return data

    def build(label, source, dest, *flags, cross=False):
        return run(label, [args.compiler, "build", source, "--sysroot", ROOT, "--cc", cc,
                           "--backend", "llvm", "-O2", *flags, "-o", dest],
                   product=dest, cross=cross)

    # Keep the driver's own verbose probe separate from all timings.
    probe = [str(cc), "-###", "-O2", "-c", str(work/"host.c"), "-o", str(out/"host.o")]
    trace = subprocess.check_output(probe, stderr=subprocess.STDOUT, cwd=out, env=env, text=True)
    (out/"driver.txt").write_text(shlex.join(probe)+"\n"+trace)
    cc1 = next(shlex.split(line) for line in trace.splitlines() if '"-cc1"' in line)
    require(Path(cc1[0]).resolve() == clang.resolve() and
            cc1[cc1.index("-target-cpu")+1] == args.cpu, cc1)
    report["clang"] = run("clang", [cc, "--version"]).decode().strip()
    report["cc1"] = cc1
    require("version "+version in report["clang"] and
            run("llvm_version", [args.compiler, "--llvm-version"]).decode().strip() == version,
            report["clang"])
    print(version, cc1[0], args.cpu, flush=True)
    obj, ir, exe = out/"core.o", out/"core.ll", out/"bench"
    build("core", work/"core.aeth", obj, "--emit-obj")
    run("link_host", [cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2", "-ffp-contract=off",
                      "-pthread", work/"host.c", obj, "-o", exe, "-lm"], product=exe)
    startup = []
    for _ in range(10):
        start = time.perf_counter_ns()
        got = subprocess.check_output([exe], cwd=out, env=env, timeout=30)
        startup.append(time.perf_counter_ns()-start)
        require(not got, "expected empty startup")
    report["startup_ns"] = {"argv": [str(exe)], "first": startup[0], "warm": distribution(startup[1:])}
    data = run("benchmark", [exe, "run"])
    (out/"samples.csv").write_bytes(data)
    report["result"], report["ns_per_unit"] = timings(data, version)
    build("ir", work/"core.aeth", ir, "--emit-llvm")
    run("verify", [prefix/"bin/opt", "-passes=verify", "-disable-output", ir])
    asm = run("asm", ["/usr/bin/otool", "-tvV", obj])
    (out/"core.s").write_bytes(asm)
    report["codegen"] = codegen(ir.read_text(), asm.decode())

    for name, (rel, expected) in CASES.items():
        source = ROOT/"tests/regressions"/rel
        dest = out/name
        if name == "async_generic":
            debug = out/"debug.o"
            build("debug", source, debug, "-g", "--emit-obj")
            verify = run("debug_verify", [prefix/"bin/llvm-dwarfdump", "--verify", debug])
            (out/"debug_verify.txt").write_bytes(verify)
            require(b"__debug_info" in debug.read_bytes() and b"__debug_line" in debug.read_bytes(),
                    "no DWARF for async")
            run("debug_link", [cc, "-g", debug, "-o", dest, "-lm"], product=dest)
        else:
            build(name, source, dest)
        got = run(name+"_run", [dest])
        require(got == expected, (source, got))
        report["programs"][name] = got.decode()

    for triple in ("x86_64-unknown-linux-gnu", "aarch64-pc-windows-gnu"):
        target = out/(triple+".o")
        build(triple, work/"cross.aeth", target, "--target", triple, "--emit-obj", cross=True)
        buf = target.read_bytes()
        if triple.startswith("x86"):
            require(buf[:6] == b"\x7fELF\x02\x01" and buf[16:20] == b"\x01\x00\x3e\x00", triple)
        else:
            require(buf[:2] == b"\x64\xaa", triple)
        require(b"weighted" in buf, triple)
        report["cross"][triple] = run(triple+"_file", ["/usr/bin/file", "-b", target]).decode().strip()

    project = out/"project"
    (project/"src").mkdir(parents=True)
    for name, content in PROJECT.items():
        (project/name).write_text(content)
    program = project/"target/matrix"
    for step in ("full", "cold", "hot", "edit"):
        if step == "edit":
            (project/"src/values.aeth").write_text(PROJECT["src/values.aeth"].replace("52", "51"))
        cmd = [args.jxz, "build", "--frozen"]
        if step != "full":
            cmd.extend(["--incremental", "--jobs=1", "--explain"])
        log = run("jxz_"+step, cmd, cwd=project, product=program)
        (out/("jxz_"+step+".log")).write_bytes(log)
        if step != "full":
            stats = cache_result(log)
            report["cache"][step] = stats
            require(stats["total"] > 1 and stats["jobs"] == 1 and
                    stats["compiled"] == {"cold": stats["total"], "hot": 0, "edit": 1}[step], stats)
        got = run("jxz_"+step+"_run", [program], cwd=project)
        require(got == (b"value=41\n" if step == "edit" else b"value=42\n"), (step, got))
        report["programs"]["jxz_"+step] = got.decode()
    (out/"report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False)+"\n")
    print(version, report["result"], {op: s["p50"] for op,s in report["ns_per_unit"].items()}, flush=True)
    return version, report


def recheck(work):
    """Rotate already linked binaries and revisit the small object in reverse order."""
    run = json.loads((work/"matrix.json").read_text())
    versions = list(run["versions"])
    result = {"script_sha256": checksum(__file__), "matrix_sha256": checksum(work/"matrix.json"),
              "orders": [], "versions": {}}
    for version in versions:
        require(re.fullmatch(r"(21|22|23)[.]\d+[.]\d+", version), version)
        expect = run["versions"][version]["commands"]["link_host"]["product"]
        require(artifact(work/version/"bench") == expect, "changed CPU executable")
        result["versions"][version] = {"bench": expect, "runs": []}
    for order in (versions, versions[::-1]):
        for offset in range(len(versions)):
            sequence = order[offset:]+order[:offset]
            result["orders"].append(sequence)
            for version in sequence:
                out = work/version
                data = subprocess.check_output([out/"bench", "run"], cwd=out, timeout=30)
                signature, samples = timings(data, version)
                require(signature == run["versions"][version]["result"], "different result on replay")
                result["versions"][version]["runs"].append(samples)
    for version in versions[::-1]:
        item = result["versions"][version]
        item["median_ns"] = {op: statistics.median(r[op]["p50"] for r in item["runs"]) for op in OPS}
        initial = run["versions"][version]
        build = initial["commands"]["core"]
        probe = work/version/"repeat.o"
        cmd = build["argv"][:-1]+[str(probe)]
        env = dict(os.environ)
        env.update({k:v for k,v in initial["env"].items() if v is not None})
        env["TMPDIR"] = str(work/"tmp")+"/"
        _, timing = sample(cmd, cwd=work/version, env=env, timeout=300)
        require(artifact(probe) == build["product"], "repeated -O2 object changed")
        item["repeat_core"] = dict(timing, argv=cmd, product=artifact(probe))
        print(version, "repeat object ms", timing["ms"], "median ns", item["median_ns"], flush=True)
    (work/"recheck.json").write_text(json.dumps(result, indent=2)+"\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--jxz", type=Path, required=True)
    parser.add_argument("--llvm", type=Path, action="append", required=True, help="LLVM prefix, repeat per version")
    parser.add_argument("--cpu", default="apple-m4")
    parser.add_argument("--work-dir", type=Path, required=True)
    args = parser.parse_args()
    require(platform.system() == "Darwin" and platform.machine()=="arm64", "requires native macOS arm64")
    args.compiler, args.jxz = args.compiler.resolve(), args.jxz.resolve()
    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    require(not any(work.iterdir()), "use an empty --work-dir")
    (work/"tmp").mkdir()
    os.environ["TMPDIR"] = str(work/"tmp")+"/"
    for name, content in {"core.aeth": CORE, "host.c": HOST, "cross.aeth": CROSS}.items():
        (work/name).write_text(content)
    inputs = [Path(__file__).resolve(), args.compiler, args.jxz, ROOT/"scripts/aether-cc",
              ROOT/"scripts/llvm-select.sh", ROOT/"stdlib/simd.aeth", work/"core.aeth",
              work/"host.c", work/"cross.aeth", *(ROOT/"tests/regressions"/p for p,_ in CASES.values())]
    output = {"command": [sys.executable, *sys.argv], "host": platform.platform(),
              "inputs": {str(p): checksum(p) for p in inputs}, "versions": {}}
    for prefix in args.llvm:
        version, item = compare(args, work, prefix.absolute())
        if output["versions"]:
            first = next(iter(output["versions"].values()))
            for key in ("programs", "result", "cache"):
                require(first[key] == item[key], ("toolchain disagreement", version, key))
        require(all(checksum(p) == h for p,h in output["inputs"].items()), "input changed during run")
        output["versions"][version] = item
        (work/"matrix.json").write_text(json.dumps(output, indent=2, ensure_ascii=False)+"\n")
    recheck(work)
    print(work/"matrix.json")


if __name__ == "__main__":
    main()
