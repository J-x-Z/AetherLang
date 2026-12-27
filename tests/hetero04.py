"""Bounded local FP32/FP64, Metal and single-Worker Web simulation comparison."""
import argparse
import cmath
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import statistics
import subprocess
import sys
import time

from device_support import ROOT, Runner, Tools
from quantum_scale import headroom

MIB = 1 << 20
WIDTHS = (6, 12, 16, 20, 22)
SHOTS, SEED = 16384, 5131
TOL = dict(probability=5e-6, gradient=8e-6, norm=1e-5, l2=5e-6, fidelity=1e-8, counts=2)
FIX = Path("tests/hetero04")


def check(ok, context):
    if not ok:
        raise AssertionError(context)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False)+"\n")


def task(n, batch):
    # Match tests/web/workloads.cjs without requiring Node on CPU-only hosts.
    gates = [dict(op="rx" if i % 2 else "ry", q=[i], angle=1.18+(i*13 % 17)*.038)
             for i in range(n)]
    gates += [dict(op="rz", q=[n-1], angle=.412), dict(op="cx", q=[n-1, 0]),
              dict(op="cz", q=[1, n-2]), dict(op="swap", q=[n-1, 2]),
              dict(op="cx", q=[0, n-1]), dict(op="h", q=[n-1]),
              dict(op="ry", q=[n-1], angle=-.219)]
    return dict(version=1, requires="state", precision=32, axis=n-1, batch=batch, shots=SHOTS,
                seed=SEED, output="summary", budget=256*MIB, work=536870912, program=dict(qubits=n,gates=gates))


def apply(vector, op, target, angle, control=None):
    # Independent output-column action, without the native insertion masks.
    out = [0j]*len(vector)
    for i, v in enumerate(vector):
        a = 1 << target
        b = 1 << control if control is not None else 0
        sign = -1 if i & a else 1
        if op == "cx":
            out[i ^ a if i & b else i] += v
        elif op == "cz":
            out[i] += -v if i & a and i & b else v
        elif op == "swap":
            out[i ^ a ^ b if bool(i & a) != bool(i & b) else i] += v
        elif op == "rz":
            out[i] += v*cmath.exp(-.5j*angle*sign)
        elif op in ("rx", "ry"):
            out[i] += math.cos(.5*angle)*v
            out[i ^ a] += (-1j if op == "rx" else sign)*math.sin(.5*angle)*v
        elif op == "h":
            out[i & ~a] += v/math.sqrt(2)
            out[i | a] += sign*v/math.sqrt(2)
        else:
            raise ValueError(op)
    return out


def random_draw(i):
    mask = (1 << 32)-1
    x = (SEED + (i+1)*0x9E3779B9) & mask
    x = (x ^ (x >> 16))*0x7FEB352D & mask
    x = (x ^ (x >> 15))*0x846CA68B & mask
    return x ^ (x >> 16)


def oracle(job, item, shift=0):
    # Only five wires participate in two-qubit gates. Keep spectator factors
    # separate, even at 22q. Their amplitudes still enter every spot check.
    n = job["program"]["qubits"]
    active = [0, 1, 2, n-2, n-1]
    state = [0j]*32
    state[item] = 1
    factors = {}
    gates = job["program"]["gates"]
    for i, gate in enumerate(gates):
        op, q = gate["op"], gate["q"]
        angle = gate.get("angle", 0) + (shift if i == len(gates)-1 else 0)
        if q[-1] in active:
            state = apply(state,op,active.index(q[-1]),angle,active.index(q[0]) if len(q)==2 else None)
        else:
            check(len(q) == 1 and q[0] not in factors, gate)
            factors[q[0]] = apply([1, 0],op,0,angle)
    p0 = math.fsum(abs(v)**2 for v in state[:16])
    if shift:
        return 2*p0-1
    spots = []
    for index in (0,1,3,2**(n-1)+1,2**n-1,2**n//3):
        reduced = sum(((index >> q)&1) << j for j,q in enumerate(active))
        value = state[reduced]
        for q, pair in factors.items():
            value *= pair[(index >> q)&1]
        spots.append([index,value.real,value.imag])
    ones = sum(random_draw(i)+.5 >= p0*2**32 for i in range(item*SHOTS,(item+1)*SHOTS))
    return dict(p0=p0,p1=1-p0,z=2*p0-1,ones=ones,spots=spots)


def case(n,batch):
    job = task(n,batch)
    gradient = (oracle(job,0,math.pi/2)-oracle(job,0,-math.pi/2))/2
    return dict(id=f"q{n}-b{batch}", n=n, batch=batch, task=job,
                expected=[oracle(job,i) for i in range(batch)],gradient=gradient)


def parse(line):
    tag, fields = line.split(" ", 1)
    rest, _, name = fields.partition(" device=")
    data = {}
    for token in rest.split():
        key, value = token.split("=")
        data[key] = int(value) if value.isdecimal() else float(value)
    if name:
        data["device"] = name
    return tag,data


def evaluate(log, job, backend, repeats):
    gpu = backend == "metal"
    info = {}
    for line in log.splitlines():
        tag, fields = parse(line)
        info.setdefault(tag,[]).append(fields)
    p = info["plan"][0]
    check(info["end"][0]["peak_rss"] < 1536*MIB, info["end"])
    check(len(info["trial"]) == 2*(repeats+1) and len(info["row"]) == job["batch"], p)
    check(p["raw"] == 8*job["batch"]*2**job["n"], p)
    check(p["up"] == ((4+11*p["gates"]+p["groups"])*4 if gpu else 0), p)
    for j,row in enumerate(info["row"]):
        want = job["expected"][j]
        check(j == row["item"] and abs(row["z64"]-want["z"]) < 1e-10, (row,want))
        check(abs(row["p0"]-want["p0"]) < TOL["probability"] and
              abs(row["p1"]-want["p1"]) < TOL["probability"] and
              abs(row["ones"]-want["ones"]) <= TOL["counts"], row)
        check(row["l2"]<TOL["l2"] and abs(row["fidelity"]-1)<TOL["fidelity"], row)
    for row in info["trial"]:
        check(row["up"] == 0, row)
        if gpu:
            check(row["down"]==8*p["groups"]+row["full"]*p["raw"] and
                  row["submits"]-row["transfers"] == 1 and row["passes"] == p["gates"]+2, row)
        else:
            check(row["down"] == row["submits"] == 0, row)
    groups = {"summary":[r for r in info["trial"] if not r["full"]],
              "amplitudes":[r for r in info["trial"] if r["full"]]}
    if job["batch"] == 1:
        for tag in ("evolve","observe","derivative"):
            groups[tag] = info[tag]
            expected = job["gradient"] if tag == "derivative" else job["expected"][0]["z"]
            for row in info[tag]:
                check(abs(row["value"]-expected) < (TOL["gradient"] if gpu else 1e-10), (tag,row,expected))
                if gpu:
                    check(row["down"] == (16 if tag == "derivative" else 8), row)
                    if tag == "observe":
                        check(row["up"] == 0 and row["submits"] == 1, row)
    medians = {}
    for key,rows in groups.items():
        check([r["iteration"] for r in rows] == list(range(repeats+1)), key)
        warm = rows[1:]
        medians[key] = {k:statistics.median(r[k] for r in warm)
                        for k in warm[0] if k not in ("iteration","full","value")}
    return dict(id=job["id"],backend=backend,raw=info,warm_medians=medians)


class LocalTools(Tools):
    def __init__(self,args):
        if args.device:
            super().__init__(args)
        else:
            Runner.__init__(self,args)
            self.cc = self.env.get("CC","clang")
            self.compiler = args.compiler.resolve()
            self.sysroot = args.bin_dir.resolve(strict=True) if args.bin_dir else ROOT
        obj = self.out/"timing.o"
        self.run([self.cc,"-std=c11","-O2","-c",FIX/"timing.c","-o",obj])
        self.link = ["--link-object",obj]
        if sys.platform.startswith("linux"):
            self.link.extend(["-l","dl"])
        elif os.name == "nt":
            self.link.extend(["-l","psapi"])
        self.binary = self.out/"native"
        self.build(FIX/"native.aeth",self.binary,args.backend)
        self.kernels = [self.quantum_kernel(name) for name in ("statevector","vqpu","pauli")] if self.device else []


def browser(t, args):
    # Limit only this invocation's browser tree. A renderer can hold host
    # state, checkpoint copies, compiled modules and readback at once.
    out = t.out
    command = ["node",str(FIX/"web.cjs"),str(out),str(args.samples)]
    log = out/"browser.log"
    env = {**t.env, "HOME":str(out/"profile"), "CFFIXED_USER_HOME":str(out/"profile")}
    Path(env["HOME"]).mkdir()
    maximum = 0
    start = time.monotonic()
    with log.open("w") as capture:
        p = subprocess.Popen(command, cwd=ROOT, env=env, stdout=capture, stderr=subprocess.STDOUT,
                             start_new_session=True)
        try:
            while p.poll() is None:
                if sys.platform in ("darwin","linux"):
                    snapshot = subprocess.check_output(["ps","-axo","pid=,ppid=,rss="], text=True)
                    table = [tuple(map(int,line.split())) for line in snapshot.splitlines() if line.strip()]
                    tree = {p.pid}
                    while True:
                        more = {pid for pid,parent,_ in table if parent in tree} - tree
                        if not more:
                            break
                        tree.update(more)
                    maximum = max(maximum,max((kb*1024 for pid,_,kb in table if pid in tree),default=0))
                    check(maximum < 1280*MIB,"browser process exceeded local RSS guard")
                check(time.monotonic()-start < 1200,"browser deadline")
                time.sleep(.3)
        finally:
            if p.poll() is None:
                if os.name == "nt":
                    p.kill()
                else:
                    os.killpg(p.pid,signal.SIGTERM)
                p.wait(timeout=15)
    check(p.returncode == 0,log.read_text()[-1800:])
    return dict(command=command,seconds=time.monotonic()-start,largest_sampled_process_rss=maximum or None,
                report=json.loads((out/"web.json").read_text()))


def build_web(t,args):
    folder = t.out/"lab"
    metadata = json.loads(t.run([sys.executable,"-B","scripts/aether-web.py","examples/web/lab.aeth",
                                 "--profile","quantum","--compiler",t.compiler,"--out-dir",folder]))
    probe = shutil.which("llvm-objdump")
    llvm = Path(os.environ.get("LLVM_SYS_211_PREFIX","/nonexistent"))/"bin/llvm-objdump"
    if llvm.is_file():
        probe = llvm
    counts = {}
    if probe:
        for variant in ("scalar","simd"):
            r = subprocess.run([probe,"-d","--no-show-raw-insn",folder/(variant+".wasm")],
                               capture_output=True,text=True,timeout=60)
            if not r.returncode:
                counts[variant] = {name:len(re.findall(pattern,r.stdout)) for name,pattern in
                    (("vector",r"\b(?:v128|[fi]\d+x\d+)\."),("f32x4_math",r"f32x4\.(?:add|sub|mul|div)"))}
    return dict(build=metadata,manifest=json.loads((folder/"manifest.json").read_text()),simd_opcodes=counts,
                **browser(t,args))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--compiler",type=Path,required=True)
    p.add_argument("--bin-dir",type=Path,help="native SDK sysroot, providers and prebuilt kernels")
    p.add_argument("--work-dir",type=Path,required=True,help="new or empty directory")
    p.add_argument("--backend",choices=["llvm","c"],default="llvm")
    p.add_argument("--widths",type=int,nargs="+",choices=WIDTHS,default=[6,12])
    p.add_argument("--samples",type=int,default=3)
    p.add_argument("--metal",action="store_true",help="require the actual native Metal provider")
    p.add_argument("--web",action="store_true",help="also run Chromium WASM and probe WebGPU")
    p.add_argument("--provider",type=Path)
    args = p.parse_args()
    if args.bin_dir and (args.bin_dir/"aethc-native").resolve(strict=True) != args.compiler.resolve(strict=True):
        p.error("--bin-dir requires its own aethc-native")
    if not 1 <= args.samples <= 31 or len(set(args.widths)) != len(args.widths):
        p.error("samples must be 1..31, widths distinct")
    if args.metal and sys.platform != "darwin":
        p.error("--metal needs macOS")
    args.device = "metal" if args.metal else None
    args.backends, args.devicec = [args.backend], None
    out = args.work_dir.resolve()
    out.mkdir(parents=True,exist_ok=True)
    if any(out.iterdir()):
        p.error("choose an empty --work-dir")
    hardware = {}
    if sys.platform in ("darwin","linux"):
        physical,available = headroom()
        hardware.update(physical=physical,available_at_start=available)
        if max(args.widths) >= 20:
            check(available >= 1024*MIB,"insufficient physical headroom for selected grid")
    if sys.platform == "darwin":
        hardware["cpu"] = subprocess.check_output(["sysctl","-n","machdep.cpu.brand_string"],text=True).strip()
    gid = subprocess.run(["git","rev-parse","HEAD"],cwd=ROOT,capture_output=True,text=True) if shutil.which("git") else None
    report = dict(status="running",commit=gid.stdout.strip() if gid and not gid.returncode else None,
                  machine=platform.machine(),platform=platform.platform(),hardware=hardware,
                  compiler=str(args.compiler.resolve()),compiler_sha256=digest(args.compiler),
                  flags=[args.backend,"-O2"],threads=1,warmup=1,samples=args.samples,
                  tolerance=TOL,source_sha256={},native=[],build={})
    for pattern in ("stdlib/statevector*.aeth","stdlib/device.aeth","stdlib/vq*.aeth",
                    "stdlib/quantum*.aeth","stdlib/qisa*.aeth","runtime/compute/loader.c",
                    "stdlib/web_*.aeth","runtime/device/statevector.aeth","runtime/device/vqpu.aeth",
                    "runtime/device/pauli.aeth","runtime/web/*.mjs","runtime/web/aether.js","runtime/web/*.wgsl",
                    "runtime/metal/*.m","tests/hetero04.py","tests/hetero04/*","tests/web/workloads.cjs",
                    "scripts/aether-web.py","tests/device_support.py","tests/web/harness.cjs",
                    "tests/regressions/compute/device_timing.c"):
        for path in ROOT.glob(pattern):
            if path.is_file():
                report["source_sha256"][str(path.relative_to(ROOT))] = digest(path)
    target = out/"hetero04.json"
    try:
        jobs = [case(n,batch) for n in args.widths for batch in (1,8 if n<=16 else 4 if n==20 else 2)]
        save(out/"cases.json",jobs)
        t = LocalTools(args)
        if args.bin_dir:
            report["native_manifest_sha256"] = digest(t.sysroot/"manifest.json")
            for name in tuple(report["source_sha256"]):
                if name.startswith(("stdlib/", "runtime/compute/")):
                    report["source_sha256"][name] = digest(t.sysroot/name)
        report["compiler_version"] = t.run([t.compiler,"--version"]).strip()
        t.build(FIX/"fresh.aeth",t.out/"fresh",args.backend,link=False)
        report["fresh"] = parse(t.run([t.out/"fresh"]).strip())[1]
        check(report["fresh"]["rows"] == 600 and report["fresh"]["reduction_masses"] == 6144,
              report["fresh"])
        for path in [t.binary,*t.kernels,*([t.provider] if args.metal else [])]:
            report["build"][path.name] = dict(bytes=path.stat().st_size,sha256=digest(path))
        for i,job in enumerate(jobs):
            source = out/(job["id"]+".json")
            source.write_text(json.dumps(job["task"],separators=(",",":")))
            modes = ["cpu","metal"] if args.metal else ["cpu"]
            if i%2:
                modes.reverse()
            for backend in modes:
                extra = [t.provider,*t.kernels] if backend=="metal" else []
                data = t.run([t.binary,source,args.samples,*extra],timeout=300)
                record = evaluate(data,job,backend,args.samples)
                report["native"].append(record)
                print(backend,job["id"],"summary_ns",record["warm_medians"]["summary"]["ns"],flush=True)
                save(target,report)
        if args.web:
            report["web"] = build_web(t,args)
        report["status"] = "passed"
    except Exception as exc:
        report.update(status="failed",error=str(exc))
        raise
    finally:
        save(target,report)
        print(report["status"],target,flush=True)


if __name__ == "__main__":
    main()
