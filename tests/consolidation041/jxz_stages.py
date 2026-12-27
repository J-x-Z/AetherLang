#!/usr/bin/env python3
"""Isolated JXZ app builds on a POSIX SDK. Run with --kit SDK/bin --work-dir DIR.

Each arm starts without target/. No attempt is made to evict OS caches. Whole
always precedes incremental as in builds.py. Each arm retains its own target/
at the same absolute path during builds. Only the traced arm redirects AETHC
and CC. The relay preserves arguments, descriptors, cwd and inherited env.
The real executable receives its original full path as argv[0].

Only stock rows measure uninstrumented wall time. A relay changes the launcher
path and byte count hashed by JXZ and adds a process, spawn/wait and event I/O.
Child spans include spawn/wait and any nested children. Internal clang, shell,
xcrun and other launches not using AETHC/CC are not individually intercepted.
Remaining wall time includes JXZ, runner and uncovered observer overhead.
wall_partition_ns partitions one row exactly, even during overlaps. Medians
of separate categories need not add up. Traced minus stock is not a correction
factor. Building the relay and checking app output and bytes are untimed.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from statistics import median
import subprocess
import tempfile
import time

# Filled in at setup before the first build. No logging descriptors leak into
# the build. One private file per invocation avoids merging parallel records.
RELAY = r'''
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
extern char **environ;
static long long ns(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) _exit(125);
    return (long long)t.tv_sec * 1000000000LL + t.tv_nsec;
}
int main(int argc, char **argv) {
    const char *name = strrchr(argv[0], '/');
    int front = !strcmp(name ? name+1 : argv[0], "aethc-native");
    argv[0] = front ? FRONT : DRIVER;
    pid_t child = -1, parent = getppid(), self = getpid();
    int status = 0, code = 127;
    long long start = ns();
    int err = posix_spawn(&child, argv[0], NULL, NULL, argv, environ);
    long long spawned = ns();
    if (!err) {
        pid_t done;
        do { done = waitpid(child, &status, 0); } while (done < 0 && errno == EINTR);
        if (done != child) return 125;
        code = WIFSIGNALED(status) ? -WTERMSIG(status) : WEXITSTATUS(status);
    }
    long long stop = ns();
    char path[sizeof(EVENTS)+80];
    snprintf(path, sizeof path, "%s/%ld-%lld", EVENTS, (long)self, start);
    FILE *log = fopen(path, "wbx");
    if (!log) return 125;
    fprintf(log, "%ld %ld %ld %lld %lld %lld %d %d %d\n",
            (long)parent, (long)self, (long)child, start, spawned, stop, code, err, argc);
    for (int i=0; i<argc; ++i) fwrite(argv[i], 1, strlen(argv[i])+1, log);
    int bad = ferror(log);
    if (fclose(log) || bad) return 125;
    if (code < 0) { signal(-code, SIG_DFL); raise(-code); return 128-code; }
    return code;
}
'''


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def setup_relay(out, kit, host_cc):
    tools = out / "relay"
    tools.mkdir()
    events = out / "events"
    events.mkdir()
    # Byte escapes are independent of C compiler file encodings.
    paths = dict(FRONT=kit/"aethc-native", DRIVER=kit/"aether-cc", EVENTS=events)
    header = "".join('#define %s "%s"\n' % (key, "".join("\\%03o" % x for x in os.fsencode(path)))
                     for key, path in paths.items())
    source = tools / "relay.c"
    source.write_text(header + RELAY, encoding="ascii")
    subprocess.run([host_cc, "-std=c11", "-O2", str(source), "-o", str(tools/"aethc-native")],
                   cwd=tools, check=True)
    shutil.copy2(tools/"aethc-native", tools/"aether-cc")
    return tools, events


def stage(argv):
    kind = "AETHC" if Path(argv[0]).name == "aethc-native" else "CC"
    for arg in ("-###", "--version", "--llvm-version", "-dumpmachine",
                "-dumpversion", "-print-resource-dir", "--emit-units"):
        if arg in argv[1:]:
            return kind + "." + arg
    if kind == "AETHC":
        return "AETHC." + (argv[1] if len(argv) > 1 else "other")
    if "-c" in argv:
        return "CC.compile"
    if "-o" in argv:
        return "CC.compile-link" if "-x" in argv or any(
            a.endswith((".ll", ".bc", ".c", ".s")) for a in argv[1:]) else "CC.link"
    return "CC.other"


def timeline(events, start, stop):
    calls = []
    for path in events.iterdir():
        header, payload = path.read_bytes().split(b"\n", 1)
        parent, relay, child, t0, t1, t2, code, err, argc = map(int, header.split())
        argv = list(map(os.fsdecode, payload.split(b"\0")[:-1]))
        if len(argv) != argc or not start <= t0 <= t1 <= t2 <= stop:
            raise ValueError("incomplete record or unrelated monotonic clock")
        calls.append(dict(stage=stage(argv), argv=argv, parent=parent, relay=relay, child=child,
                          start_ns=t0-start, end_ns=t2-start, spawn_ns=t1-t0, elapsed_ns=t2-t0,
                          status=code, spawn_errno=err))
    calls.sort(key=lambda c: c["start_ns"])
    counts = Counter(c["stage"] for c in calls)
    # Never add parallel compile times or count a nested CC twice as wall time.
    split, summed, union = Counter(), Counter(), Counter()
    edges = {0, stop-start}
    for c in calls:
        edges.update((c["start_ns"], c["end_ns"]))
        summed[c["stage"]] += c["elapsed_ns"]
    edges = sorted(edges)
    for a, b in zip(edges, edges[1:]):
        active = {c["stage"] for c in calls if c["start_ns"] <= a < c["end_ns"]}
        split[" & ".join(sorted(active)) or "other"] += b-a
        for name in active:
            union[name] += b-a
    covered = stop-start-split["other"]
    return dict(calls=calls, count=len(calls), counts=counts, summed_ns=summed,
                union_by_stage_ns=union, wall_partition_ns=split, tool_union_ns=covered,
                excess_nested_or_parallel_ns=sum(summed.values())-covered, other_ns=split["other"])


def copy_fixture(source, path):
    files = ["Jxz.toml", "app/Jxz.toml", "app/src/main.aeth", "queue/Jxz.toml",
             "queue/src/lib.aeth", "shape/Jxz.toml", "shape/src/lib.aeth"]
    files += [f for f in ("Jxz.lock", "app/Jxz.lock", "app/.aether-llvm") if (source/f).is_file()]
    for rel in files:
        (path/rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source/rel, path/rel)
    return {f: sha(path/f) for f in files}


def check_build(row, project, env, output, jobs):
    exe = project / "target/app"
    actual = subprocess.run([exe], env=env, cwd=project, capture_output=True, check=True)
    row.update(exe_sha256=sha(exe), stdout=actual.stdout.decode())
    if actual.stdout != b"32 slots, cursor 3\n":
        raise ValueError("unexpected application output")
    if row["mode"] == "incremental":
        pattern = rb"incremental units=(\d+) hits=(\d+) compiled=(\d+) jobs=(\d+) link=1"
        n, hits, built, used = map(int, re.findall(pattern, output)[0])
        row["cache"] = dict(units=n, hits=hits, compiled=built, jobs=used, link=1)
        if not n or used != jobs or hits + built != n or hits != (n if row["round"] else 0):
            raise ValueError("unexpected cold/warm reuse")
        graph = (project/"target/.jxz-llvm-v1/graph.txt").read_bytes()
        # The second field after K is the tool key. Check all other bytes.
        normalized, keys = re.subn(rb"(?m)^K (\d+) [0-9a-f]{64} ", rb"K \1 TOOL ", graph)
        if keys != n:
            raise ValueError("incomplete unit index")
        row.update(index_sha256=hashlib.sha256(graph).hexdigest(),
                   index_excluding_tools_sha256=hashlib.sha256(normalized).hexdigest())
    if "trace" in row:
        t = row["trace"]
        counts = t["counts"]
        if row["mode"] == "incremental":
            expected = {"AETHC.--emit-units": 1, "AETHC.--version": 1, "CC.--version": 1,
                        "CC.-dumpmachine": 1, "CC.-###": 1, "CC.compile": built, "CC.link": 1}
        else:
            expected = {"AETHC.build": 1}
        t["missing"] = dict(Counter(expected) - counts)
        if row["mode"] == "incremental" and counts["CC.compile"] != built:
            raise ValueError("CC unit compiler count differs from JXZ summary")
        if t["missing"] or any(c["spawn_errno"] or c["status"] for c in t["calls"]):
            raise ValueError("missing or unsuccessful tool launches; inspect trace")


def summary(rows):
    summary = {}
    for mode in ("whole", "incremental"):
        for case in ("cold", "warm"):
            group = [r for r in rows if r["mode"] == mode and r["case"] == case]
            item = dict(n=len(group), wall_median_ns=median(r["wall_ns"] for r in group))
            if "trace" in group[0]:
                traces = [r["trace"] for r in group]
                item.update(calls_total=sum(t["count"] for t in traces),
                            stage_counts_total=sum((t["counts"] for t in traces), Counter()),
                            other_median_ns=median(t["other_ns"] for t in traces),
                            tool_union_median_ns=median(t["tool_union_ns"] for t in traces))
                labels = {label for t in traces for label in t["wall_partition_ns"]}
                item["partition_medians_ns"] = {label: median(t["wall_partition_ns"][label]
                                                           for t in traces) for label in sorted(labels)}
            summary[mode+"_"+case] = item
    return summary


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kit", required=True, type=Path)
    p.add_argument("--work-dir", required=True, type=Path)
    p.add_argument("--verified", type=Path, help="optional examples/verified source directory")
    p.add_argument("--host-cc", default="cc", help="compile the relay only, outside measured builds")
    p.add_argument("--jobs", type=int, choices=range(1, 5), default=2)
    p.add_argument("--repeats", type=int, default=5, help="unchanged rebuilds per arm")
    a = p.parse_args()
    if a.repeats < 1 or os.name != "posix":
        p.error("POSIX and at least one unchanged rebuild required")
    kit = a.kit.resolve(strict=True)
    if not (kit/"jxz-native").is_file() and (kit/"bin/jxz-native").is_file():
        kit /= "bin"
    for name in ("jxz-native", "aethc-native", "aether-cc"):
        if not (kit/name).is_file() or not os.access(kit/name, os.X_OK):
            p.error(f"missing executable {name} in {kit}")
    if not (kit/"stdlib").is_dir():
        p.error("expected an installed SDK containing stdlib")
    a.work_dir.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="jxz-stages-", dir=a.work_dir.resolve()))
    print(out, flush=True)
    inputs = copy_fixture(a.verified or kit/"examples/verified", out/"verified")
    proj = out / "verified/app"
    target = proj/"target"
    temp = out/"tmp"
    temp.mkdir()
    relay, events = setup_relay(out, kit, a.host_cc)
    arms = {"stock": kit, "traced": relay}
    base = dict(os.environ, AETHER_BACKEND="llvm", AETHER_PATH=str(kit/"stdlib"), TMPDIR=str(temp))
    tools = [kit/name for name in ("jxz-native", "aethc-native", "aether-cc", "llvm-select.sh",
                                   "manifest.json") if (kit/name).is_file()]
    tools += [relay/"aethc-native", relay/"aether-cc"]
    images = {str(f): dict(sha256=sha(f), size=f.stat().st_size) for f in tools}
    report = dict(status="running", method=__doc__, script_sha256=sha(Path(__file__)),
                  sources=inputs, tools=images, jobs=a.jobs, repeats=a.repeats, stock=[], traced=[])
    now = lambda: time.clock_gettime_ns(time.CLOCK_MONOTONIC)
    def save():
        (out/"results.tmp").write_text(json.dumps(report, indent=2)+"\n")
        (out/"results.tmp").replace(out/"results.json")

    seen = {}
    try:
        for i in range(a.repeats+1):
            for arm in list(arms)[::(-1 if i%2 else 1)]:
                tools_dir = arms[arm]
                env = dict(base, CC=str(tools_dir/"aether-cc"), AETHC=str(tools_dir/"aethc-native"))
                stash = out / (arm+"-target")
                if i:
                    stash.rename(target)
                for mode in ("whole", "incremental"):
                    argv = [str(kit/"jxz-native"), "build", "--frozen", "--release"]
                    if mode == "incremental":
                        argv += ["--incremental", "--explain", f"--jobs={a.jobs}"]
                    start = now()
                    child = subprocess.Popen(argv, cwd=proj, env=env, stdout=subprocess.PIPE,
                                             stderr=subprocess.PIPE)
                    stdout, stderr = child.communicate()
                    stop = now()
                    row = dict(round=i, order=sum(len(report[k]) for k in arms),
                               case="warm" if i else "cold", mode=mode, argv=argv, pid=child.pid,
                               wall_ns=stop-start, status=child.returncode)
                    report[arm].append(row)
                    (out/f"{i}-{arm}-{mode}.stdout").write_bytes(stdout)
                    (out/f"{i}-{arm}-{mode}.stderr").write_bytes(stderr)
                    if arm == "traced":
                        raw = events.rename(out/f"{i}-{mode}.events")
                        events.mkdir()
                        row["trace"] = timeline(raw, start, stop)
                    if child.returncode:
                        raise RuntimeError(f"{arm} {mode} failed, see stderr")
                    check_build(row, proj, env, stdout, a.jobs)
                    identity = (row["exe_sha256"], row.get("index_excluding_tools_sha256"))
                    if seen.setdefault(mode, identity) != identity:
                        raise ValueError("different executable or non-tool graph content within mode")
                    if seen.setdefault((arm,mode),row.get("index_sha256")) != row.get("index_sha256"):
                        raise ValueError("unit graph changed within arm")
                target.rename(stash)
                save()
        if any(sha(f) != images[str(f)]["sha256"] for f in tools):
            raise ValueError("tool image changed during run")
        report["summary"] = {arm: summary(report[arm]) for arm in arms}
        report["status"] = "passed"
    except BaseException as exc:
        report.update(status="failed", error=str(exc))
        raise
    finally:
        save()
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
