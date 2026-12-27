"""Run the existing AAPCS64 and guard-page harness on the direct.py kernels."""
import argparse
import json
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
from direct import ROOT, SOURCE, GRAPHS, digest
sys.path.insert(0, str(ROOT/"tests/composite"))
from x86 import TESTS, DAG, F32, U32, fixtures


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--results", type=Path, required=True, help="completed direct.py directory")
    a = p.parse_args()
    if not __debug__:
        p.error("run without Python -O")
    if platform.machine().lower() not in ("aarch64", "arm64") or sys.platform not in ("darwin", "linux"):
        p.error("requires native AArch64 Darwin or Linux")
    root = a.results.resolve()
    index = json.loads((root/"result.json").read_bytes())
    kit = Path(index["sdk"])/"composite/bin"
    out = Path(tempfile.mkdtemp(prefix="abi-", dir=root))
    jobs, flags, objects = [], [], []
    for name in GRAPHS:
        work = root/name
        assert digest(work/"report.json") == index["graphs"][name]["report_sha256"]
        report = json.loads((work/"report.json").read_bytes())
        assert report["source_sha256"] == digest(SOURCE)
        for tool, key in (("aether-codegen", "generator"), ("aether-cc", "driver"), ("aether-ir", "ir_driver")):
            assert digest(kit/tool) == report["toolchain"][key+"_sha256"]
        for entry in report["graphs"]:
            fns = entry["functions"]
            dag = entry["forms"]["0"]["dag"]
            i = len(jobs)
            job = DAG("_".join(fns), F32 if dag["type"] == "f32" else U32)
            job.nodes, job.root = list(map(tuple, dag["nodes"])), dag["root"]
            jobs.append(job)
            for backend, emitter, pre, ext in (("isa", "arm64", "", ".s"), ("direct-llvm", "llvm", "ir_", ".ll")):
                # Preserve the four-lane objects already invoked by ACX. Add
                # independent eight-lane versions of the same checked expressions.
                c = next(c for c in report["candidates"] if c["backend"] == backend
                         and c["functions"] == fns and c["lanes"] == 4 and not c["rewritten"])
                assert c["verified"] and digest(work/c["object"]) == c["sha256"]
                flags.append(f"-D{pre}ac_test_{i}_4="+c["symbol"])
                sym = f"{pre}ac_test_{i}_8"
                src, obj = out/(sym+ext), out/(sym+".o")
                subprocess.run([kit/"aether-codegen", "emit", emitter, work/"checked.json", src,
                                sym, "8", sys.platform, "original", *fns], check=True, timeout=30)
                cmd = ([kit/"aether-cc", "-c", src] if backend == "isa" else
                       [kit/"aether-ir", "build", src, "-O2", "--emit-obj"])
                subprocess.run([*cmd, "-o", obj], check=True, timeout=60)
                objects.extend([work/c["object"], obj])
    fixtures(out, jobs, arm=True)
    exe = out/"arm-client"
    subprocess.run([kit/"aether-cc", "-std=c11", "-O2", "-UNDEBUG", "-Wall", "-Wextra", "-Werror",
                    "-ffp-contract=off", "-fno-fast-math", "-fno-vectorize", "-fno-slp-vectorize",
                    "-I", out, *flags, TESTS/"arm_client.c", *objects, "-o", exe], check=True, timeout=60)
    data = json.loads(subprocess.check_output([exe], timeout=30))
    assert data["programs"] == len(jobs) and data["calls"] == 1352*len(jobs)
    assert data["elements"] == 41012*len(jobs) and data["nan_pairs"] > 0
    print(out, data)
    data.update(kernels=[j.name for j in jobs], objects={path.name: digest(path) for path in objects})
    (out/"result.json").write_text(json.dumps(data, indent=2)+"\n")


if __name__ == "__main__":
    main()
