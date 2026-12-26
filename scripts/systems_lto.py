#!/usr/bin/env python3
"""Build a native C ABI kit and optionally link a C, C++, Rust or Swift program."""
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
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
MAC = sys.platform == "darwin"
LANG = {".c": "c", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".rs": "rust", ".swift": "swift"}
MODES = ("static", "ffi", "thin", "full")


class Incompatible(ValueError):
    """A capability was requested that cannot be used on this toolchain."""


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def tool(value):
    path = shutil.which(str(value))
    if not path:
        raise Incompatible("missing executable " + str(value))
    # Keep the spelling of clang++, ld64.lld and rustup proxies.
    return str(Path(path).absolute())


class Commands:
    def __init__(self, log, tmp):
        self.log, self.tmp = log, tmp
        self.env = dict(os.environ, TMPDIR=str(tmp), PYTHONDONTWRITEBYTECODE="1",
                        CLANG_MODULE_CACHE_PATH=str(tmp / "clang"),
                        SWIFT_MODULE_CACHE_PATH=str(tmp / "swift"))
        self.elapsed = {}

    def __call__(self, *argv, phase="probe", output=None):
        command = list(map(str, argv))
        begin = time.perf_counter_ns()
        with (output.open("wb") if output else open(os.devnull, "wb")) as stream:
            p = subprocess.run(command, cwd=self.tmp, env=self.env, stdin=subprocess.DEVNULL,
                               stdout=stream if output else subprocess.PIPE, stderr=subprocess.PIPE)
        elapsed = time.perf_counter_ns()-begin
        self.elapsed[phase] = self.elapsed.get(phase, 0) + elapsed
        diagnostic = p.stderr.decode(errors="replace")[-4000:]
        with self.log.open("a", encoding="utf-8") as log:
            item = dict(phase=phase, argv=command, cwd=str(self.tmp), ns=elapsed, exit=p.returncode)
            if "MACOSX_DEPLOYMENT_TARGET" in self.env:
                item["deployment_target"] = self.env["MACOSX_DEPLOYMENT_TARGET"]
            if diagnostic:
                item["stderr"] = diagnostic
            print(json.dumps(item, ensure_ascii=False), file=log)
        if p.returncode:
            raise Incompatible(f"{Path(command[0]).name} exited {p.returncode}: {diagnostic[-1500:]}")
        return p.stdout.decode(errors="replace").strip() if p.stdout else ""


def target(ir):
    result = {}
    for key in ("triple", "datalayout"):
        match = re.search(r'^target ' + key + r'\s*=\s*"([^"]+)"', ir, re.M)
        if match:
            result[key] = match[1]
    return result


def check_target(src, dest, *, generated=False):
    """Allow a missing target only for local, freshly emitted native Aether IR."""
    if generated and not src:
        return
    if not src.get("triple") or not src.get("datalayout"):
        raise Incompatible("LLVM input must declare a target triple and data layout")
    a, b = src["triple"], dest["triple"]
    def split(value):
        value = re.sub(r"^aarch64-", "arm64-", value)
        return value.replace("-pc-linux-", "-unknown-linux-").split("-")
    def mac_version(value):
        match = re.fullmatch(r"macosx([0-9.]*)", value)
        if match:
            return tuple(int(s or 0) for s in (match[1].split(".") + ["0", "0"])[:3])
    x, y = split(a), split(b)
    match = x == y
    if len(x) == len(y) == 3 and x[:2] == y[:2] and x[1] == "apple":
        minimum, deployed = mac_version(x[2]), mac_version(y[2])
        match = minimum is not None and deployed is not None and minimum <= deployed
    if not match or src["datalayout"] != dest["datalayout"]:
        raise Incompatible(f"LLVM target or layout mismatch: {src} vs {dest}")


def clang_major(version):
    match = re.search(r"clang version (\d+)\.", version)
    if not match:
        raise Incompatible("a working Clang is required for LLVM emission")
    return int(match[1])


def llvm_dir(run, cc, major, specified):
    roots = [Path(cc).parent]
    if shutil.which("llvm-dis"):
        roots.append(Path(shutil.which("llvm-dis")).parent)
    for key, val in os.environ.items():
        if key.startswith("LLVM_SYS_") and key.endswith("_PREFIX"):
            roots.append(Path(val)/"bin")
    if MAC:
        prefix = Path(os.environ.get("HOMEBREW_PREFIX", "/opt/homebrew" if platform.machine() == "arm64" else "/usr/local"))
        roots.extend([prefix/f"opt/llvm@{major}/bin", prefix/"opt/llvm/bin"])
    else:
        roots.append(Path(f"/usr/lib/llvm-{major}/bin"))
    for root in ([specified.resolve()] if specified else dict.fromkeys(roots)):
        if not all((root / s).is_file() for s in ("llvm-dis", "llvm-bcanalyzer", "llvm-ar")):
            continue
        if re.search(r"LLVM version " + str(major) + r"\.", run(root/"llvm-dis", "--version")):
            return root
    raise Incompatible(f"LLVM {major} tools unavailable. Set --llvm-bin to a matching tool directory")


def bitcode(run, tools, path, dest, major):
    """Read the producer before linking. Do not silently retarget foreign IR."""
    desc = run.tmp/"module.dump"
    run(tools/"llvm-bcanalyzer", "-dump", path, output=desc, phase="inspect")
    producer, thin = None, False
    with desc.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if producer is None and "<STRING " in line:
                m = re.search(r"record string = '([^']+)'", line)
                if m:
                    producer = m[1]
            if "<GLOBALVAL_SUMMARY_BLOCK " in line:
                thin = True
    version = re.match(r"LLVM(\d+)\.", producer or "")
    apple = re.match(r"APPLE_\d+_(\d+)\.", producer or "")
    writer = int(version[1]) if version else int(apple[1])//100 if apple else None
    if writer != major:
        raise Incompatible(f"{path.name}: bitcode producer {producer!r} incompatible with LLVM {major}")
    text = run.tmp/"module.ll"
    run(tools/"llvm-dis", path, "-o", text, phase="inspect")
    with text.open(encoding="utf-8", errors="replace") as f:
        meta = target(f.read(65536))
    check_target(meta, dest)
    return dict(meta, producer=producer, llvm_major=writer, thin_summary=thin, sha256=digest(path))


# Only lower opt-in, exactly typed declarations in freshly emitted Aether IR.
# Ordinary multiply/add expressions keep the two source rounding operations.
HOOKS = {
    "aether_lto_fma32": ("float", ["float"] * 3, "llvm.fma.f32"),
    "aether_lto_fma64": ("double", ["double"] * 3, "llvm.fma.f64"),
    "aether_lto_bswap32": ("i32", ["i32"], "llvm.bswap.i32"),
    "aether_lto_bswap64": ("i64", ["i64"], "llvm.bswap.i64"),
    "aether_lto_prefetch_read": ("void", ["ptr"], "llvm.prefetch.p0"),
}


def prepare(ir, cpu_ir, dest, intrinsics):
    check_target(target(ir), dest, generated=True)
    ir = re.sub(r'^target (?:triple|datalayout) = .*\n', "", ir, flags=re.M)
    cpu = re.search(r'^attributes #\d+ = .*?"target-cpu"="[^"]+".*$', cpu_ir, re.M)
    attrs = re.findall(r'"target-(?:cpu|features)"="[^"]+"', cpu[0]) if cpu else []
    if attrs:
        ir = re.sub(r"^(define [^\n]+\)) \{$", lambda m: m[1]+" "+" ".join(attrs)+" {", ir, flags=re.M)
    applied = []
    if intrinsics:
        for name, (result, args, builtin) in HOOKS.items():
            if "@" + name + "(" not in ir:
                continue
            pattern = r"^declare " + result + " @" + name + r"\(\s*" + r"\s*,\s*".join(args) + r"\s*\)$"
            if not re.search(pattern, ir, re.M):
                raise ValueError("unexpected intrinsic declaration: " + name)
            formal = ", ".join(f"{ty} %p{i}" for i, ty in enumerate(args))
            types, actual = ", ".join(args), formal
            if result == "void":
                types += ", i32 immarg, i32 immarg, i32 immarg"
                actual += ", i32 0, i32 3, i32 1"
                body = f"call void @{builtin}({actual})\n ret void"
            else:
                body = f"%v = call {result} @{builtin}({actual})\n ret {result} %v"
            wrapper = (f"declare {result} @{builtin}({types})\n"
                       f"define internal {result} @{name}({formal}) alwaysinline {{\n {body}\n}}")
            ir = re.sub(pattern, lambda m: wrapper, ir, flags=re.M)
            applied.append(name)
    return "".join(f'target {key} = "{value}"\n' for key, value in dest.items()) + ir, attrs, applied


def bindings(out, name, header):
    inc = out/"include"
    inc.mkdir()
    shutil.copyfile(header, inc/header.name)
    (inc/"module.modulemap").write_text(f'module {name} {{\n  header "{header.name}"\n  export *\n}}\n')
    config = out/"lib/cmake"/name
    config.mkdir(parents=True)
    (config/f"{name}Config.cmake").write_text(f"""if(NOT TARGET {name}::{name})
  add_library({name}::{name} STATIC IMPORTED)
  set_target_properties({name}::{name} PROPERTIES
    IMPORTED_LOCATION "${{CMAKE_CURRENT_LIST_DIR}}/../../lib{name}.a"
    INTERFACE_INCLUDE_DIRECTORIES "${{CMAKE_CURRENT_LIST_DIR}}/../../../include")
endif()
""")


def configure(a, run, out):
    cc = tool(a.cc)
    compiler = tool(a.compiler)
    language = a.lang
    version = run(cc, "--version").splitlines()[0]
    major = clang_major(version)
    result = dict(compiler=run(compiler, "--version"), cc=version, llvm_major=major,
                  language=language, requested=a.mode, name=a.name, cpu=a.cpu)
    rust = language == "rust"
    ir_cc = cc
    if rust:
        rustc = tool(a.rustc)
        rust_ver = run(rustc, "-vV")
        result.update(rustc=rust_ver.splitlines()[0], rust_llvm=int(re.search(r"LLVM version: (\d+)", rust_ver)[1]))
    if language == "swift":
        result["swift"] = run(tool(a.swiftc), "-version").splitlines()[0]
    opts = []
    if MAC:
        sdk = run("xcrun", "--show-sdk-path")
        opts = ["-isysroot", sdk]
    if a.mode in ("thin", "full") or a.import_bc:
        try:
            wanted = result.get("rust_llvm", major)
            tools = llvm_dir(run, cc, wanted, a.llvm_bin)
            if wanted != major:
                selected = tool(tools/"clang")
                new_ver = run(selected, "--version").splitlines()[0]
                if clang_major(new_ver) != wanted:
                    raise Incompatible("mismatched LLVM frontend")
                ir_cc = selected
                result.update(llvm_major=wanted, ir_cc=new_ver)
            result["llvm_bin"] = str(tools)
        except Incompatible as error:
            result["fallback"] = str(error)
    cpu_flags = []
    if a.cpu == "native":
        cpu_flags = ["-mcpu=native" if platform.machine() in ("arm64", "aarch64") else "-march=native"]
    probe = run.tmp/"target.c"
    probe.write_text("int aether_cpu_probe(int x) { return x + 1; }\n")
    cpu_ir = run(ir_cc, *opts, *cpu_flags, "-O3", "-S", "-emit-llvm", probe, "-o", "-")
    dest = target(cpu_ir)
    if len(dest) != 2:
        raise ValueError("missing native Clang target metadata")
    if MAC:
        minimum = re.search(r"macosx([0-9.]+)$", dest["triple"])
        if minimum:
            run.env["MACOSX_DEPLOYMENT_TARGET"] = minimum[1]
    if rust:
        probe = run.tmp/"target.rs"
        probe.write_text('#![no_std]\n#[no_mangle] pub extern "C" fn aether_probe(x:u32)->u32 {x.wrapping_add(1)}\n')
        cpu_ir = run(a.rustc, "-O", "--crate-type=lib", "--emit=llvm-ir", probe,
                     *(["-C", "target-cpu=native"] if cpu_flags else []), "-o", "-")
        check_target(target(cpu_ir), dest)
    result.update(target=dest, clang=cc, emitter=ir_cc, cpu_flags=cpu_flags)
    raw = run.tmp/"source.ll"
    run(compiler, "build", a.source, "--sysroot", a.sysroot, "--backend", "llvm", "-O0",
        *(v for item in a.include for v in ["-I", item]), "--emit-llvm", "-o", raw, phase="aether")
    ir, attrs, hooks = prepare(raw.read_text(), cpu_ir, dest, a.intrinsics)
    result.update(cpu_attributes=attrs, intrinsics=hooks)
    ll = out/"bitcode"/(a.name+".ll")
    ll.write_text(ir)
    return result, [ir_cc, *opts, *cpu_flags, "-O3", "-fPIC", "-x", "ir"], ll


def lld(run, state, selected):
    major = state["llvm_major"]
    kind = "ld64.lld" if MAC else "ld.lld"
    tools = Path(state["llvm_bin"])
    candidates = [tools/kind, tools.parents[1]/f"lld@{major}/bin"/kind, kind]
    for path in ([selected] if selected else candidates):
        if shutil.which(str(path)):
            binary = tool(path)
            version = run(binary, "--version")
            if re.search(r"LLD " + str(major) + r"\.", version, re.I):
                state["lld"] = version.splitlines()[0]
                return binary
    raise Incompatible(f"missing matching {kind} for LLVM {major}")


def product(out, name, mode):
    suffix = {"ffi": ".dylib" if MAC else ".so", "static": ".a",
              "thin": "_thin.a", "full": "_full.a"}[mode]
    return out/"lib"/("lib"+name+suffix)


def link_host(a, run, out, state, mode, host, binary, phase="host", probe=None):
    """Use the host language's own driver and runtime. Also used for relinks."""
    lang = state["language"]
    lto = mode in ("thin", "full")
    archive = probe or product(out, a.name, mode)
    flags_host = [] if probe else a.host_arg
    cc = state["clang"]
    flags = ["-dead_strip" if MAC else "--gc-sections"]
    if mode == "ffi":
        flags += ["-rpath", "@loader_path/../lib" if MAC else "$ORIGIN/../lib"]
    if mode == "thin" and a.cache:
        a.cache.mkdir(exist_ok=True, parents=True)
        flags += ["-cache_path_lto", a.cache] if MAC else ["--thinlto-cache-dir="+str(a.cache)]
    link = [v for arg in flags for v in ("-Xlinker", str(arg))]
    if lang == "rust":
        args = [a.rustc, "--edition=2021", "-C", "opt-level=3", "-C", "codegen-units=1"]
        if a.cpu == "native":
            args += ["-C", "target-cpu=native"]
        if lto:
            linker = state["linker"]
            args += ["-C", "linker-plugin-lto", "-C", "lto="+("thin" if mode == "thin" else "fat")]
            if MAC:
                driver = run.tmp/"aether-rust-link"
                shutil.copyfile(Path(__file__).with_name("systems_lto_ld.py"), driver)
                driver.chmod(0o700)
                run.env.update(AETHER_LTO_CC=cc, AETHER_LTO_LINKER=linker)
                args += ["-C", "linker="+str(driver)]
            else:
                args += ["-C", "linker="+cc, "-C", "link-arg=-fuse-ld="+linker]
        args += ["-C", "link-arg="+str(archive)]
        for arg in link:
            args += ["-C", "link-arg="+arg]
        run(*args, host, *flags_host, "-o", binary, phase=phase)
    elif lang == "swift":
        args = [a.swiftc, "-O", "-I", run.tmp if probe else out/"include", "-module-cache-path", run.tmp/"swift"]
        if lto:
            args += ["-lto=llvm-"+mode]
        run(*args, host, archive, *link, *flags_host, "-o", binary, phase=phase)
    else:
        driver = tool(a.cxx) if lang == "cpp" else cc
        args = [driver, "-O3", *state["cpu_flags"], "-I", out/"include"]
        if lto:
            args.append("-flto="+mode)
            if state.get("linker"):
                args += ["-fuse-ld="+state["linker"]]
        run(*args, host, archive, *link, *flags_host, "-o", binary, phase=phase)


def probe_link(a, run, out, state, mode):
    """Exercise the requested linker even for an archive-only build."""
    if a.lang == "rust" or (not MAC and a.lang in ("c", "cpp")):
        state["linker"] = lld(run, state, a.linker)
    elif a.linker:
        if a.lang == "swift":
            raise Incompatible("Swift LTO uses the linker selected by swiftc")
        state["linker"] = tool(a.linker)
    if a.lang == "cpp":
        compiler = run(a.cxx, "--version")
        if clang_major(compiler) != state["llvm_major"]:
            raise Incompatible("C++ and Aether LLVM versions differ")
    if a.lang == "swift":
        version = re.search(r"clang-(\d+)\.", state["swift"])
        if version and int(version[1])//100 != state["llvm_major"]:
            raise Incompatible("Swift and Aether LLVM versions differ")
    if a.host:
        # The real native executable is the final capability check.
        return
    # Use the requested language's actual frontend on an archive-only build.
    # No code from the user's library or host is executed by this tool.
    probe = run.tmp/"probe.o"
    run(state["emitter"], "-O3", "-flto="+mode, "-c", run.tmp/"target.c", "-o", probe)
    suffix, program = {
        "c": ("c", "extern int aether_cpu_probe(int); int main(void){return aether_cpu_probe(-1);}"),
        "cpp": ("cpp", 'extern "C" int aether_cpu_probe(int); int main(){return aether_cpu_probe(-1);}'),
        "rust": ("rs", 'extern "C" {fn aether_cpu_probe(x:i32)->i32;} fn main(){assert_eq!(unsafe{aether_cpu_probe(-1)},0);}'),
        "swift": ("swift", "import AetherProbe\nprecondition(aether_cpu_probe(-1)==0)"),
    }[a.lang]
    if a.lang == "swift":
        (run.tmp/"AetherProbe.h").write_text("int aether_cpu_probe(int);\n")
        (run.tmp/"module.modulemap").write_text('module AetherProbe { header "AetherProbe.h" export * }\n')
    path = run.tmp/("client."+suffix)
    path.write_text(program+"\n")
    link_host(a, run, out, state, mode, path, run.tmp/"link-probe", "probe", probe)


def build(a, run, out):
    for subdir in ("lib", "bitcode", "bin"):
        (out/subdir).mkdir()
    bindings(out, a.name, a.header)
    state, clang, ll = configure(a, run, out)
    mode = a.mode
    objects = [run.tmp/"aether.o"]
    run(*clang, "-c", ll, "-o", objects[0], phase="native")
    modules = [ll]
    state["imports"] = []
    for i, path in enumerate(a.import_bc):
        obj = run.tmp/f"input{i}.o"
        try:
            if "llvm_bin" not in state:
                raise Incompatible(state["fallback"])
            data = bitcode(run, Path(state["llvm_bin"]), path, state["target"], state["llvm_major"])
            run(*clang, "-c", path, "-o", obj, phase="native")
            modules.append(path)
        except Incompatible as error:
            if not a.import_object:
                raise ValueError(str(error) + ". Supply a matching native --import-object for each input")
            native = a.import_object[i]
            info = run("file", "-b", native)
            arch = platform.machine()
            kind = "Mach-O" in info and "object" in info if MAC else "ELF" in info and "relocatable" in info
            if not kind or not any(t in info for t in
                    (("arm64","aarch64") if arch in ("arm64","aarch64") else ("x86_64","x86-64"))):
                raise ValueError("incompatible native fallback " + info)
            shutil.copyfile(native, obj)
            state["fallback"] = str(error)
            data = dict(fallback=str(error), native_sha256=digest(obj))
        state["imports"].append(data)
        objects.append(obj)
    archive = product(out, a.name, "static")
    run("ar", "rcs", archive, *objects, phase="native")
    if mode == "ffi":
        image = product(out, a.name, mode)
        shared = (["-dynamiclib", "-Wl,-install_name,@rpath/"+image.name] if MAC else
                  ["-shared", "-Wl,-soname,"+image.name, "-lm"])
        run(state["clang"], *objects, *shared, "-o", image, phase="shared")
    host = out/"bin/host"
    if mode in ("thin", "full"):
        try:
            if state.get("fallback"):
                raise Incompatible(state["fallback"])
            tools = Path(state["llvm_bin"])
            probe_link(a, run, out, state, mode)
            bits = []
            metadata = []
            for i, src in enumerate(modules):
                bc = out/"bitcode"/((a.name if i == 0 else f"input{i-1}") + ".bc")
                run(*clang, "-flto="+mode, "-c", src, "-o", bc, phase="bitcode")
                data = bitcode(run, tools, bc, state["target"], state["llvm_major"])
                if data["thin_summary"] != (mode == "thin"):
                    raise Incompatible("unexpected LLVM summary kind")
                metadata.append(data)
                bits.append(bc)
            state["bitcode"] = metadata
            run(tools/"llvm-ar", "rcs", product(out, a.name, mode), *bits, phase="bitcode")
            if a.host:
                link_host(a, run, out, state, mode, a.host, host)
        except Incompatible as error:
            if a.require_lto:
                raise
            state["fallback"] = str(error)
            product(out, a.name, mode).unlink(missing_ok=True)
            for path in (out/"bitcode").glob("*.bc"):
                path.unlink()
            state.pop("bitcode", None)
            mode = "static"
    if a.host and mode in ("ffi", "static"):
        link_host(a, run, out, state, mode, a.host, host)
    state.update(mode=mode, archive=str(product(out, a.name, mode).relative_to(out)),
                 phase_ns=dict(run.elapsed), source_sha256=digest(a.source), header_sha256=digest(a.header))
    state["files"] = {str(f.relative_to(out)): dict(bytes=f.stat().st_size, sha256=digest(f))
                      for f in sorted(out.rglob("*")) if f.is_file() and f != run.log}
    return state


def publish(a):
    dst = a.out
    if os.path.lexists(dst):
        raise ValueError("use a new --out directory")
    dst.parent.mkdir(parents=True, exist_ok=True)
    start = time.perf_counter_ns()
    with tempfile.TemporaryDirectory(prefix=".aether-lto-", dir=dst.parent) as tmp:
        stage = Path(tmp)/"kit"
        stage.mkdir()
        run = Commands(stage/"commands.jsonl", Path(tmp))
        state = build(a, run, stage)
        state["build_ns"] = time.perf_counter_ns()-start
        (stage/"build.json").write_text(json.dumps(state, sort_keys=True, indent=2)+"\n")
        stage.rename(dst)
    return state


def parse(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path, help="Aether library entry with #![no_main] and unmangled C ABI functions")
    p.add_argument("--name", required=True, help="C module and library name")
    p.add_argument("--header", type=Path, required=True, help="self-contained C ABI header")
    p.add_argument("--out", type=Path, required=True, help="new kit directory")
    p.add_argument("--host", type=Path, help="optional host program with a native entry point")
    p.add_argument("--lang", choices=sorted(set(LANG.values())), help="host language for an archive-only build")
    p.add_argument("--host-arg", action="append", default=[], help="extra host driver option, repeat as needed")
    p.add_argument("--mode", choices=MODES, default="thin")
    p.add_argument("--require-lto", action="store_true", help="fail instead of falling back to static linkage")
    p.add_argument("--import-bc", type=Path, action="append", default=[], help="additional LLVM module")
    p.add_argument("--import-object", type=Path, action="append", default=[], help="native fallback per --import-bc")
    p.add_argument("--compiler", default=os.environ.get("AETHC","aethc-native"))
    p.add_argument("--sysroot", type=Path, default=ROOT)
    p.add_argument("-I", dest="include", action="append", type=Path, default=[])
    p.add_argument("--cc", default=os.environ.get("CC","clang"))
    p.add_argument("--cxx", default=os.environ.get("CXX","clang++"))
    p.add_argument("--rustc", default="rustc")
    p.add_argument("--swiftc", default="swiftc")
    p.add_argument("--linker", help="override the LTO linker path")
    p.add_argument("--llvm-bin", type=Path, help="directory of matching LLVM tools")
    p.add_argument("--cache", type=Path, help="private ThinLTO cache for repeated host links")
    p.add_argument("--cpu", choices=("baseline", "native"), default="baseline")
    p.add_argument("--intrinsics", action="store_true", help="lower explicit aether_lto_* hooks")
    a = p.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", a.name) or not re.fullmatch(r"[\w.-]+\.h", a.header.name):
        p.error("use a C identifier and a plain .h file name")
    if a.import_object and len(a.import_bc) != len(a.import_object):
        p.error("supply one --import-object for each --import-bc")
    if a.require_lto and a.mode not in ("thin", "full"):
        p.error("--require-lto needs --mode thin or full")
    if a.host:
        inferred = LANG.get(a.host.suffix)
        if not inferred or (a.lang and a.lang != inferred):
            p.error("use a .c, .cc, .cpp, .cxx, .rs or .swift host matching --lang")
        a.lang = inferred
    a.lang = a.lang or "c"
    for field in ("source", "header", "sysroot", "host", "llvm_bin", "cache"):
        path = getattr(a, field)
        if path:
            setattr(a, field, path.resolve())
    for field in ("include", "import_bc", "import_object"):
        setattr(a, field, [f.resolve(strict=True) for f in getattr(a, field)])
    for field in ("compiler", "cc", "rustc", "swiftc", "cxx", "linker"):
        item = getattr(a, field)
        if item and os.sep in item:
            setattr(a, field, str(Path(item).absolute()))
    a.out = a.out.absolute()
    return a


if __name__ == "__main__":
    try:
        config = parse()
        info = publish(config)
        print(json.dumps(dict(out=str(config.out), mode=info["mode"], requested=info["requested"],
                              fallback=info.get("fallback"), archive=info["archive"])))
    except (ValueError, OSError) as error:
        sys.exit("systems_lto: " + str(error))
