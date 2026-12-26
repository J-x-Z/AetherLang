#!/usr/bin/env python3
"""Check CPU Aether tensor and queue workloads with independent NumPy references."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
TESTS = ["tensor04/" + name for name in ("core", "views", "linear", "queue", "sparse", "contiguous")]
if sys.platform == "darwin" or sys.platform.startswith("linux"):
    TESTS.append("tensor04/resident")
LEGACY = ["math/layout_cases", "math/tensor_autodiff", "compute/runtime",
          "compute/planning", "compute/applications"]


def check(actual, expected, tol=1e-13):
    actual, expected = np.asarray(actual).ravel(), np.asarray(expected).ravel()
    assert np.isfinite(actual).all() and np.isfinite(expected).all()
    np.testing.assert_allclose(actual, expected, atol=tol, rtol=0, equal_nan=False)
    return float(np.max(np.abs(actual - expected)))


def resident(text, backend):
    rows = [line.split() for line in text.splitlines() if line]
    assert len(rows) == 8 and rows[0][0] == "device"
    code, device_id, shared, fp64 = map(int, rows[0][1:5])
    assert code == backend and (device_id != 0) == (backend == 2)
    assert rows[-1] == ["remaining", "0", "146", "146"]
    batches = []
    for index, shape in enumerate([(1, 1), (2, 4), (8, 8)]):
        stats, data = rows[2*index+1:2*index+3]
        assert stats[0] == "resident" and data[0] == "output"
        (g, b, upload, download, submitted, completed, used, peak,
         sending, first, second, receiving) = map(int, stats[1:])
        assert (g, b) == shape and submitted == completed == 2*g*b
        assert upload == 4*(g*384 + b*288 + 144) and download == 4*g*b*192
        assert upload + 2*download <= used <= peak <= 8388608
        x = (((np.arange(g*384)*7+3) % 29 - 14) / 19).astype(np.float32).astype(np.float64)
        y = (((np.arange(b*288)*5+9) % 31 - 15) / 17).astype(np.float32).astype(np.float64)
        u = (((np.arange(144)*11+1) % 23 - 11) / 13).astype(np.float32).astype(np.float64)
        answer = (x.reshape(g, 1, 24, 16).swapaxes(-1, -2)
                  @ y.reshape(b, 24, 12) @ u.reshape(12, 12))
        observed = np.array(data[1:], dtype=float).reshape(answer.shape)
        batches.append(dict(count=g*b, upload_bytes=upload, download_bytes=download,
                            submitted=submitted, completed=completed, resident_bytes=used,
                            peak_bytes=peak, upload_ns=sending, download_ns=receiving,
                            first_sync_gemm_ns=first, second_sync_gemm_ns=second,
                            max_abs_error=check(observed, answer, 1e-5),
                            relative_l2=float(np.linalg.norm(observed-answer)/np.linalg.norm(answer))))
    return dict(device_name=" ".join(rows[0][5:]), device_id=device_id, backend=code,
                unified_memory=bool(shared), provider_fp64=bool(fp64), remaining_bytes=0,
                batches=batches)


def oracle(name, text):
    if name == "tensor04/resident":
        return resident(text, 1)
    rows = [line.split() for line in text.splitlines() if line]
    table = {row[0]: row[1:] for row in rows}

    def fields(key):
        return np.array(table[key], dtype=np.float64)

    if name == "tensor04/core":
        a = ((np.arange(24) - 7) / 8).reshape(2, 1, 3, 4).swapaxes(-2, -1)[:, :, 1::2]
        b = ((np.arange(18) % 7 - 3) / 4).reshape(3, 3, 2)
        return dict(bmm_max_error=check(fields("bmm"), a @ b, 0))
    if name == "tensor04/views":
        i = np.arange(12)
        a = ((i - 4) / 7 + 1j * ((3 * i) % 5) / 6).reshape(2, 1, 3, 2).swapaxes(-2, -1)
        b = ((np.arange(18) % 7 - 3) / 5).astype(np.float32).reshape(3, 3, 2)
        answer = a.conj() @ b
        observed = fields("mixed").reshape(-1, 2)
        z = observed[:, 0] + 1j * observed[:, 1]
        summary = [answer.sum().real, answer.sum().imag, np.linalg.norm(answer)]
        check(fields("strides"), [50625, 11105], 0)
        check(fields("scale"), [8, 4, 4, 8], 0)
        check(fields("norm"), np.sqrt(1 + 4096e-16), 0)
        return dict(complex_max_error=check(z, answer), reduction_max_error=check(fields("summary"), summary),
                    layouts=50625, injective=11105)
    if name == "tensor04/linear":
        a = np.array([[0., 2., -1., 3.], [3., 1., 2., -1.], [1., -2., 5., 1.], [2., 0., 1., 6.]]).T
        b = np.array([[1., 2., 3., 4.], [-1., .5, 2., 7.]]).T
        x = fields("solve").reshape(4, 2)
        return dict(direct_max_error=check(x, np.linalg.solve(a, b)), residual_max=check(a @ x, b))
    if name == "tensor04/queue":
        layout = np.zeros(8, dtype=np.float32)
        np.ndarray((2, 3), np.float32, layout, strides=(12, 8))[:] = np.arange(1, 7).reshape(2, 3)
        check(fields("interleaved"), layout, 0)
        check(fields("queue55"), [6, 9, 28, 28], 0)
        check(fields("queue56"), [0, 1, 28, 56], 0)
        check(fields("vmap"), [12, 0, 0, 0], 0)
        return dict(budget_rejected_bytes=55, peak_bytes=56, rejected_batch_submissions=0)
    if name == "tensor04/sparse":
        i = np.arange(33)
        a = np.diag(4 + (i % 4) * .25) - np.eye(33, k=1) - np.eye(33, k=-1)
        rhs = np.column_stack([np.sin(i * .31) + (i % 5) / 10, np.cos(i * .23)]).astype(np.float32)
        spmm = check(fields("spmm"), (a @ rhs).astype(np.float32), 0)
        b = rhs[:, 0].astype(np.float64)
        x = fields("cg")
        ratio = float(np.linalg.norm(a @ x - b) / np.linalg.norm(b))
        steps, measured, used, peak = fields("residual")
        assert 1 <= steps <= 40 and ratio <= 1e-6 and abs(measured - ratio) < 1e-13
        assert used == 1700 and peak == used + 44 * 33
        check(fields("identity143"), [6, 56, 136], 0)
        check(fields("identity144"), [0, 56, 144], 0)
        return dict(spmm_max_error=spmm, cg_max_error=check(x, np.linalg.solve(a, b), 1e-6),
                    relative_residual=ratio, iterations=int(steps), peak_bytes=int(peak))
    if name == "compute/planning":
        dims = (5, 9, 2, 7, 3)
        matrices = [(((np.arange(m*n) * 5 + j * 3) % 17 - 8) / 32 + j / 64).reshape(m, n)
                    for j, (m, n) in enumerate(zip(dims, dims[1:]))]
        chain = check(fields_after(table["chain"], "values"), np.linalg.multi_dot(matrices), 1e-6)
        data = np.array([[.4, 2.2, .25], [2, 1, -.25], [-2, -1, -.25], [-.4, -2.2, .25]],
                        dtype=np.float32).astype(np.float64)
        x = np.array([[.5, .25, -.5, .125], [-.25, .5, .25, -.125]])
        u, s, vh = np.linalg.svd(data, full_matrices=False)
        compressed = (u[:, :2] * s[:2]) @ vh[:2]
        sigmas = check(np.array(table["svd"][1:4], dtype=float), s, 2e-6)
        low = check(fields_after(table["svd"], "values"), x @ compressed, 2e-6)
        assert "backend=1" in table["planning"] and "remaining=0" in table["planning"]
        return dict(chain_max_error=chain, singular_max_error=sigmas, rank2_max_error=low)
    if name == "compute/applications":
        i = np.arange(12)
        batch = ((i - 4) / 8).reshape(2, 2, 3) @ ((5 - i) / 4).reshape(2, 3, 2)
        heat = .6 * np.eye(8) + .2 * (np.roll(np.eye(8), 1, 0) + np.roll(np.eye(8), -1, 0))
        result = np.linalg.matrix_power(heat, 16) @ np.sin(np.arange(8) * np.pi / 4)
        amplitude = float(re.search(r"amplitude=([^\s]+)", text)[1])
        assert "backend=1" in table["applications"] and "remaining=0" in table["applications"]
        return dict(vmap_max_error=check(fields("vmap"), batch),
                    diffusion_error=check(amplitude, result[2], 1e-6))
    return None


def fields_after(parts, label):
    return np.array(parts[parts.index(label)+1:], dtype=float)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    if not __debug__:
        raise SystemExit("Run without Python -O so differential checks are active")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--backends", choices=["llvm", "c"], nargs="+", default=["llvm", "c"])
    parser.add_argument("--legacy", action="store_true", help="include five earlier CPU tests unchanged")
    parser.add_argument("--loader", type=Path, help="use an existing object built from runtime/compute/loader.c")
    parser.add_argument("--metal-provider", type=Path,
                        help="also run the first backend's resident workload on this macOS Metal provider")
    args = parser.parse_args()
    if args.metal_provider and sys.platform != "darwin":
        parser.error("--metal-provider requires macOS")
    cc, work = args.compiler.resolve(), args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, TMPDIR=str(work))
    loader = args.loader.resolve() if args.loader else work / "loader.o"
    if not args.loader:
        subprocess.run([env.get("CC", "clang"), "-std=c11", "-O2", "-c",
                        ROOT / "runtime/compute/loader.c", "-o", loader],
                       cwd=work, env=env, check=True, timeout=60)
    libs = ["-l", "dl", "-l", "m"] if sys.platform.startswith("linux") else []
    tests = TESTS + (LEGACY if args.legacy else [])
    records = []
    summary = dict(compiler=str(cc), compiler_sha256=digest(cc), loader_sha256=digest(loader),
                   system=platform.platform(), machine=platform.machine(), numpy=np.__version__,
                   records=records, expected=len(tests)*len(args.backends), passed=0)
    report = work / "tensor04.json"
    for backend in args.backends:
        for name in tests:
            src = ROOT / "tests/regressions" / f"{name}.aeth"
            binary = work / f"{src.stem}-{backend}"
            queue = name.startswith("compute/") or name in ("tensor04/queue", "tensor04/sparse", "tensor04/resident")
            link = ["--link-object", loader, *libs] if queue else []
            cmd = list(map(str, [cc, "build", src, "--sysroot", ROOT, "--backend", backend,
                                 "-O2", *link, "-o", binary]))
            record = dict(case=name, backend=backend, command=cmd, passed=False, source_sha256=digest(src))
            records.append(record)
            try:
                for action, command in [("build", cmd), ("run", [str(binary)])]:
                    start = time.monotonic()
                    result = subprocess.run(command, cwd=work, env=env, timeout=60,
                                            text=True, capture_output=True)
                    log = work / f"{binary.name}.{action}.txt"
                    log.write_text(result.stdout + result.stderr)
                    record[action] = dict(seconds=time.monotonic()-start, exit=result.returncode,
                                          log=log.name, warnings=result.stderr.count("warning:"))
                    if result.returncode:
                        raise RuntimeError(f"{name}/{backend} {action} failed. See {log}")
                record["independent"] = oracle(name, result.stdout)
                if name == "tensor04/resident" and args.metal_provider and backend == args.backends[0]:
                    provider = args.metal_provider.resolve()
                    command = [str(binary), "metal", str(provider)]
                    log = work / f"{binary.name}.metal.txt"
                    run = subprocess.run(command, cwd=work, env=env, timeout=60,
                                         text=True, capture_output=True)
                    log.write_text(run.stdout + run.stderr)
                    record["metal"] = dict(command=command, provider_sha256=digest(provider),
                                           log=log.name, exit=run.returncode)
                    if run.returncode:
                        raise RuntimeError(f"Metal workload failed. See {log}")
                    record["metal"]["independent"] = resident(run.stdout, 2)
                record["passed"] = True
                summary["passed"] += 1
                print(f"PASS {backend} {name}", flush=True)
            finally:
                report.write_text(json.dumps(summary, indent=2) + "\n")
    print(f"{summary['passed']}/{summary['expected']} passed. {report}")


if __name__ == "__main__":
    main()
