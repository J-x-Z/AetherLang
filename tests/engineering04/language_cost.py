"""Compare two installed native SDKs on the same clean source tree.

Use the repository root as cwd. Point CC at a common absolute C driver. The
caller chooses the LLVM and SDK environment. Host execution and wait4 only.
Each sample records one child, not the sum of concurrent memory footprints.
"""
import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile

# Run from an AetherLang checkout. Reuse the same observer as the lexer tests.
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"tests/composite"))
from lexer import run, digest
from incremental import parse
from measure import checksum

FIT = ROOT / "examples/learning/train.aeth"
CORE = ROOT / "src_aether/core/aethc.aeth"


def identify(kit):
    m = kit / "manifest.json"
    release = json.loads(m.read_bytes())
    files = {entry["name"]: entry["sha256"] for entry in release["artifacts"]}
    tools = {}
    for name in ("aethc-native", "jxz-native", "aethc"):
        path = kit / name
        assert files[name] == checksum(path), name
        tools[name] = dict(sha256=files[name], bytes=path.stat().st_size)
    return dict(source=release["source_commit"], manifest=checksum(m),
                sdk=release["toolchain"], tools=tools)


def validate(raw, checkpoint):
    history = [json.loads(line) for line in raw.splitlines()]
    timings = history[-1]
    assert len(history) == 33 and timings["epoch"] == 32 and timings["circuits"] > 0
    clean = [{k:v for k,v in entry.items() if not k.endswith("_ns")} for entry in history]
    result = dict(checkpoint=checksum(checkpoint), curve=digest(json.dumps(clean,sort_keys=True).encode()),
                  steps=timings["steps"], circuits=timings["circuits"])
    return result, timings["fit_ns"]


def replay(d, pairs):
    report = json.loads((d/"cost.json").read_bytes())
    rows = report["samples"]
    reference = rows[0]["result"]
    output = Path(tempfile.mkdtemp(dir=d, prefix="playback-"))
    result = dict(schema="aether.language.replay.v1", source=checksum(d/"cost.json"),
                  reference=reference, samples=[])
    for key in ("AETHC", "AETHER_PATH", "AETHER_BACKEND"):
        os.environ.pop(key, None)
    for i in range(pairs+1):
        for name in (("before","after") if i%2 else ("after","before")):
            # Replay existing artifacts without a build between runs.
            exe = d/("1-"+name)/"train"
            code = checksum(exe)
            assert {s["exe"] for s in rows if s["kit"]==name} == {code}
            checkpoint = output/f"fit-{i}-{name}.anm"
            runtime, raw, _ = run(output, [exe, "fit", 1, 3, 11, 32, checkpoint])
            outcome, elapsed = validate(raw, checkpoint)
            assert outcome == reference
            result["samples"].append(dict(pair=i, kit=name, exe=code, run=runtime, fit_ns=elapsed))
    result["paired_delta_pct"] = paired(result["samples"], ["run"])
    (output/"replay.json").write_text(json.dumps(result,indent=2)+"\n")
    print(output)
    for name in ("before","after"):
        values = [s["fit_ns"] for s in result["samples"] if s["kit"]==name and s["pair"]>0]
        print(name, "fit_ns", min(values), statistics.median(values), max(values))


def measure(kit, work):
    compiler = kit/"aethc-native"
    env = dict(AETHC=str(compiler), AETHER_PATH=str(ROOT/"stdlib"), AETHER_BACKEND="llvm")
    os.environ.update(env)
    current, version, _ = run(work, [compiler, "--version"])
    assert b"self-hosted" in version
    check, _, _ = run(work, [compiler, "check", CORE, "--sysroot", ROOT])
    exe = work/"train"
    build, _, _ = run(work, [compiler, "build", FIT, "--sysroot", ROOT,
                             "--backend", "llvm", "-O2", "-o", exe])
    checkpoint = work/"fit.anm"
    runtime, raw, _ = run(work, [exe, "fit", 1, 3, 11, 32, checkpoint])
    result, fit_ns = validate(raw, checkpoint)
    row = dict(startup=current, check=check, build=build, run=runtime, fit_ns=fit_ns,
               bytes=exe.stat().st_size, exe=checksum(exe), result=result)
    project = work/"workspace"
    shutil.copytree(ROOT/"examples/verified", project, ignore=shutil.ignore_patterns("target"))
    path = project/"app/src/main.aeth"
    for stage in ("cold", "warm", "edit"):
        if stage == "edit":
            path.write_text(path.read_text().replace("cursor 3", "cursor three"))
        metric, output, _ = run(project, [kit/"jxz-native","workspace","app","build","--incremental",
                                         "--frozen","--explain","--jobs=2"])
        info = parse(output)
        assert info["compiled"] == dict(cold=info["total"],warm=0,edit=1)[stage]
        row[stage] = dict(**metric, **info)
        _, actual, _ = run(project, [project/"app/target/app"])
        assert actual == (b"32 slots, cursor three\n" if stage == "edit" else b"32 slots, cursor 3\n")
    return row


def paired(rows, stages):
    # Retain the range. These short trials are not significance tests.
    samples = {(s["pair"], s["kit"]):s for s in rows if s["pair"]}
    pairs = sorted({i for i,_ in samples})
    def delta(i,key):
        def value(tag):
            row = samples[i, tag]
            return row["fit_ns"] if key=="fit_ns" else row[key]["wall_ns"]
        return round(100*(value("after")/value("before")-1), 3)
    changes = {}
    for key in [*stages, "fit_ns"]:
        v = [delta(i, key) for i in pairs]
        changes[key] = {"min":min(v),"median":statistics.median(v),"max":max(v)}
    return changes


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("before","after","work-dir"):
        p.add_argument("--"+name,required=True,type=Path)
    p.add_argument("--pairs",type=int,default=6)
    a = p.parse_args()
    if not __debug__ or not 1 <= a.pairs <= 24:
        p.error("use normal Python and between 1 and 24 pairs")
    cc = Path(os.environ.get("CC",""))
    if not cc.is_absolute() or not cc.is_file() or Path.cwd().resolve() != ROOT:
        p.error("run at checkout root with absolute CC")
    if subprocess.check_output(["git", "status", "--porcelain"]):
        p.error("use a clean checkout")
    kits = dict(before=a.before.resolve(strict=True), after=a.after.resolve(strict=True))
    if kits["before"] == kits["after"]:
        p.error("expected two different installations")
    a.work_dir.mkdir(exist_ok=True, parents=True)
    d = Path(tempfile.mkdtemp(dir=a.work_dir.resolve(),prefix="paired-"))
    print(d,flush=True)
    for key in ("AETHER_SYSROOT", "JXZ_ARENA_MIB", "AETHER_PROOF_OPT"):
        os.environ.pop(key, None)
    os.environ.update(TMPDIR=str(d),CLANG_MODULE_CACHE_PATH=str(d/"clang"))
    report = dict(schema="aether.language.paired.v1", host=platform.platform(),
                  kits={k:identify(v) for k,v in kits.items()},
                  head=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),
                  compiler=subprocess.check_output([cc,"--version"],text=True).splitlines()[0],
                  driver=cc.name, driver_sha256=checksum(cc),
                  llvm=os.environ.get("AETHER_LLVM_VERSION"),
                  cpu=os.environ.get("AETHER_LLVM_CPU","default"),
                  sdkroot=Path(os.environ.get("SDKROOT","")).name,
                  source=checksum(FIT), core=checksum(CORE), samples=[])
    for i in range(a.pairs+1):
        for name in (("before","after") if i%2 else ("after","before")):
            work = d/f"{i}-{name}"
            work.mkdir()
            row = measure(kits[name],work)
            if report["samples"]:
                first = report["samples"][0]
                assert row["result"] == first["result"]
                for stage in ("cold","warm","edit"):
                    for key in ("jobs","total","hits","compiled"):
                        assert row[stage][key] == first[stage][key], (stage, key)
            report["samples"].append(dict(pair=i,kit=name,**row))
            (d/"cost.json").write_text(json.dumps(report,indent=2)+"\n")
            print(i, name, row["bytes"], row["fit_ns"], flush=True)
    stages = ("startup","check","build","cold","warm","edit","run")
    report["paired_delta_pct"] = paired(report["samples"], stages)
    (d/"cost.json").write_text(json.dumps(report,indent=2)+"\n")
    for name in kits:
        rows = [s for s in report["samples"] if s["kit"]==name and s["pair"]>0]
        for stage in stages:
            print(name, stage, {k:statistics.median(s[stage][k] for s in rows)
                                 for k in ("wall_ns","cpu_ns","peak_rss_bytes")})
        print(name, "fit_ns", statistics.median(s["fit_ns"] for s in rows))
    replay(d, 16)


if __name__ == "__main__":
    main()
