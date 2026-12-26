"""Measure JXZ check, IR export and independent verification of one frozen workspace."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
from statistics import median
import tempfile

from measure import ROOT, checksum, sample


def canonical(obj):
    encoded = json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256((encoded+"\n").encode()).hexdigest()


def benchmark(compiler, jxz, output):
    compiler, jxz = compiler.resolve(strict=True), jxz.resolve(strict=True)
    output.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, AETHC=str(compiler), AETHER_PATH=str(ROOT/"stdlib"),
               AETHER_BACKEND="llvm", AETHER_VERIFY=str(ROOT/"tools/verify/aether-verify"),
               PYTHONDONTWRITEBYTECODE="1")
    env.pop("AETHER_PROOF_OPT", None)
    metadata = dict(compiler=checksum(compiler), jxz=checksum(jxz), system=platform.platform(),
                    python=platform.python_version(), workload="examples/verified/app",
                    clocks="ms per fresh process including launch. RSS is time(1) maxrss in bytes.",
                    warmups=1, repeats=8)
    with tempfile.TemporaryDirectory(dir=output) as scratch:
        project = Path(scratch)/"verified"
        shutil.copytree(ROOT/"examples/verified", project, ignore=shutil.ignore_patterns("target"))
        app = project/"app"
        certificate = Path(scratch).resolve()/"claims.json"
        commands = {
            "check": ["check", "--frozen"],
            "ir": ["proof-ir", "--frozen"],
            "prove": ["verify", "--strict", "--json"],
            "replay": ["verify", "--strict", "--json", "--replay", certificate],
        }

        def invoke(args):
            data, info = sample([jxz, *args], cwd=app, env=env)
            return data, info

        initial, info = invoke([*commands["prove"], "--certificate", certificate])
        proof = json.loads(initial)
        counts = dict(checked=7, counterexample=0, unknown=0)
        if proof["counts"] != counts:
            raise RuntimeError(proof["counts"])
        certificate_data = json.loads(certificate.read_bytes())
        if set(certificate_data) != {"binding", "results", "obligations"}:
            raise RuntimeError("unexpected certificate schema")
        binding = proof["binding"]
        metadata.update(first_proof=info, certificate_bytes=certificate.stat().st_size,
                        certificate_sha256=checksum(certificate), ir_sha256=binding["ir"],
                        checker=binding["checksums"], backend=binding["backend"], target=binding["target"],
                        bits=binding["bits"], opt=binding["opt"], counts=counts,
                        rules=Counter(c["rule"] for r in proof["results"] for c in r["claims"]))
        trials = []
        # Rotate order so each command occupies every position equally often.
        names = list(commands)
        for iteration in range(metadata["repeats"]+metadata["warmups"]):
            shift = max(0, iteration-1) % len(names)
            order = names[shift:]+names[:shift]
            samples = {}
            for name in order:
                raw, info = invoke(commands[name])
                if name == "ir":
                    if canonical(json.loads(raw)) != binding["ir"]:
                        raise RuntimeError("benchmark and verifier IR differ")
                    info["bytes"] = len(raw)
                elif name in ("prove", "replay"):
                    result = json.loads(raw)
                    if (result["counts"] != counts or bool(result.get("replayed")) != (name == "replay")
                            or any(result[k] != v for k, v in certificate_data.items())):
                        raise RuntimeError("verification results changed between invocations")
                    info["internal_ms"] = result["time_ms"]
                samples[name] = info
            trials.append(dict(order=order, samples=samples))
        timed = [t["samples"] for t in trials[metadata["warmups"]:]]
        stats = {k: median(t[k]["ms"] for t in timed) for k in names}
        delta = {k: median(t[k]["ms"]-t["check"]["ms"] for t in timed) for k in names[1:]}
        return dict(metadata, trials=trials, median_ms=stats, median_added_ms=delta)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("compiler", "jxz", "work-dir"):
        parser.add_argument("--"+flag, type=Path, required=True)
    args = parser.parse_args()
    report = benchmark(args.compiler, args.jxz, args.work_dir.resolve())
    (args.work_dir/"verification-cost.json").write_text(json.dumps(report, indent=2)+"\n")
    print("Median end-to-end ms", report["median_ms"])
    print("Median added ms relative to check", report["median_added_ms"])
