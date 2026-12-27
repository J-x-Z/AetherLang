#!/usr/bin/env python3
"""Offline CPU checks for an unpacked Aether SDK. See docs/CONSUMERS041.md.

--kit DIR --work-dir DIR runs archived native and synthetic checks.
--baseline DIR compares two SDKs. --wasm needs Node.js and the Web toolchain.
--glass-field FILE accepts only the reviewed, standalone field module.
The application, its build scripts and other files are never loaded.
"""
import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
REPLAY = HERE / "replay.json"
FIX = json.loads(REPLAY.read_text(encoding="utf8"))
TOL = 1e-12


def digest(data):
    return sha256(data).hexdigest()


def call(cwd, env, *args):
    p = subprocess.run(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                       timeout=120)
    if p.returncode:
        raise RuntimeError((Path(args[0]).name, p.returncode, p.stderr[-1200:]))
    return p.stdout


def numeric(actual, expected, tol=TOL):
    assert len(actual) == len(expected) > 0
    errors = [abs(a-b) for a, b in zip(actual, expected)]
    assert all(math.isfinite(e) and e <= tol for e in errors), max(errors)
    return max(errors)


def pinned(path, expected):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
        raise ValueError("Expected a regular source file of at most 64 KiB")
    data = path.read_bytes()
    if digest(data) != expected:
        raise ValueError(f"{path.name} differs from the reviewed source")
    return data


def legacy(work, original, build, env, report):
    name = "examples/vqpu/grover.aeth"
    source = work / "grover.aeth"
    source.write_bytes(pinned(original/name, FIX["legacy"]["sha256"][name]))
    exe = build(source)
    image = work / "grover.aqi"
    output = call(work, env, exe, image)
    assert output == b"marked=5 probability=0.94531250 instructions=84\n"
    data = image.read_bytes()
    assert data[:8] == b"AQI1\x01\0\0\0"
    report["grover"] = dict(source_sha256=digest(source.read_bytes()), output=output.decode().strip(),
                             qisa_sha256=digest(data), bytes=len(data))


# The only external code is supplied by the operator. Its digest is checked
# before it enters the private build directory. Keep only a hash of its output.
GLASS = r"""
use field::{Field,field};
use result::Result;
extern "C" { fn printf(s:*u8,...)->i32; }
fn frame(n:u32,t:f64,x:f64,y:f64,d:f64)->i32 {
    let f:Field=match field(n,t,x,y,d) {
        Result::Ok(v)=>v,Result::Err(e)=>{printf("%d\n",e);return 0;},
    };
    printf("%u %.17g",f.count,f.norm);
    let mut q:u32=0;
    while q<f.count {
        printf(" %.17g %.17g %.17g",f.z[q],f.x[q],f.y[q]);
        q+=1;
    }
    q=0;
    while q<12 {printf(" %.17g",f.wave[q]);q+=1;}
    printf("\n");0
}
fn main()->i32 {
"""


def glass(work, data, build, env, reference, report):
    case = FIX["glass_field"]
    (work/"field.aeth").write_bytes(data)
    frames = case["frames"]
    lines = [GLASS]
    for n, t, x, y, d in [*frames, *([v, 0, 0, 0, 0] for v in case["invalid_wires"])]:
        lines.append(f"frame({int(n)},{float(t)},{float(x)},{float(y)},{float(d)});")
    src = work/"glass_call.aeth"
    src.write_text("\n".join([*lines, "0}\n"]))
    stdout = call(work, env, build(src))
    outputs = stdout.splitlines()
    assert len(outputs) == len(frames) + len(case["invalid_wires"])
    assert all(int(line) == case["error"] for line in outputs[len(frames):])
    values = []
    for line, (n, *_) in zip(outputs, frames):
        row = list(map(float, line.split()))
        assert len(row) == 2+3*n+12 and row[0] == n
        assert abs(row[1]-1) <= TOL
        for i in range(n):
            assert math.hypot(*row[2+i*3:5+i*3]) <= 1+TOL
        assert all(abs(x) <= 1.22+TOL for x in row[-12:])
        values.extend(row)
    assert frames[-1] == frames[-3] and outputs[len(frames)-1] == outputs[len(frames)-3]
    error = numeric(values, reference["glass"]) if "glass" in reference else None
    reference.setdefault("glass", values)
    report["glass"] = dict(source_sha256=digest(data), output_sha256=digest(stdout),
                           frames=len(frames), error_cases=len(outputs)-len(frames),
                           components=len(values), max_abs_vs_baseline=error)


# Use the SDK's actual scalar WASM and the pinned Mote call site. This adapter
# manages checkpoints in one Node process. It does not emulate a browser Worker.
MOTE = r"""
import assert from "node:assert/strict";
import fs from "node:fs";
import {createHash} from "node:crypto";
import {openModule,decode} from "./web/core.mjs";
import {decodeKernel} from "./web/aether.js";
import {createMotion} from "./motion.mjs";
const c=JSON.parse(process.argv[2]);
const core=await openModule(fs.readFileSync("web/scalar.wasm"),{budget:32<<20});
let previous, tick=0, bindings=0;
const app={
  call(input,opts) {
    if(opts.op===10) bindings++;
    return {...core.invoke(input,opts),metrics:{selected:"scalar"}};
  },
  step(task) {
    assert.equal(task.precision,c.precision);
    assert.equal(task.shots,c.shots);
    const r=core.invoke(task,{previous,tick});
    const view=new DataView(r.checkpoint.buffer,r.checkpoint.byteOffset);
    assert.equal(view.getUint32(24,true),++tick);
    previous=r.checkpoint;
    return {...decode(r.output),metrics:{selected:"scalar"}};
  }
};
const rows=[];
try {
  const m=createMotion(app,decodeKernel,{seed:c.seed,precision:c.precision,backend:"scalar"});
  for (const drive of c.drive) {
    const r=await m.advance(drive);
    assert.equal(r.step,rows.length+1);
    assert.equal(r.counts[0]+r.counts[1],c.shots);
    assert.ok(Math.abs(r.norm-1)<=1e-12 && Math.abs(r.z+2*r.p1-1)<=1e-12);
    assert.ok(Math.abs(r.theta-(0.044+0.300*drive))<=1e-12);
    assert.ok(Math.abs(r.width-(0.94+0.15*r.p1))<=1e-12);
    rows.push([r.z,r.p1,...r.counts,r.width,r.radius,r.tint,r.spread,r.lift,r.light]);
  }
  assert.equal(m.log().hz,c.hz);
  assert.equal(bindings,c.drive.filter((d,i)=>i===0||c.drive[i-1]!==d).length);
  assert.equal(core.memory().live,0);
  console.log(JSON.stringify({bindings,tick,rows,checkpoint:createHash("sha256").update(previous).digest("hex")}));
} finally {core.close();}
"""


def mote(work, kit, original, env, reference, report):
    for name in ("examples/web/mote.aeth", "examples/web/mote/motion.mjs"):
        (work/Path(name).name).write_bytes(pinned(original/name, FIX["legacy"]["sha256"][name]))
    call(work, env, kit/"aether-web", work/"mote.aeth", "--compiler", kit/"aethc-native",
         "--scalar-only", "--out-dir", work/"web")
    (work/"package.json").write_text('{"type":"module"}')
    (work/"motion-test.mjs").write_text(MOTE)
    run = call(work, env, "node", "motion-test.mjs", json.dumps(FIX["mote"]))
    result = json.loads(run)
    row = [v for tick in result.pop("rows") for v in tick]
    assert len(row) == 10*len(FIX["mote"]["drive"]) and all(map(math.isfinite, row))
    result["max_abs_vs_baseline"] = numeric(row, reference["mote"]) if "mote" in reference else None
    reference.setdefault("mote", row)
    assert result["checkpoint"] == reference.setdefault("checkpoint", result["checkpoint"])
    report["mote"] = dict(**result, wasm_sha256=digest((work/"web/scalar.wasm").read_bytes()),
                          host="Node scalar CPU", output_sha256=digest(run))


# Synthetic circuits use the public gate API and arbitrary angles, without
# copying a consumer's implementation. Every run is compared to external math.
CIRCUITS = r"""
use quantum::*;
use result::Result;
use json::{JsonInput,json_decode,json_free};
use compute::*;
use quantum_compute::*;
extern "C" {fn printf(fmt:*u8,...)->i32;fn exit(rc:i32);}
const PI:f64=3.141592653589793;

fn need(code:i32) {if code!=0 {exit(2);}}
fn op(s:*QuantumState,k:i32,q:u32,c:u32,a:f64) {
    need(quantum_apply(s,QuantumGate{kind:k,target:q,control:c,angle:a}));
}
fn pair(s:*QuantumState,c:u32,q:u32,a:f64) {
    let mask:u64=(1 as u64)<<(c as u64);
    op(s,Q_RZ,c,0,a*0.5);
    need(quantum_apply_if(s,QuantumGate{kind:Q_RZ,target:q,control:0,angle:a},mask,mask));
}
fn field_case(n:u32)->Result<i32,i32> {
    let t:[f64;8]=@THETA@;
    let p:[f64;8]=@PHI@;
    let edge:[f64;8]=@RING@;
    let final_angles:[f64;4]=@FINAL@;
    let s:*QuantumState=quantum_state_new(n,8)?;
    let mut q:u32=0;
    while q<n {
        op(s,Q_RY,q,0,t[q]);op(s,Q_RZ,q,0,p[q]);q+=1;
    }
    q=0;
    if n==4 {
        while q+1<n {op(s,Q_CZ,q+1,q,0.0);q+=1;}
        q=0;
        while q<n {op(s,if q%2==0{Q_RX}else{Q_RY},q,0,final_angles[q]);q+=1;}
        q=0;
        while q<n {printf("%.17g ",quantum_expect(s,q,0)?);q+=1;}
        let mut zz:f64=0.0;
        let mut i:u64=0;
        while i<s.length {
            let v:f64=q_abs2(s.amplitudes[i]);
            if ((i>>1)&1)==((i>>2)&1) {zz+=v;}else{zz-=v;}
            i+=1;
        }
        let a:f64=quantum_expect(s,1,0)?;
        let b:f64=quantum_expect(s,2,0)?;
        printf("%.17g\n",zz-a*b);
    }else{
        while q<n {pair(s,q,(q+1)%n,edge[q]);q+=1;}
        q=0;
        while q<n {
            let x:f64=quantum_expect(s,q,1)?;
            let y:f64=quantum_expect(s,q,2)?;
            let z:f64=quantum_expect(s,q,0)?;
            printf("%.17g %.17g %.17g ",x,y,z);q+=1;
        }
        while q>0 {
            q-=1;
            op(s,Q_H,q,0,0.0);
            let mut c:u32=q;
            let mut angle:f64=PI;
            while c>0 {c-=1;angle*=0.5;pair(s,c,q,angle);}
        }
        while q<n/2 {op(s,Q_SWAP,q,n-1-q,0.0);q+=1;}
        let mut i:u64=0;
        while i<s.length {
            let mut total:f64=0.0;
            let end:u64=i+8;
            while i<end {total+=q_abs2(s.amplitudes[i]);i+=1;}
            printf("%.17g ",total);
        }
        printf("\n");
    }
    quantum_state_free(s);
    Result::Ok(0)
}

fn sweep()->Result<i32,i32> {
    let c:*Circuit=quantum_new(2)?;
    let mut q:u32=0;
    while q<2 {
        need(quantum_gate(c,Q_H,q,0,0.0));
        need(quantum_gate(c,Q_RZ,q,0,0.0));
        need(quantum_gate(c,Q_H,q,0,0.0));
        q+=1;
    }
    let mut k:u32=0;
    while k<18 {
        let a:f64=2.0*PI*(k as f64)/18.0;
        need(quantum_set_angle(c,1,a));need(quantum_set_angle(c,4,a));
        let s:*QuantumState=quantum_simulate(c,2)?;
        printf("%.17g ",quantum_probability(s,3)?);
        quantum_state_free(s);k+=1;
    }
    printf("\n");
    quantum_free(c);Result::Ok(0)
}

fn queued(c:*Circuit)->Result<i32,ComputeError> {
    let mut q:*ComputeQueue=compute_queue_new(COMPUTE_CPU,33554432)?;
    let mut s:*ComputeQuantumState=quantum_compute(q,c)?;
    let mut i:u64=0;
    while i<4 {
        let v:Complex64=quantum_compute_amplitude(s,i)?;
        printf("%.17g %.17g ",v.re,v.im);i+=1;
    }
    quantum_compute_free(&mut s as **ComputeQuantumState);
    let status:ComputeQueueStats=compute_queue_stats(q);
    printf("\n%llu %llu %llu %llu\n",status.submitted,status.observed_completed,status.used_bytes,status.failed);
    compute_queue_close(&mut q as **ComputeQueue);
    Result::Ok(0)
}

fn bell(id:u32,axes:u32)->Result<i32,i32> {
    let c:*Circuit=quantum_new(2)?;
    need(quantum_gate(c,Q_H,0,0,0.0));
    need(quantum_gate(c,Q_CX,1,0,0.0));
    if (id&1)!=0 {need(quantum_gate(c,Q_X,1,0,0.0));}
    if (id&2)!=0 {need(quantum_gate(c,Q_Z,0,0,0.0));}
    let mut q:u32=0;
    while q<2 {
        let basis:u32=if q==0{axes/3}else{axes%3};
        if basis==0 {need(quantum_gate(c,Q_H,q,0,0.0));}
        if basis==1 {need(quantum_gate(c,Q_RX,q,0,PI/2.0));}
        q+=1;
    }
    let s:*QuantumState=quantum_simulate(c,2)?;
    let mut i:u64=0;
    while i<4 {
        printf("%.17g ",quantum_probability(s,(i%2)*2+i/2)?);i+=1;
    }
    printf("\n");
    if id==0 && axes==8 {
        i=0;
        while i<4 {printf("%.17g %.17g ",s.amplitudes[i].re,s.amplitudes[i].im);i+=1;}
        printf("\n");
        match queued(c){Result::Ok(_)=>{},Result::Err(_)=>{exit(5);},};
    }
    quantum_state_free(s);quantum_free(c);
    Result::Ok(0)
}
fn run()->Result<i32,i32>{
    field_case(4)?;field_case(8)?;sweep()?;
    let mut k:u32=0;
    while k<36 {bell(k/9,k%9)?;k+=1;}
    Result::Ok(0)
}
fn main(argc:i32,argv:**u8)->i32 {
    let mut i:i32=1;
    while i<argc {
        let input:JsonInput=json_decode(argv[i]);
        printf("%d ",input.code);
        json_free(input.doc);i+=1;
    }
    printf("\n");
    match run(){Result::Ok(x)=>x,Result::Err(e)=>e,}
}
"""


def synthetic(work, build, env, kit):
    ring, local = FIX["controlled_phase_8"], FIX["local_path_4"]
    src = CIRCUITS
    for name, angles in (("THETA", ring["theta"]), ("PHI", ring["phi"]),
                          ("RING", ring["ring_angles"]), ("FINAL", local["final_angles"])):
        src = src.replace("@"+name+"@", json.dumps([float(x) for x in angles], allow_nan=False))
    program = work/"circuits.aeth"
    program.write_text(src)
    loader = work/"loader.o"
    call(work, env, env["CC"], "-O2", "-c", kit/"runtime/compute/loader.c", "-o", loader)
    flags = ["--link-object", loader]
    if sys.platform.startswith("linux"):
        flags.extend(["-l", "dl"])
    raw = call(work, env, build(program, *flags), *(row[0] for row in FIX["json_controls"]))
    rows = iter([list(map(float, line.split())) for line in raw.splitlines()])
    assert next(rows) == [row[1] for row in FIX["json_controls"]]
    errors = {"local_path_4": numeric(next(rows), [*local["z"], local["connected_1_2"]])}
    expected = [v for triple in ring["pauli_xyz_before_qft"] for v in triple]
    errors["controlled_phase_8"] = numeric(next(rows), expected+ring["probability_bins_after_qft"])
    sweep = next(rows)
    errors["dual_rotation_2"] = numeric(sweep, FIX["dual_rotation_2"]["p11"])
    assert [math.floor(15*p+0.5) for p in sweep] == FIX["dual_rotation_2"]["level"]
    bell = FIX["bell_axes_2"]
    max_error = 0.0
    for state in range(bell["states"]):
        x = -1 if state & 2 else 1
        z = -1 if state & 1 else 1
        for k in range(9):
            a, b = divmod(k, 3)
            correlation = (x, -x*z, z)[a] if a == b else 0
            weights = [1+correlation*(1 if i in (0,3) else -1) for i in bell["probability_order"]]
            actual = next(rows)
            max_error = max(max_error, numeric(actual, [w/4 for w in weights]))
            assert sum(round(p*4) for p in actual) == bell["weight_sum"]
            if state == 0 and k == 8:
                target = FIX["bell_queue_2"]
                interleaved = zip(target["state_real"], target["state_imag"])
                vector = [v for pair in interleaved for v in pair]
                errors["bell_fp64_cpu"] = numeric(next(rows), vector)
                errors["bell_fp32_queue"] = numeric(next(rows), vector, target["abs_error_bound_fp32"])
                assert next(rows) == [2, 2, 0, 0]
    assert next(rows, None) is None
    errors["bell_axes_2"] = max_error
    tables = FIX["signed_amplitude_4"]["hex_word_to_expected_real"]
    file = work/"words"
    file.write_bytes(b"".join(int(word, 16).to_bytes(2, "little") for word in tables))
    lines = call(work, env, build(HERE/"mark.aeth"), file).splitlines()
    assert len(lines) == len(tables)
    errors["signed_amplitude_4"] = max(numeric(list(map(float, line.split()[:-1])), target)
                                       for line, target in zip(lines, tables.values()))
    return dict(max_abs=errors, json_cases=len(FIX["json_controls"]), bell_rows=36,
                scalar_sha256=digest(raw), signed_words=len(lines), cpu_queue_submissions=2,
                device_provider_tested=False)


def cache_model():
    # Scheduling model only. A consumer may have an additional outer cache.
    case = FIX["local_cache"]
    intervals = [int(t*8) for t in case["time_s"]]
    previous = None
    endpoints = []
    for k in intervals:
        endpoints.append(0 if k == previous else 1 if previous is not None and k == previous+1 else 2)
        previous = k
    assert endpoints == case["fresh_endpoints_per_active_band"]
    return {str(n): [v*((n+3)//4) for v in endpoints] for n in case["logical_wires"]}


def run(args, kit, work, reference, data, report):
    kit = kit.resolve(strict=True)
    compiler = kit/"aethc-native"
    cc = kit/"aether-cc"
    env = {k:v for k,v in os.environ.items()
           if k not in ("AETHER_PATH", "AETHER_SYSROOT", "AETHER_BACKEND", "AETHC", "WEB_COMPILER")}
    env.update(HOME=str(work), TMPDIR=str(work), AETHER_PATH=str(kit/"stdlib"),
               CC=str(cc) if cc.exists() else env.get("CC", "clang"))
    manifest = (kit/"manifest.json").read_bytes()
    meta = json.loads(manifest)
    version = call(work, env, compiler, "--version").decode().strip()
    assert version.split()[1] == meta["version"]
    report.update(version=version, source_commit=meta["source_commit"], manifest_sha256=digest(manifest),
                  compiler_sha256=digest(compiler.read_bytes()), backend=args.backend,
                  quantum_sha256=digest((kit/"stdlib/quantum.aeth").read_bytes()), programs={})

    def build(src, *flags):
        exe = work/src.stem
        call(work, env, compiler, "build", src, "--sysroot", kit, "--backend", args.backend,
             "-O2", *flags, "-o", exe)
        report["programs"][src.stem] = dict(sha256=digest(exe.read_bytes()), source=digest(src.read_bytes()))
        return exe

    original = args.baseline.resolve() if args.baseline else ROOT
    legacy(work, original, build, env, report)
    assert report["grover"] == reference.setdefault("grover", report["grover"])
    if data is not None:
        glass(work, data, build, env, reference, report)
    report["synthetic"] = synthetic(work, build, env, kit)
    if args.wasm:
        mote(work, kit, original, env, reference, report)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kit", type=Path, required=True)
    p.add_argument("--baseline", type=Path)
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--glass-field", type=Path)
    p.add_argument("--backend", choices=("llvm", "c"), default="llvm")
    p.add_argument("--wasm", action="store_true")
    args = p.parse_args()
    if not __debug__:
        p.error("assertions required")
    if args.wasm and not shutil.which("node"):
        p.error("--wasm requires Node.js")
    data = pinned(args.glass_field, FIX["glass_field"]["sha256"]) if args.glass_field else None
    args.work_dir.mkdir(exist_ok=True, parents=True)
    out = Path(tempfile.mkdtemp(prefix="consumers-", dir=args.work_dir.resolve()))
    print(out, flush=True)
    result = dict(status="running", fixtures_sha256=digest(REPLAY.read_bytes()),
                  script_sha256=digest(Path(__file__).read_bytes()), legacy_sources=FIX["legacy"],
                  cache_model_only=cache_model(), glass_requested=bool(data), wasm_requested=args.wasm,
                  browser_tested=False, external_application_tested=False, runs={})
    if args.wasm:
        result["node"] = subprocess.check_output(["node", "--version"], text=True).strip()

    def save():
        (out/"results.json").write_text(json.dumps(result, indent=2, allow_nan=False)+"\n")

    refs = {}
    for role, kit in (("baseline", args.baseline), ("candidate", args.kit)):
        if kit is None:
            continue
        entry = result["runs"][role] = {}
        with tempfile.TemporaryDirectory(dir=out) as tmp:
            try:
                run(args, kit, Path(tmp), refs, data, entry)
            finally:
                save()
        print(role, entry["version"], "passed", flush=True)
    result["status"] = "passed"
    save()


if __name__ == "__main__":
    main()
