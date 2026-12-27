"""Check and optionally time the public, opt-in QISA bound-rotation transform.

The program, transform, scheduler, and device executions are from the kit.
The scalar reference below uses the separable input and the exact basis
permutation instead of the runtime pair walker. No timed reference code.
"""
import argparse
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import tempfile

from cpu import PROTOCOL, analyze, checksum, compare, stats
from evidence import review
from measure import sample

ANGLES = (0.3125, -0.1875)
ARMS = ("original", "folded")


def kernel(n, interleaved=False):
    def rotation(i, x):
        return f"{('ry', 'rx', 'rz')[i % 3]}(q[{i}],{x});"
    pairs = [(rotation(i, "left"), rotation(i, "right")) for i in range(n)]
    # Independent wires can be interleaved without changing the logical result.
    # Leave a second eligible pair in the continuation after suspension.
    return "\n".join([
        "fn kernel(left:f64,right:f64) {", f"let q:QReg=qreg({n});", "init(q);",
        *(f"h(q[{i}]);" for i in range(n)),
        *(op for row in (zip(*pairs) if interleaved else pairs) for op in row),
        f"cx(q[0],q[{n-1}]);", f"cz(q[1],q[{n-1}]);", f"swap(q[1],q[{n-2}]);",
        "suspend();", *pairs[0], "let observed:Bit=mz(q[0]);", "reset(q);", "qfree(q);", "}", ""
    ])


def reference(n):
    """Full FP64 state at the first suspension, including absolute phase."""
    factors = [1.0]
    for i in range(n):
        a = b = math.sqrt(0.5)
        for theta in ANGLES:
            c, s = math.cos(theta / 2), math.sin(theta / 2)
            if i % 3 == 0:
                a, b = a*c - b*s, b*c + a*s
            elif i % 3 == 1:
                a, b = a*c - 1j*b*s, b*c - 1j*a*s
            else:
                a, b = a*(c-1j*s), b*(c+1j*s)
        factors = [x*y for y in (a, b) for x in factors]
    high, other = 1 << (n - 1), 1 << (n - 2)
    result = [None] * len(factors)
    for j, value in enumerate(factors):
        dst = j ^ (high if j & 1 else 0)
        if dst & high and dst & 2:
            value = -value
        if bool(dst & 2) != bool(dst & other):
            dst ^= 2 | other
        assert result[dst] is None
        result[dst] = value
    assert abs(math.fsum(abs(x)**2 for x in result) - 1) < 1e-12
    return result


def check_state(actual, expected):
    assert len(actual) == len(expected)
    assert all(math.isfinite(abs(v)) for v in actual)
    error = max(max(abs(v.real), abs(v.imag)) for v in
                (a - b for a, b in zip(actual, expected)))
    norm = abs(math.fsum(abs(x)**2 for x in actual) - 1)
    l1 = math.fsum(abs(abs(x)**2 - abs(y)**2) for x, y in zip(actual, expected))
    assert error < 2e-6 and norm < 1e-5 and l1 < 5e-6, (error, norm, l1)
    return dict(amplitudes=len(actual), max_component=error, norm=norm, probability_l1=l1)


def image(path, n):
    data = path.read_bytes()
    magic, version, size, qubits, bits, count, slots, flags = struct.unpack_from("<8I", data)
    assert (magic, version, qubits, bits, flags) == (0x31495141, 1, n, 1, 0)
    assert len(data) == size == 32 + 24*count + 8*slots
    pc = 32 + count*16
    words = list(struct.iter_unpack("<4I", data[32:pc]))
    end = words.index((18, 0, 0, 0))
    gates = [w for w in words[:end] if 1 <= w[0] <= 10]
    constants = struct.unpack_from(f"<{slots}d", data, pc)
    locations = data[pc+8*slots:]
    return gates, constants, (words[end:], locations[8*end:])


def prepare(call, root, n):
    for mode, args in (("interleaved", ANGLES), ("inexact", (1.0, 1e-17)), ("pairs", ANGLES)):
        src = root / (mode+".aeth")
        src.write_text(kernel(n, mode == "interleaved"))
        left, right = [root/f"{mode}-{arm}.aqi" for arm in ARMS]
        call("build", src.name, left.name, *(str(x) for x in args))
        call("fold-bound", left.name, right.name)
        a, before, suffix = image(left, n)
        b, after, tail = image(right, n)
        assert before == args and after[:len(before)] == before and suffix == tail
        assert [w[0] for w in suffix[0][:4]] == [18, 6, 6, 13]
        assert len(a) == 3*n + 3
        if mode != "pairs":
            assert left.read_bytes() == right.read_bytes(), mode
        else:
            assert len(b) == 2*n+3 and after[2:] == (sum(ANGLES),)*n
            assert a[:n] == b[:n] and a[-3:] == b[-3:]
            for i, w in enumerate(b[n:-3]):
                assert w == ((6, 5, 7)[i % 3], i, 0, i+2)
    return {k:dict(file=p.name, bytes=p.stat().st_size, sha256=checksum(p), gates=len(image(p, n)[0]))
            for k, p in zip(ARMS, (left, right))}


def run(kit, root, n, engines, pairs, repeats):
    root.mkdir()
    env = {k:v for k,v in os.environ.items() if not k.startswith("AETHER_")}
    env.update(PATH=str(kit), MVK_CONFIG_LOG_LEVEL="1")

    def call(*args):
        return subprocess.check_output([kit/"jxz", "qisa", *args], cwd=root, env=env, timeout=90)

    programs = prepare(call, root, n)
    result = dict(programs=programs, engines={})
    if n == 4:
        files = [programs[k]["file"] for k in ARMS]
        for op, mode, expect, count in [("unitary", ["absolute"], "complete_operator", 512),
                                        ("process", [], "closed_event_tree", 6)]:
            data = json.loads(subprocess.check_output(
                [kit/"jxz", "equiv", op, *files, *mode], cwd=root, env=env, timeout=90))
            assert data["status"] == "numerical" and data["reason"] == expect
            assert data["scope"]["checked"] == count and data["scope"]["max_abs"] < 1e-12
            assert data["left_sha256"] == programs["original"]["sha256"]
            assert data["right_sha256"] == programs["folded"]["sha256"]
            result[op] = data["scope"]
    if pairs:
        # Explicit CLI pre-processing is paid per program, not per dispatch.
        costs = []
        for i in range(pairs+1):
            path = root/f"verified-{i}.aqi"
            _, info = sample([kit/"jxz", "qisa", "fold-bound", programs["original"]["file"], path.name],
                             cwd=root, env=env)
            assert checksum(path) == programs["folded"]["sha256"]
            if i:
                costs.append(dict(ms=info["ms"], rss_bytes=info["rss_bytes"]))
        result["fold_cli"] = costs
    oracle = reference(n)
    for engine in engines:
        def attempt(k, name, output=None):
            program = programs[k]
            if output is None:
                action, opts = "bench", ["--repeat", str(repeats), "--scope", "warm"]
            else:
                action, opts = "run", [output.name, "--checksum", "sha256"]
            raw = call("schedule", action, engine, program["file"], "fp32",
                       *opts, "--work", "resident", "--budget-mib", "64")
            (root/f"{engine}-{k}-{name}.json").write_bytes(raw)
            row = json.loads(raw)
            assert row["status"] == "ok" and row["requested"] == row["selected"] == engine
            assert row["fallback"] is False and row["program_sha256"] == program["sha256"]
            assert row["norm_error"] <= 1e-5 and row["profile"]["resident"] == 1
            assert row["profile"]["gates"] == program["gates"] and row["profile"]["qubits"] == n
            for i, sample in enumerate(row["samples"]):
                if engine == "cpu":
                    assert sample["submits"] == sample["passes"] == 0
                else:
                    assert sample["submits"] == 1 and sample["passes"] == program["gates"]+1
                    assert sample["bytes_down"] == 8*(1 << n)
                    if i:
                        assert sample["bytes_up"] == 0
            if output is not None:
                assert row["output_sha256"] == checksum(output)
            else:
                assert row["scope"] == "warm" and len(row["samples"]) == repeats+1
                if engine != "cpu":
                    assert row["max_cpu_delta"] <= 2e-6
            return row

        info = result["engines"][engine] = {}
        states = {}
        for k in ARMS:
            path = root/f"{engine}-{k}.f32"
            row = attempt(k, "check", path)
            states[k] = [complex(x, y) for x, y in struct.iter_unpack("<ff", path.read_bytes())]
            info[k] = dict(reference=check_state(states[k], oracle), sha256=checksum(path),
                           state_bytes=path.stat().st_size, host_plan_bytes=row["host_plan_bytes"],
                           queue_peak_bytes=row["queue_peak_bytes"], passes=row["samples"][0]["passes"])
        info["difference"] = check_state(states["folded"], states["original"])
        if not pairs:
            continue
        runs = []
        for i in range(pairs):
            order = ARMS if i % 2 == 0 else ARMS[::-1]
            runs.append({k:attempt(k, str(i)) for k in order})
        trial = [dict(results={k:dict(wall_ns=[s["total_ns"] for s in r["samples"]],
                                      rss_bytes=r["rss_peak_bytes"]) for k,r in rows.items()}) for rows in runs]
        metrics = analyze(trial, 1)
        for k in ARMS:
            for field in ("plan_ns", "queue_peak_bytes", "host_plan_bytes", "cold_including_selection_ns"):
                metrics[k][field] = stats([r[k][field] for r in runs])
            for field in ("submit_ns", "kernel_ns", "wait_ns", "read_ns"):
                times = [s[field] for r in runs for s in r[k]["samples"][1:]]
                metrics[k][field] = stats(times) if None not in times else None
        info["timing"] = metrics
        info["paired"] = compare(metrics, *ARMS)
        info["review"] = review(*(metrics[k] for k in ARMS))
        info["faster_pairs"] = sum(b < a for a,b in zip(*(metrics[k]["means"] for k in ARMS)))
        print(n, engine, *(metrics[k]["ns"]["median"] for k in ARMS),
              round(info["paired"]["latency_drop_pct"]["median"], 2), info["review"], flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kit", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--devices", nargs="+", choices=("cpu","metal","vulkan","cuda"), default=["cpu"])
    parser.add_argument("--bench", action="store_true")
    a = parser.parse_args()
    if not __debug__ or len(set(a.devices)) != len(a.devices):
        parser.error("use normal Python and distinct engines")
    kit = a.kit.resolve(strict=True)
    a.work_dir.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="fold-", dir=a.work_dir.resolve()))
    print(folder, flush=True)
    pairs, repeats = (PROTOCOL["target_pairs"], 21) if a.bench else (0, 0)
    data = dict(kit=checksum(kit/"manifest.json"), driver=checksum(Path(__file__)), pairs=pairs,
                repeats=repeats, angles=ANGLES, sizes={})
    for n in (4, 12, 16):
        data["sizes"][n] = run(kit, folder/str(n), n, a.devices, pairs, repeats)
    (folder/"results.json").write_text(json.dumps(data, indent=2, allow_nan=False)+"\n")


if __name__ == "__main__":
    main()
