#!/usr/bin/env python3
"""POSIX JXZ probe contract. No compiler, linker or generated image runs.

Use --candidate SDK/jxz-native --work-dir DIR. Supply --control A/jxz-native
for a frozen pre-change JXZ. Otherwise the candidate's own --jobs=1 is the
reference (no historical compatibility claim). A = reference, B = candidate.
Isolated doubles supply one synthetic unit. On macOS the candidate must pair
its sibling driver probes. Linux exercises the serial path only. Deadlines
guard against hangs and never enter the results as performance samples.
"""
import os
import sys
import time

FRONT = b"fixture frontend\n"
PLAN = b";!AETHER-LLVM-1 0\n;!U 1\ndefine i32 @main() { ret i32 0 }\n;!D\n;!Z\n"
CC_PROBES = ("version", "machine")


def payload(role, size):
    # Include embedded NUL and non-UTF-8 octets. Probe hashes cover all bytes.
    pattern = role.encode() + b"\0\xff\n"
    return (pattern * (size // len(pattern) + 1))[:size]


def wait_until(condition, label, timeout=6):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= deadline:
            raise TimeoutError(label)
        time.sleep(.01)


def fake_tool(tool, argv):
    mode, case = os.environ["PAIR_MODE"], os.environ["PAIR_CASE"]
    size = int(os.environ["PAIR_SIZE"])
    if tool == "front":
        role = "front" if argv == ["--version"] else "plan"
    elif argv in (["--version"], ["-dumpmachine"]):
        role = "version" if argv == ["--version"] else "machine"
    elif argv[:1] == ["-###"]:
        role = "dry"
    else:
        role = "compile" if "-c" in argv else "link"

    def mark(what):
        name = role + "." + what
        with open(case+"/events", "ab", buffering=0) as log:
            log.write(f"{name} {os.getpid()} {os.getppid()}\n".encode())
        with open(case+"/"+name, "xb") as f:
            f.write(str(os.getpid()).encode())

    def await_marker(name):
        wait_until(lambda: os.path.exists(case+"/"+name), name, 12)

    def write(data):
        while data:
            data = data[os.write(1, data):]

    mark("start")
    if role == "plan":
        assert argv[:3] == ["build", "-O2", "--emit-units"], argv
        with open(argv[argv.index("-o")+1], "wb") as f:
            f.write(PLAN if mode != "bad-plan" else PLAN[:-5])
    elif role == "front":
        if mode == "front-error":
            os._exit(19)
        write(FRONT)
    elif role == "dry":
        assert argv == ["-###", "-O2", "-Wno-override-module", "-x", "ir", "-c", "-", "-o", "-"]
        os.write(2, b"no plan\n" if mode == "bad-dry" else b'"-cc1" "-emit-obj"\n')
    elif role in CC_PROBES:
        peer = "machine" if role == "version" else "version"
        if mode == "hold":
            await_marker("free."+role)
            mark("released")
            os._exit(0)
        if mode == "guard":
            if role == "version":
                await_marker("allow")
            elif not os.path.exists(case+"/version.end"):
                os._exit(71)
        if mode == "serial-failure" and role == "version":
            os._exit(17)
        if mode.startswith("fail."):
            _, failed, problem = mode.split(".")
            if role != failed:
                mark("parked")
                await_marker("never")
                os._exit(91)
            await_marker(peer+".parked")
            mark(problem)
            if problem == "empty":
                os.write(2, b"stderr only\n")
                os._exit(0)
            if problem == "signal":
                import signal
                os.kill(os.getpid(), signal.SIGTERM)
            if problem == "oversize":
                size = 65537
            if problem == "nonzero":
                write(payload(role, size))
                os._exit(23)
        if mode in ("reverse", "pressure"):
            await_marker(peer+".start")
            if mode == "reverse" and role == "version":
                await_marker("machine.end")
        os.write(2, b"ignored probe diagnostic\n")
        write(payload(role, size))
        if mode == "pressure":
            mark("written")
            await_marker(peer+".written")
        os.close(1)
    else:
        assert "-o" in argv and argv[0] == "-O2", argv
        if role == "compile":
            assert argv[1:5] == ["-Wno-override-module", "-x", "ir", "-c"]
        else:
            assert any(a.endswith("/u001.o") for a in argv)
        path = argv[argv.index("-o")+1]
        with open(case+"/../"+role+".image", "rb") as src, open(path, "wb") as dest:
            dest.write(src.read())
        if role == "link":
            os.chmod(path, 0o700)
    mark("end")
    os._exit(0)


if __name__ == "__main__" and sys.argv[1:2] == ["--fake"]:
    fake_tool(sys.argv[2], sys.argv[3:])

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import signal
import struct
import subprocess
import tempfile


def image(obj):
    # Minimal structural headers for JXZ's image check. Never loaded/executed.
    arch = os.uname().machine
    assert arch in ("aarch64", "arm64", "x86_64"), arch
    arm = arch != "x86_64"
    if sys.platform == "darwin":
        return struct.pack("<16I", 0xfeedfacf, 0x0100000c if arm else 0x01000007,
                           0 if arm else 3, 1 if obj else 2, 1, 24, 0, 0, 0x32, 24, 1, 0, 0, 0, 0, 0)
    assert sys.platform.startswith("linux")
    return struct.pack("<16sHHIQQQIHHHHHH", b"\x7fELF\x02\x01\x01", 1 if obj else 2, 183 if arm else 62,
                       1, 0, 0 if obj else 64, 64 if obj else 0, 0, 64,
                       56, 0 if obj else 1, 64, 1 if obj else 0, 0) + bytes(64)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def key(front, cc, size):
    # Reconstruct the original tools field independently of JXZ and exit order.
    values = ["jxz.llvm.units.2"]
    for path, outputs in ((front, [FRONT]), (cc, [payload(p, size) for p in CC_PROBES])):
        values.extend((str(path), str(path.resolve()), sha(path.read_bytes())))
        values.extend(sha(data) for data in outputs)
    return sha(b"".join(b"+" + os.fsencode(value) + b"\0" for value in values))


def inventory(project):
    target = project / "target"
    paths = [target/name for name in ("pair", ".jxz-outputs")]
    paths += [target/".jxz-llvm-v1"/name for name in ("graph.txt", "u001.o", "u001.stamp")]
    out = {}
    for p in paths:
        if p.exists():
            st = p.stat()
            out[p.name] = (st.st_ino, st.st_mtime_ns, sha(p.read_bytes()))
    return out


def own_child(pid, group):
    try:
        return os.getpgid(pid) == group
    except ProcessLookupError:
        return False


def records(case):
    return [(tag, int(pid), int(ppid)) for tag, pid, ppid in
            (line.split() for line in (case/"events").read_text().splitlines())]


def helper(folder, with_front=True):
    folder.mkdir()
    for name, role in (("aethc-native", "front"), ("aether-cc", "cc")):
        if not with_front and role == "front":
            continue
        path = folder/name
        path.write_text('#!/bin/sh\nexec "$PAIR_PYTHON" -B -S "$PAIR_SCRIPT" --fake '+role+' "$@"\n')
        path.chmod(0o700)
    return folder


def project(path):
    (path/"src").mkdir(parents=True)
    (path/"src/main.aeth").write_text("fn main()->i32 {0}\n")
    (path/"Jxz.toml").write_text('[package]\nname="pair"\nversion="0.0.1"\n')
    return path


class Suite:
    def __init__(self, args):
        self.frozen = args.control is not None
        self.tools = dict(A=(args.control or args.candidate).resolve(strict=True),
                          B=args.candidate.resolve(strict=True))
        args.work_dir.mkdir(parents=True, exist_ok=True)
        root = self.root = Path(tempfile.mkdtemp(prefix="cc-pair-", dir=args.work_dir.resolve()))
        print(root, flush=True)
        self.sdk = helper(root/"sdk Ω")
        self.project = project(root/"app")
        for role in ("compile", "link"):
            (root/(role+".image")).write_bytes(image(role=="compile"))
        self.report = dict(status="running", host=sys.platform, fixture="synthetic tools and images",
                           reference="external control" if self.frozen else "candidate jobs=1",
                           script_sha256=sha(Path(__file__).read_bytes()),
                           binaries={arm:sha(f.read_bytes()) for arm, f in self.tools.items()},
                           cases=[], findings=[], untested=[])
        self.save()

    def save(self):
        (self.root/"report.tmp").write_text(json.dumps(self.report, indent=2)+"\n")
        (self.root/"report.tmp").replace(self.root/"report.json")

    def check(self, label, *, arm="B", mode="plain", expect="hit", project=None,
              sdk=None, cc="sibling", jobs=2, size=31, serial=False, limit=None, first=None):
        if arm == "A" and not self.frozen:
            jobs = 1
        project, sdk = project or self.project, sdk or self.sdk
        front = sdk/"aethc-native"
        driver = sdk/"aether-cc" if cc in ("sibling", None) else cc
        case = self.root/label
        case.mkdir()
        (case/"events").touch()
        before = inventory(project)
        env = dict(PATH=os.defpath, HOME=str(self.root), TMPDIR=str(self.root),
                   AETHC=str(front), AETHER_BACKEND="llvm", PAIR_CASE=str(case),
                   PAIR_PYTHON=sys.executable, PAIR_SCRIPT=str(Path(__file__).resolve()),
                   PAIR_SIZE=str(size), PAIR_MODE=mode)
        if cc is not None:
            env["CC"] = str(driver)
        cmd = [str(self.tools[arm]), "build", "--frozen", "--release", "--incremental",
               "--explain", "--jobs="+str(jobs)]
        if limit is not None:
            cmd = [sys.executable, "-B", "-S", "-c",
                   "import os,resource,sys; resource.setrlimit(resource.RLIMIT_NOFILE,"
                   "(int(sys.argv[1]),resource.getrlimit(resource.RLIMIT_NOFILE)[1]));"
                   "os.execv(sys.argv[2],sys.argv[2:])", str(limit)] + cmd
        row = dict(label=label, arm=arm, mode=mode, jobs=jobs, expect=expect, limit=limit, size=size)
        self.report["cases"].append(row)
        with (case/"stdout").open("wb") as out, (case/"stderr").open("wb") as err:
            proc = subprocess.Popen(cmd, cwd=project, env=env, stdout=out, stderr=err,
                                    stdin=subprocess.DEVNULL, start_new_session=True)
        try:
            if mode == "guard":
                wait_until(lambda: (case/"version.start").exists(), "serial probe entry")
                self.check(label+"-contender", project=project, expect="busy")
                assert not (case/"machine.start").exists()
                (case/"allow").touch()
            if mode == "hold":
                self.lock_case(case, proc, first)
            status = proc.wait(timeout=9)
            raw = records(case)
            events = [e for e, _, _ in raw]
            row.update(status=status, events=events)
            starts = Counter(e.split(".")[0] for e in events if e.endswith(".start"))
            assert all(ppid == proc.pid for e, _, ppid in raw if e.endswith(".start")), label
            assert not any(own_child(pid, proc.pid) for _, pid, _ in raw), (label,"unreaped child")
            stdout, stderr = (case/"stdout").read_bytes(), (case/"stderr").read_bytes()
            after = inventory(project)
            if mode == "hold":
                assert status == -signal.SIGKILL and after == before
            elif expect == "busy":
                assert status > 0 and b"busy" in stderr and not events and after == before
            elif expect == "reject" or (expect == "resource" and status):
                assert status > 0 and after == before and "compile" not in starts and "link" not in starts
                assert all(n == 1 for n in starts.values())
                if mode.startswith("fail."):
                    _, role, problem = mode.split(".")
                    assert role+"."+problem in events and any(e.endswith(".parked") for e in events)
                    assert starts == Counter(["plan","front","version","machine"])
                elif mode == "serial-failure":
                    assert starts == Counter(["plan","front","version"])
                elif mode == "bad-dry":
                    assert starts == Counter(["plan","front","version","machine","dry"])
                    assert b"-###" in stderr
                elif mode == "bad-plan":
                    assert starts == Counter(["plan"])
                elif mode in ("front-error", "no-exec"):
                    assert starts == Counter(["plan","front"])
                if expect == "resource":
                    row["diagnostic"] = stderr.decode(errors="replace").replace(str(self.root), "$RUN")[-240:]
                else:
                    assert b"cannot identify build inputs" in stderr or mode == "bad-plan"
                row["preserved"] = True
            else:
                assert status == 0, (label, status, stderr[-500:])
                match = re.search(rb"incremental units=1 hits=(\d+) compiled=(\d+) jobs=(\d+) link=1", stdout)
                assert match, (label, stdout)
                hits, built, used = map(int, match.groups())
                assert used == jobs and hits+built == 1
                assert hits == int(expect in ("hit", "resource")), (label, stdout)
                expected = ["plan","front","version","machine","dry","link"] + ["compile"]*built
                assert starts == Counter(expected)
                assert all(events.index(tag+".end") < events.index("dry.start") for tag in CC_PROBES)
                assert events.index("front.end") < min(events.index(tag+".start") for tag in CC_PROBES)
                if serial or jobs == 1 or arm == "A":
                    assert events.index("version.end") < events.index("machine.start")
                if mode in ("reverse", "pressure"):
                    assert max(events.index(p+".start") for p in CC_PROBES) < min(events.index(p+".end") for p in CC_PROBES)
                    if mode == "reverse":
                        assert events.index("machine.end") < events.index("version.end")
                cache = project/"target/.jxz-llvm-v1"
                stamp = (cache/"u001.stamp").read_bytes()
                keys = [line.split() for line in (cache/"graph.txt").read_text().splitlines() if line.startswith("K ")]
                want = key(front, driver, size)
                assert len(keys)==1 and keys[0][2]==want, (label, keys, want)
                assert len(stamp)==520 and stamp[:65]==want.encode()+b"\0"
                assert stamp[455:]==sha(stamp[:455]).encode()+b"\0"
                assert len(after)==5 and after["pair"][2]==sha(image(False)) and after["u001.o"][2]==sha(image(True))
                if hits:
                    assert before["u001.o"] == after["u001.o"] and before["u001.stamp"] == after["u001.stamp"]
                    assert {k:v[2] for k,v in before.items()} == {k:v[2] for k,v in after.items()}
                row.update(hits=hits, tool_key=want, graph=after["graph.txt"][2])
            if mode != "hold" and expect != "busy":
                assert not (project/"target/.jxz-build").exists()
                cache = project/"target/.jxz-llvm-v1"
                assert not any(f.name.startswith(".") for f in cache.iterdir())
            row["passed"] = True
            return row
        finally:
            # Only this invocation's own, isolated process group can be stopped.
            if proc.poll() is None or any(own_child(pid, proc.pid) for _, pid, _ in records(case)):
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=3)
            self.save()

    def lock_case(self, case, proc, first):
        for role in CC_PROBES:
            wait_until(lambda: (case/(role+".start")).exists(), "lock barrier")
        self.check(case.name+"-live", expect="busy")
        proc.kill()
        proc.wait(timeout=3)
        self.check(case.name+"-orphan", expect="busy")
        for role in (first, next(x for x in CC_PROBES if x != first)):
            pid = int((case/(role+".start")).read_text())
            assert own_child(pid, proc.pid)
            (case/("free."+role)).touch()
            wait_until(lambda: not own_child(pid, proc.pid), "probe exit")
            assert (case/(role+".released")).is_file()
            if role == first:
                self.check(case.name+"-survivor", expect="busy")

    def contracts(self):
        pair = sys.platform == "darwin"
        ordered = "reverse" if pair else "plain"
        self.check("warm-A-to-B", mode=ordered, serial=not pair)
        self.check("warm-implicit-cc", mode=ordered, cc=None, serial=not pair)
        self.check("warm-B-to-A", arm="A")
        self.check("both-at-limit", mode="pressure" if pair else "plain", size=65536,
                   expect="miss", serial=not pair)
        self.check("exact-limit-B-to-A", arm="A", size=65536)
        self.check("restore", mode=ordered, expect="miss")
        default = project(self.root/"reverse-cold")
        self.check("fresh-B", project=default, mode=ordered, expect="cold")
        self.check("fresh-B-to-A", arm="A", project=default)
        for mode in ("bad-plan", "front-error", "bad-dry"):
            self.check(mode, mode=mode, expect="reject")
        invalid = helper(self.root/"unlaunchable")
        (invalid/"aether-cc").write_text("#!"+str(self.root/"no-such-interpreter")+"\n")
        self.check("first-exec-error", sdk=invalid, mode="no-exec", expect="reject")
        if pair:
            for role in CC_PROBES:
                for problem in ("nonzero", "signal", "empty", "oversize"):
                    mode = "fail."+role+"."+problem
                    self.check(mode, mode=mode, expect="reject")
                self.check("recover-"+role, mode="reverse")
                self.check("kill-release-"+role, mode="hold", expect="killed", first=role)
                self.check("recover-lock-"+role, mode="reverse")
        else:
            self.report["untested"].append("Darwin concurrent path and two-child locks")
        self.check("one-job", jobs=1, mode="guard", serial=True)
        self.check("one-job-failure", jobs=1, mode="serial-failure", expect="reject")
        alias = self.root/"bin"
        alias.symlink_to(self.sdk, target_is_directory=True)
        other = helper(self.root/"other", with_front=False)
        symbolic = helper(self.root/"symlink")
        (symbolic/"aether-cc").rename(symbolic/"driver")
        (symbolic/"aether-cc").symlink_to("driver")
        for kind, sdk, cc in (("explicit-other", self.sdk, other/"aether-cc"),
                              ("explicit-bin", alias, alias/"aether-cc"),
                              ("final-symlink", symbolic, "sibling")):
            separate = project(self.root/(kind+"-app"))
            self.check(kind, project=separate, sdk=sdk, cc=cc, mode="guard", serial=True, expect="cold")
            self.check(kind+"-failure", project=separate, sdk=sdk, cc=cc,
                       mode="serial-failure", expect="reject")
        self.check("final-warm", mode=ordered, serial=not pair)

    def descriptors(self):
        # Constrain only each fresh JXZ process. The fixture runner and other
        # tests must not inherit a lower limit. Never skip an A-success/B-fail.
        for n in (11, 12, 13):
            group = {}
            arms = [("B",1), ("B",2)]
            if self.frozen:
                arms.insert(0, ("A",2))
            for arm, jobs in arms:
                label = f"fd-{n}-{arm}{jobs}"
                group[arm+str(jobs)] = self.check(label, arm=arm, jobs=jobs, limit=n,
                                                 expect="resource")
            control = group.get("A2", group["B1"])
            for name in ("B1", "B2"):
                row = group[name]
                if not control["status"] and row["status"]:
                    row["passed"] = False
                    self.report["findings"].append(dict(case=row["label"],
                        issue="reference succeeds, candidate rejected same warm build",
                        control=control["label"], events=row["events"]))
            self.check(f"restore-fd-{n}", arm="B")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--control", "--baseline", type=Path, help="optional frozen serial JXZ")
    for flag in ("candidate", "work-dir"):
        p.add_argument("--"+flag, type=Path, required=True)
    p.add_argument("--fd-only", action="store_true", help="only seed and compare low descriptor limits")
    args = p.parse_args()
    if not __debug__ or not (sys.platform == "darwin" or sys.platform.startswith("linux")):
        p.error("requires Darwin or Linux and Python assertions enabled")
    suite = Suite(args)
    report = suite.report
    if not suite.frozen:
        report["untested"].append("cache compatibility with a frozen external control")
    report["untested"] += ["real compiler, linker and runtime", "performance",
                           "allocation failure, fcntl restore failure and second exec failure injection"]
    try:
        suite.check("cold-A", arm="A", expect="cold")
        if not args.fd_only:
            suite.contracts()
        else:
            report["untested"].append("functional matrix (--fd-only)")
        suite.descriptors()
        report["status"] = "failed" if report["findings"] else "passed"
    except BaseException as e:
        report.update(status="failed", exception=repr(e))
        raise
    finally:
        report["passed"] = sum(bool(row.get("passed")) for row in report["cases"])
        suite.save()
        print(report["status"], report["passed"], "/", len(report["cases"]), report["findings"])
    return int(report["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
