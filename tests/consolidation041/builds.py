#!/usr/bin/env python3
"""Native LLVM JXZ build and cache checks on isolated copies of real projects.

Start with --kit SDK --work-dir DIR. Repeat --llvm PREFIX for a real toolchain
switch and return to the first version. --project all adds the compiler and
JXZ itself. --measure records wall time and the host time(1) RSS field.
"""
import argparse
import collections
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE.parent / "engineering04"))
from incremental import parse
from measure import ROOT, checksum, sample
from real_builds import copy_sources, mutate, observe

PROJECTS = ("app", "jxz", "aethc-native")


def command(args, cwd, env):
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, timeout=300)
    if result.returncode:
        raise RuntimeError((Path(args[0]).name, result.returncode, result.stderr[-1400:]))
    return result.stdout


def prepare(name, folder, sysroot):
    copy_sources(sysroot / "stdlib", folder / "stdlib")
    copy_sources(ROOT / "examples/verified", folder / "verified")
    if name == "app":
        return folder / "verified/app"
    main, source = ("main", "jxz/src") if name == "jxz" else ("aethc", "src_aether/core")
    copy_sources(ROOT / source, folder / "src")
    (folder / "Jxz.toml").write_text(
        f"[package]\nname='{name}'\n[build]\nmain='src/{main}.aeth'\n")
    return folder


def snapshot(folder):
    # The stock mutation helpers edit existing source files only.
    digest = hashlib.sha256()
    for file in sorted(folder.rglob("*")):
        rel = file.relative_to(folder)
        if ("target" in rel.parts or
                (file.name not in ("Jxz.toml", "Jxz.lock") and file.suffix not in (".ath", ".aeth"))):
            continue
        digest.update(rel.as_posix().encode() + b"\0" + bytes.fromhex(checksum(file)))
    return digest.hexdigest()


def graph(cache, count):
    file = cache / "graph.txt"
    entries = [line.split() for line in file.read_bytes().splitlines()]
    kinds = collections.Counter(fields[0] for fields in entries)
    keys = [row[1:] for row in entries if row[0] == b"K"]
    assert len(keys) == count and all(len(key) == 7 for key in keys)
    assert [int(key[0]) for key in keys] == list(range(1, count+1))
    assert all(key[1:5] == keys[0][1:5] for key in keys)
    return dict(sha256=checksum(file), modules=kinds[b"M"], functions=kinds[b"F"],
                generic_instances=sum(row[0] == b"F" and int(row[4]) != 0 for row in entries),
                references=kinds[b"R"], tool_key=keys[0][1].decode(), options_key=keys[0][2].decode(),
                object_sha256=[checksum(cache / f"u{i:03d}.o") for i in range(1, count+1)])


def toolchains(env, work, prefixes):
    versions = {}
    for location in prefixes or [None]:
        local = env.copy()
        if location:
            prefix = location.resolve(strict=True)
            v = command([prefix / "bin/clang", "-dumpversion"], work, env).decode().strip()
            local.update(AETHER_LLVM_PREFIX=str(prefix), AETHER_LLVM_VERSION=v)
        version = command([local["CC"], "-dumpversion"], work, local).decode().strip()
        assert version not in versions and (not location or version == v), version
        assert command([local["AETHC"], "--llvm-version"], work, local).decode().strip() == version
        versions[version] = local
    return versions


def run_project(args, name, folder, roots, tools, save):
    project = prepare(name, folder, roots)
    cache = project / "target/.jxz-llvm-v1"
    exe = project / "target" / name
    base = [args.jxz, "build", "--frozen", "--release"]
    incremental = [*base, "--incremental", "--explain", f"--jobs={args.jobs}"]
    first = next(iter(tools))
    cases = [("cold", first), *(("warm", first) for _ in range(args.repeats)),
             ("private", first), ("public", first)]
    if len(tools) > 1:
        for version in [*list(tools)[1:], first]:
            cases.extend([("switch", version), ("switch-warm", version)])
    previous = None
    seen = {}
    dirty = False
    for case, version in cases:
        if case in ("private", "public"):
            mutate(name, folder, case)
            dirty = True
        env = dict(tools[version], AETHER_PATH=str(folder / "stdlib"))
        row = dict(project=name, case=case, llvm=version, source_sha256=snapshot(folder))

        def build(which, argv):
            if args.measure:
                data, stats = sample(argv, cwd=project, env=env, timeout=300)
                # Keep host paths out of reports. time(1) is not a sum of tree RSS.
                stats["warning_count_capped_at_25"] = len(stats.pop("warnings"))
                row[which + "_measurement"] = stats
            else:
                data = command(argv, project, env)
            row[which + "_sha256"] = checksum(exe)
            row[which + "_bytes"] = exe.stat().st_size
            row[which + "_observed"] = observe(name, folder, exe, env, dirty)
            return data

        # The regular build is a separate whole-program compilation. Its
        # behavior must match, but its bytes may differ from partitioned IR.
        build("whole", base)
        info = parse(build("incremental", incremental))
        assert info["total"] > 0 and info["jobs"] == args.jobs
        row.update(cache=info, graph=graph(cache, info["total"]))
        assert row["whole_observed"] == row["incremental_observed"]
        if case == "cold":
            assert set(info["reasons"]) == {"missing"}
        elif case in ("warm", "switch-warm"):
            assert info["compiled"] == 0
        elif case == "switch":
            assert info["hits"] == 0 and set(info["reasons"]) == {"toolchain"}
        else:
            assert row["source_sha256"] != previous["source_sha256"]
            assert info["compiled"] > 0
            if case == "private":
                assert info["hits"] > 0 and "definition" in info["reasons"]
                assert row["whole_observed"] != previous["whole_observed"]
            if name == "app" and case == "public":
                assert "dependency-abi" in info["reasons"]
        identity = (version, row["source_sha256"])
        same = seen.get(identity)
        if same:
            for key in ("whole_sha256", "incremental_sha256", "whole_observed", "graph"):
                assert row[key] == same[key], (case, key)
            row["identical_to"] = same["case"]
        else:
            seen[identity] = row
        save(row)
        previous = row


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kit", type=Path, required=True)
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--jxz", type=Path)
    p.add_argument("--compiler", type=Path)
    p.add_argument("--sysroot", type=Path)
    p.add_argument("--llvm", type=Path, action="append")
    p.add_argument("--project", choices=(*PROJECTS, "all"), default="app")
    p.add_argument("--jobs", type=int, choices=range(1,5), default=1)
    p.add_argument("--repeats", type=int, choices=range(1,11), default=1, help="unchanged rebuilds")
    p.add_argument("--measure", action="store_true")
    a = p.parse_args()
    if not __debug__:
        p.error("assertions required")
    kit = a.kit.resolve(strict=True)
    a.jxz = (a.jxz or kit / "jxz-native").resolve(strict=True)
    compiler = (a.compiler or kit / "aethc-native").resolve(strict=True)
    sysroot = (a.sysroot or kit).resolve(strict=True)
    cc = (kit / "aether-cc").resolve(strict=True)
    a.work_dir.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="builds-", dir=a.work_dir.resolve()))
    print(out, flush=True)
    env = {k:v for k,v in os.environ.items() if not k.startswith(("AETHER_", "JXZ_", "LLVM_SYS_"))}
    env.update(CC=str(cc), AETHC=str(compiler), AETHER_BACKEND="llvm")
    report = dict(status="running", host=platform.platform(), measured=a.measure,
                  kit_manifest_sha256=checksum(kit/"manifest.json") if (kit/"manifest.json").is_file() else None,
                  sysroot_manifest_sha256=checksum(sysroot/"manifest.json") if (sysroot/"manifest.json").is_file() else None,
                  driver_sha256=checksum(a.jxz), compiler_sha256=checksum(compiler),
                  cc_sha256=checksum(cc), script_sha256=checksum(Path(__file__)),
                  jobs=a.jobs, flags=["--release","--frozen"], rows=[])

    def save(row=None):
        if row:
            report["rows"].append(row)
            info = row["cache"]
            print(row["project"], row["case"], row["llvm"], info["hits"], "/", info["total"], flush=True)
        (out / "results.json").write_text(json.dumps(report, indent=2) + "\n")

    with tempfile.TemporaryDirectory(dir=out) as tmp:
        env["TMPDIR"] = tmp
        tools = toolchains(env, Path(tmp), a.llvm)
        report["llvm"] = list(tools)
        report["compiler_version"] = command([compiler, "--version"], Path(tmp), env).decode().strip()
        report["driver_version"] = command([a.jxz, "--version"], Path(tmp), env).decode().strip()
        report["isolation"] = "switch-and-return" if len(tools) > 1 else "not_tested"
        save()
        for name in PROJECTS if a.project == "all" else (a.project,):
            run_project(a, name, Path(tmp)/name, sysroot, tools, save)
    report["status"] = "passed"
    save()


if __name__ == "__main__":
    main()
