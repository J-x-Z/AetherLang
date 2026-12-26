"""Run the isolated BB84 education module, statistical oracle and optional offline page."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import statistics
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
EX = Path("examples/education")
DEFAULT = (4096, 12, 400, 1200, 2500, 731)
REPLAY = {
    "default": DEFAULT,
    "ideal": (4096, 12, 0, 0, 2500, 731),
    "xOnly": (4096, 12, 1200, 0, 2500, 731),
    "zOnly": (512, 4, 0, 2000, 5000, 17),
    "inverted": (512, 2, 10000, 10000, 10000, 4294967295),
    "empty": (512, 1, 0, 0, 500, 601903),
    "emptyRound": (512, 4, 0, 0, 500, 601903),
    "tiny": (1024, 4, 1, 3, 9801, 0),
    "high": (512, 4, 9950, 10000, 10000, 731),
    "maximum": (32768, 32, 3000, 7000, 10000, 917),
}
SEEDS = [731, 9265, 14083, 43321]
NOISE = [(0, 0), (400, 1200), (0, 2700), (10000, 0), (5000, 5000), (10000, 10000)]
# Fixed before running the sweep. Use the same simultaneous acceptance
# tolerance for every tested rate, independently of the Wilson plots.
FAMILY_ALPHA = 1e-8
MAX_CHECKS = 1024


def require(condition, info):
    if not condition:
        raise AssertionError(info)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def draw(seed, i):
    """Match vq_random only to align replay inputs. No Aether code is called."""
    mask = (1 << 32) - 1
    u = (seed + (i + 1) * 0x9E3779B9) & mask
    u = (u ^ (u >> 16)) * 0x7FEB352D & mask
    u = (u ^ (u >> 15)) * 0x846CA68B & mask
    return u ^ (u >> 16)


def check_interval(row, expected):
    n, errors = sum(row[9:11]), sum(row[11:13])
    if n == 0:
        estimate, lo, hi, covers = -1, 0, 1, 0
    else:
        estimate = errors / n
        # Wilson score inversion, evaluated independently in proportion form.
        z = statistics.NormalDist().inv_cdf(0.975)
        c = z ** 2 / n
        distance = z * math.sqrt(estimate * (1-estimate) / n + c / (4*n))
        lo = (estimate + c/2 - distance) / (1+c) if errors else 0
        hi = (estimate + c/2 + distance) / (1+c) if errors < n else 1
        covers = int(lo <= expected <= hi)
    for got, want in zip(row[13:17], (estimate, lo, hi, expected)):
        require(abs(got - want) <= 3e-15, (row, got, want))
    return covers


def check_table(case, payload):
    pulses, rounds, x, z, sample, seed = case
    expected = (x + z) / 20000
    require(set(payload) == {"mode", "total", "rounds"} and payload["mode"] == "education.bb84.v1",
            "unexpected output fields")
    rows = payload["rounds"]
    require(len(rows) == rounds, case)
    total = payload["total"]
    for i, row in enumerate([total] + rows):
        require(len(row) == 18 and all(map(math.isfinite, row)), case)
        require(all(v == int(v) and v >= 0 for v in row[:13]), row)
        require(sum(row[:4]) == sum(row[4:8]) == (pulses if i else pulses*rounds), row)
        require(row[0]+row[1] == row[4]+row[5] and row[2]+row[3] == row[6]+row[7], row)
        require(row[8] <= row[5]+row[6] and row[11] <= row[9] <= row[4] and row[12] <= row[10] <= row[7], row)
        covers = check_interval(row, expected)
        if i:
            require(row[17] == covers, (row, covers))
    for col in (*range(13), 17):
        require(total[col] == sum(row[col] for row in rows), col)
    return total


def check_replay(case, payload):
    # An independent oracle uses the four-state probability law, not gate
    # matrices. Matched bases respond to one Pauli component each. Different
    # bases are unbiased regardless of the preparation and Pauli combination.
    pulses, rounds, x, z, sample, seed = case
    cut_x, cut_z, cut_sample = (round(p * 2**32 / 10000) for p in (x, z, sample))
    for r, row in enumerate(payload["rounds"]):
        counted = [0] * 13
        for shot in range(pulses):
            start = 6 * (r*pulses + shot)
            prep = draw(seed, start) // 2**30
            sender = prep // 2
            receiver = draw(seed, start+1) // 2**31
            counted[prep] += 1
            counted[4 + 2*sender + receiver] += 1
            if sender != receiver:
                counted[8] += (prep % 2) != (draw(seed, start+4) < 2**31)
            elif draw(seed, start+5) < cut_sample:
                counted[9+sender] += 1
                counted[11+sender] += draw(seed, start+2+sender) < (cut_z if sender else cut_x)
        require(counted == row[:13], (case, r, counted, row[:13]))


def check_rates(t, count, x, z, sample):
    checks = {}
    def rate(label, observed, n, target):
        require(n > 0, label)
        delta = abs(observed / n - target)
        eps = math.sqrt(math.log(2*MAX_CHECKS/FAMILY_ALPHA)/(2*n))
        if target in (0, 1):
            eps = 0
        require(delta <= eps, (label, observed, n, target, eps))
        checks[label] = dict(count=observed, n=n, expected=target, absolute_error=delta, bound=eps)
    for i, name in enumerate(("z0", "z1", "plus", "minus", "zz", "zx", "xz", "xx")):
        rate(name, t[i], count, .25)
    rate("sift", t[4]+t[7], count, .5)
    rate("mismatch", t[8], t[5]+t[6], .5)
    rate("sampling", t[9]+t[10], t[4]+t[7], sample/10000)
    rate("Z_qber", t[11], t[9], x/10000)
    rate("X_qber", t[12], t[10], z/10000)
    rate("sample_qber", t[11]+t[12], t[9]+t[10], (x+z)/20000)
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True, help="new or empty output directory")
    parser.add_argument("--backends", choices=("llvm","c"), nargs="+", default=["llvm"])
    parser.add_argument("--bench", type=int, default=0, help="extra timed repetitions of the maximum case")
    parser.add_argument("--web", action="store_true", help="also build a standalone HTML and run Node WASM")
    parser.add_argument("--browsers", nargs="+", choices=("chromium","firefox","webkit"),
                        help="also replay an offline file URL with already installed Playwright browsers")
    args = parser.parse_args()
    if not 0 <= args.bench <= 100:
        parser.error("--bench must be 0..100")
    out = args.work_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        parser.error("choose an empty --work-dir")
    compiler = args.compiler.resolve()
    env = dict(os.environ, TMPDIR=str(out), PYTHONDONTWRITEBYTECODE="1",
               OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", VECLIB_MAXIMUM_THREADS="1")
    git = shutil.which("git")
    head = subprocess.run([git, "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True) if git else None
    report = dict(status="running", commit=head.stdout.strip() if head and not head.returncode else None,
                  platform=platform.platform(), machine=platform.machine(), compiler=str(compiler),
                  compiler_sha256=sha(compiler), controls=REPLAY, samples={}, sweep=[], commands=[],
                  alpha=FAMILY_ALPHA, max_checks=MAX_CHECKS, source_sha256={})
    for pattern in ("stdlib/education_bb84.aeth","stdlib/quantum.aeth","stdlib/vqpu.aeth",
                    "examples/education/bb84*.aeth","examples/education/bb84/*","tests/bb84*.py"):
        for path in ROOT.glob(pattern):
            if path.is_file():
                report["source_sha256"][str(path.relative_to(ROOT))] = sha(path)

    def run(*cmd, expected=0, measure=False, text=None):
        command = list(map(str, cmd))
        prefix = []
        if measure and Path("/usr/bin/time").exists():
            if sys.platform == "darwin":
                prefix = ["/usr/bin/time", "-l"]
            elif sys.platform == "linux":
                prefix = ["/usr/bin/time", "-f", "rss_kib=%M"]
        start = time.perf_counter_ns()
        done = subprocess.run(prefix + command, cwd=ROOT, env=env, capture_output=True,
                              timeout=180, input=text, text=True)
        elapsed = time.perf_counter_ns() - start
        rss = re.search(r"(\d+)\s+maximum resident set size", done.stderr)
        kib = re.search(r"rss_kib=(\d+)", done.stderr)
        peak = int(rss[1]) if rss else int(kib[1])*1024 if kib else None
        report["commands"].append(dict(command=command, status=done.returncode, elapsed_ns=elapsed,
           peak_rss_bytes=peak, stdout_sha256=hashlib.sha256(done.stdout.encode()).hexdigest(),
           warnings=done.stderr.count("warning:"), errors=done.stderr[:900] if done.returncode else ""))
        require(done.returncode == expected, (command, done.returncode, done.stderr[-1500:]))
        if expected:
            require(done.stdout == "", "partial output")
        return done.stdout

    def cpu(backend, first):
        program = out / ("bb84-" + backend)
        run(compiler,"build",EX / "bb84.aeth","--sysroot",ROOT,"--backend",backend,"-O2","-o",program,
            measure=True)
        sample = report["samples"][backend] = dict(bytes=program.stat().st_size, sha256=sha(program),
                                                    repeated_ns=[])
        observed = {}
        for name, case in REPLAY.items():
            obj = json.loads(run(program,*case,measure=True))
            check_table(case,obj)
            if first and name != "maximum":
                check_replay(case,obj)
            observed[name] = obj
        require(json.loads(run(program)) == observed["default"], "default mismatch")
        require(observed["empty"]["total"][13] == -1, "zero sample not marked")
        require(observed["ideal"]["total"][:11] == observed["default"]["total"][:11],
                "noise changed basis or sample")
        for _ in range(args.bench):
            require(json.loads(run(program,*REPLAY["maximum"],measure=True)) == observed["maximum"],
                    "nonreproducible")
            sample["repeated_ns"].append(report["commands"][-1]["elapsed_ns"])
        bad = [(0,511),(0,65537),(1,0),(1,33),(2,10001),(3,10001),(4,499),(4,10001),
               (5,4294967296),(5,-1),(5,""),(5,"NaN"),(5,"1.2"),(5,"0x1")]
        for col, replacement in bad:
            case = list(DEFAULT)
            case[col] = replacement
            run(program,*case,expected=2 if col == 5 else 1)
        run(program,*DEFAULT[:-1],expected=2)
        run(program,*DEFAULT,0,expected=2)
        run(program,65536,17,*DEFAULT[2:],expected=1)
        sample["rejections"] = len(bad)+3
        return observed, program

    def sweep(program):
        n = 8192*32
        outcomes = []
        for x,z in NOISE:
            totals = []
            for seed in SEEDS:
                case = (8192,32,x,z,2500,seed)
                result = json.loads(run(program,*case))
                totals.append(check_table(case,result))
            sums = [sum(r[i] for r in totals) for i in range(13)]
            outcomes.append(dict(x_bp=x,z_bp=z,seeds=SEEDS,rounds_per_seed=32,pulses_per_round=8192,
                totals=totals,covered=sum(r[17] for r in totals),
                rates=check_rates(sums,n*len(SEEDS),x,z,2500)))
        require(sum(len(c["rates"]) for c in outcomes) <= MAX_CHECKS, "family budget")
        return outcomes

    try:
        report["compiler_version"] = run(compiler, "--version").strip()
        oracle = None
        for backend in args.backends:
            result, program = cpu(backend,oracle is None)
            stats = sweep(program)
            if oracle is None:
                oracle = result
                report["sweep"] = stats
            else:
                require(result == oracle and stats == report["sweep"], "CPU backend disagreement")
            report["samples"][backend]["sweep_cases"] = len(stats)
        (out/"aggregate.json").write_text(json.dumps(oracle,indent=2)+"\n")
        if args.web or args.browsers:
            from bb84_web import web
            report["web"] = web(run,compiler,out,REPLAY,args.browsers or [])
        report["status"] = "passed"
    except Exception as exc:
        report.update(status="failed", error=str(exc))
        raise
    finally:
        target = out / "bb84.json"
        target.write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n")
        print(report["status"],target,flush=True)


if __name__ == "__main__":
    main()
