"""Native ARM64 and optional diskless Linux checks for AC1 ISA and vector IR."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys

from x86 import ROOT, TESTS, ADD, SUB, MUL, XOR, DAG, fixtures, programs


def extra():
    for kind in range(6):
        d = DAG("accumulate"+str(kind))
        product = d.emit(MUL, d.x, d.y)
        more = (d.x, d.y, d.k(0xdeadbeef), d.emit(XOR, d.x, d.y), product, d.k(11))[kind]
        d.emit(ADD, *( (more, product) if kind % 2 else (product, more) ))
        yield d
    d = DAG("mla_spills")
    terms = [d.emit(ADD, d.x, d.k(53 * i)) for i in range(30)]
    acc = d.y
    for i in range(0, 30, 2):
        acc = d.emit(ADD, d.emit(MUL, terms[i], terms[i+1]), acc)
    yield d


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", default=os.environ.get("AETHC", "aethc-native"))
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--clang", default=os.environ.get("CC", "clang"))
    parser.add_argument("--opt", default="opt")
    parser.add_argument("--objdump", default="llvm-objdump")
    parser.add_argument("--assets", type=Path, help="existing arm64 Linux guest assets")
    parser.add_argument("--zig", default="zig")
    a = parser.parse_args()
    if not __debug__:
        parser.error("run without Python -O")
    work = a.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=False)
    commands = []
    env = dict(os.environ, TMPDIR=str(work), PYTHONDONTWRITEBYTECODE="1")

    def run(*xs):
        cmd = list(map(str, xs))
        proc = subprocess.run(cmd, capture_output=True, text=True, cwd=work, env=env, timeout=360)
        commands.append(dict(argv=cmd, status=proc.returncode, err=proc.stderr))
        (work/"commands.json").write_text(json.dumps(commands, indent=2)+"\n")
        if proc.returncode:
            raise RuntimeError(str(cmd)+"\n"+proc.stdout[-512:]+"\n"+proc.stderr[-1200:])
        return proc.stdout

    compiler = Path(shutil.which(a.compiler) or a.compiler).resolve(strict=True)
    programs_all = [*programs(), *extra()]
    fixtures(work, programs_all, arm=True)
    # The WinARM64 subset is leaf-only, so pressure-heavy functions are rejected.
    leaf = work/"leaf"
    leaf.mkdir()
    fixtures(leaf, programs_all[:11], arm=True)
    receipt = {"programs":len(programs_all), "compiler":str(compiler),
               "clang":run(a.clang, "--version").splitlines()[0], "objects":{}, "runs":{}}
    triples = ("","arm64-apple-macosx12","aarch64-linux-musl","aarch64-pc-windows-msvc")
    for backend in ("llvm", "c"):
        gen = work/("arm-generator-"+backend)
        run(compiler, "build", TESTS/"arm_driver.aeth", "--sysroot", ROOT, "-I", ROOT/"tools/composite",
            "--backend", backend, "-O2", "-o", gen)
        for i, system in enumerate(("vector", "darwin", "linux", "windows")):
            output = work/(system+"-"+backend+(".s" if i else ".ll"))
            run(gen, "leaf/jobs.bin" if i == 3 else "jobs.bin", output, i)
            if backend == "c":
                assert output.read_bytes() == (work/(system+"-llvm"+output.suffix)).read_bytes()
                continue
            src = output.read_text()
            if i == 0:
                assert not re.search(r"\b(?:nsw|nuw|fast|contract|inbounds|noalias)\b", src)
                run(a.opt, "-verify-each", "-passes=default<O3>", output, "-o", "opt.bc")
                continue
            assert not re.search(r"\b(?:[vdsq](?:8|9|1[0-5])|[xw]18|(?:fmla|fmadd))\b", src)
            if i != 3:
                assert "mla " in src and "ldr q" in src and "sub sp" in src
            else:
                assert "sub sp" not in src
            obj = work/(system+".o")
            run(a.clang, "-target", triples[i], "-c", output, "-o", obj)
            dis = run(a.objdump, "-d", obj)
            assert "ret" in dis and not re.search(r"\b(?:fmla|fmadd)\b", dis)
            (work/(system+".asm")).write_text(dis)
            receipt["objects"][system] = hashlib.sha256(obj.read_bytes()).hexdigest()

    def correlate(raw, name):
        data = json.loads(raw)
        assert data["programs"] == len(programs_all) and data["calls"] == 1352*len(programs_all)
        assert data["elements"] == 41012*len(programs_all) and data["nan_pairs"] > 0
        receipt["runs"][name] = data
        print(name, data, flush=True)

    flags = ["-std=c11", "-O2", "-UNDEBUG", "-Wall", "-Wextra", "-Werror", "-ffp-contract=off",
             "-fno-fast-math", "-fno-vectorize", "-fno-slp-vectorize", "-I", work, TESTS/"arm_client.c"]
    arch = platform.machine().lower()
    host = {"Darwin":1, "Linux":2}.get(platform.system()) if arch in ("aarch64","arm64") else None
    if host:
        obj = ("darwin" if host == 1 else "linux")+".o"
        run(a.clang, "-O3", "-c", "-x", "ir", "opt.bc", "-o", "native-ir.o")
        run(a.clang, *flags, obj, "native-ir.o", "-o", "native-test")
        correlate(run(work/"native-test"), "native")
    if a.assets:
        sys.path.insert(0, str(ROOT/"tests/engineering04"))
        from linux_guest import boot
        run(a.clang, "-target", triples[2], "-O3", "-c", "-x", "ir", "opt.bc", "-o", "guest-ir.o")
        run(a.zig, "cc", "-target", triples[2], "-static", *flags, "linux.o", "guest-ir.o", "-o", "guest-test")
        script = (ROOT/"tests/engineering04/linux_init.sh").read_text().split("mount -t sysfs")[0]
        script += "mount -t sysfs sysfs /sys\n/bin/isa-test\necho AETHER-LINUX-PASS\n"
        guest = boot("arm64", a.assets.resolve(), work, {"bin/isa-test":work/"guest-test"}, script.encode(), 240)
        receipt["guest"] = guest
        correlate(next(x for x in guest["console"] if x.startswith('{"programs"')), "linux-tcg")
    (work/"checked.json").write_text(json.dumps(receipt, indent=2)+"\n")
    print("Objects", list(receipt["objects"]), "runs", list(receipt["runs"]))


if __name__ == "__main__":
    main()
