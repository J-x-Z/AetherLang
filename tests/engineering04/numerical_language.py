"""Run the Core and Script numerical examples against independent CPU references."""
import argparse
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from measure import ROOT, build, checksum, sample
import training

SRC = ROOT / "examples/language04"
PAIR_TOL = 2e-10
CENTRAL_TOL = training.CONFIG["limits"]["quantum_central"]


def math_reference():
    # The alternating columns of X^T are copied to f32 before X[0,0] is changed.
    return [dict(original=16777217, copy_f32=16777216, aliased=2, product=[3, 8],
                 loss=12, dw=[6, 7, 9], db=db, accumulated_dw0=12,
                 readonly=9, bad_step=1) for db in (2, 0)]


def bell_reference(seed, shots=64):
    # The control rotates only the |11> branch. Its inverse restores the pair.
    # The second measurement consumes one word even though its result is certain.
    stream = training.Sequence(seed)
    bits = []
    for _ in range(shots):
        bits.append(int(stream.unit() >= 0.5))
        stream.unit()
    return dict(rotated_p01=0.5 * math.sin(math.pi / 6)**2, restored_p01=0.0,
                xx=1.0, z0=0.0, bit=bits[0], z1_measured=1 - 2 * bits[0],
                z1_corrected=1, shots=shots, ones=sum(bits), stream=stream.x, pool_peak=576)


def learning_reference(kind):
    """Re-use the FP64 simulator from training.py with in-memory weights."""
    width = 3 if kind == 1 else 4
    rng = training.Sequence(11)

    def initialized(rows, cols):
        limit = math.sqrt(6 / (rows + cols))
        return [(2 * rng.unit() - 1) * limit for _ in range(rows * cols)]

    p = initialized(2, width) + ([0.] * width if kind == 1 else [])
    p += initialized(1, width) + [0.]
    # Bypass only ANM1 file decoding. The examples neither save nor reload a file.
    # The frozen model has exactly the same forward map as the trainable hybrid.
    spec = dict(kind=1 if kind == 1 else 3, width=width, weights=p)

    def probabilities():
        return [training.reference_forward(None, x, y)[0] for x, y in ((.37, -.25), (-.6, .42))]

    def loss():
        a, b = probabilities()
        return -(math.log(a) + math.log1p(-b)) / 2

    with patch.object(training, "unpack", lambda _: spec):
        before, baseline = probabilities(), loss()
        d = [0.] * len(p)
        start = 8 if kind == 5 else 0
        h = 1e-5
        for i in range(start, len(p)):
            original = p[i]
            p[i] = original + h
            plus = loss()
            p[i] = original - h
            minus = loss()
            p[i] = original
            d[i] = (plus - minus) / (2 * h)
        first = p[0]
        norm = math.sqrt(sum(x*x for x in d))
        assert 0 < norm < 10  # Clipping is inactive on these two examples.
        for i in range(start, len(p)):
            p[i] -= 0.05 * d[i]
        return dict(kind=kind, blocks=4 if kind == 1 else 3, parameters=13,
                    trainable=13 - start, before=before, loss=baseline, norm=norm,
                    first=[first, d[0], p[0]], after=probabilities(), steps=1)


def compare(actual, expected, tolerance, key):
    if isinstance(expected, list):
        assert isinstance(actual, list) and len(actual) == len(expected), key
        for index, (x, y) in enumerate(zip(actual, expected)):
            compare(x, y, tolerance, f"{key}[{index}]")
    elif isinstance(expected, dict):
        assert isinstance(actual, dict) and actual.keys() == expected.keys(), key
        for name, value in expected.items():
            compare(actual[name], value, tolerance, f"{key}.{name}")
    elif isinstance(expected, int):
        # In particular, never round a 64-bit random stream state to a float.
        assert type(actual) is int and actual == expected, (key, actual, expected)
    else:
        assert type(actual) in (float, int) and abs(actual - expected) <= tolerance, (key, actual, expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--seed", type=Path, help="also check the Rust seed compiler")
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--backends", choices=("llvm", "c"), nargs="+", default=("llvm", "c"))
    parser.add_argument("--opts", choices=("0", "2"), nargs="+", default=("0", "2"))
    args = parser.parse_args()
    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    compilers = {"native": args.compiler.resolve()}
    if args.seed:
        compilers["seed"] = args.seed.resolve()
    refs = dict(math=math_reference(), circuit=[bell_reference(seed) for seed in (11, 42)],
                learning=[learning_reference(kind) for kind in (1, 3, 5)])
    files = [SRC / f"{name}{suffix}" for name in refs for suffix in (".aeth", ".ath", "_ops.aeth")]
    report = dict(sources={p.name: checksum(p) for p in files},
                  tools={k: checksum(v) for k, v in compilers.items()}, reference=refs,
                  tolerances=dict(central=CENTRAL_TOL, pair=PAIR_TOL), runs=[])
    first = {}
    with TemporaryDirectory(dir=work) as out, patch.dict(os.environ, {"TMPDIR": out}):
        for role, compiler in compilers.items():
            for backend in args.backends:
                for opt in args.opts:
                    for name, reference in refs.items():
                        for suffix in ("aeth", "ath"):
                            label = f"{role}-{backend}-O{opt}-{name}-{suffix}"
                            exe = Path(out) / label
                            build(compiler, SRC / f"{name}.{suffix}", exe, backend, opt)
                            data, _ = sample([exe], cwd=out)
                            rows = [json.loads(line) for line in data.splitlines()]
                            compare(rows, reference, CENTRAL_TOL if name == "learning" else PAIR_TOL, label)
                            compare(rows, first.setdefault(name, rows), PAIR_TOL, label)
                            report["runs"].append(dict(id=label, rows=rows))
                            print(label, "ok", flush=True)
    assert report["sources"] == {p.name: checksum(p) for p in files}
    (work / "numerical_language.json").write_text(json.dumps(report, allow_nan=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
