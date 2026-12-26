"""Stage reviewed Homebrew runtimes privately with verifiable relative links."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

TOOLS = ("clang", "opt", "llvm-as", "llvm-dis", "llvm-bcanalyzer", "llc", "llvm-link", "llvm-ar", "llvm-profdata",
         "llvm-mca", "llvm-objdump", "llvm-readobj", "llvm-size", "llvm-nm", "llvm-cov")
LINKERS = ("ld64.lld", "ld.lld", "lld-link", "wasm-ld")


def dependencies(image):
    lines = subprocess.check_output(["otool", "-L", image], text=True).splitlines()[1:]
    # A dylib's own LC_ID_DYLIB is not an imported library.
    if image.suffix in {".so", ".dylib"}:
        lines = lines[1:]
    return [line.strip().rsplit(" (compatibility version ", 1)[0] for line in lines
            if not line.strip().startswith(("/usr/lib/", "/System/Library/"))]


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def relocate_compiler_rt(image):
    """Set the install name in every slice of a private compiler-rt copy.

    On Darwin Clang adds its current resource directory as LC_RPATH. An
    absolute LC_ID_DYLIB instead records the original build prefix forever.
    """
    target = "@rpath/" + image.name
    image.chmod(0o755)
    subprocess.run(["install_name_tool", "-id", target, image], check=True)
    subprocess.run(["codesign", "--force", "--sign", "-", "--timestamp=none", image], check=True)
    subprocess.run(["codesign", "--verify", "--strict", "--all-architectures", image], check=True)
    lines = subprocess.check_output(["otool", "-arch", "all", "-D", image], text=True).splitlines()
    names = [s.strip() for s in lines if s.strip() and not s.endswith(":")]
    if not names or any(name != target for name in names):
        raise ValueError(f"compiler-rt relocation failed for {image.name}: {names}")


def stage_driver(stage, prefix, lld, version):
    """Include builtins and tool drivers, without a second copy of libLLVM."""
    kit = stage/"llvm"
    (kit/"bin").mkdir(parents=True)
    roots = []
    if lld:
        actual = subprocess.check_output([lld/"bin/ld64.lld", "--version"], text=True)
        if version not in actual.split():
            raise ValueError(f"mismatched LLD for LLVM {version}: {actual}")
    for name in TOOLS + (LINKERS if lld else ()):
        dest = kit/"bin"/name
        shutil.copyfile((lld if name in LINKERS else prefix)/"bin"/name, dest)
        dest.chmod(0o755)
        roots.append(dest)
    resources = Path("lib/clang") / version.split(".")[0]
    shutil.copytree(prefix/resources/"include", kit/resources/"include")
    # Clang asks Apple's linker for this exact driver-relative path, even
    # when compiling ordinary (non-LTO) host programs.
    lto = kit/"lib/libLTO.dylib"
    shutil.copyfile(prefix/"lib/libLTO.dylib", lto)
    lto.chmod(0o755)
    roots.append(lto)
    # Plain programs, instrumentation and the sanitizers used by bootstrap.
    rt = resources/"lib/darwin"
    (kit/rt).mkdir(parents=True)
    for lib in ("osx.a", "profile_osx.a", "asan_osx_dynamic.dylib", "ubsan_osx_dynamic.dylib"):
        item = rt/("libclang_rt." + lib)
        shutil.copy2(prefix/item, kit/item)
        if item.suffix == ".dylib":
            relocate_compiler_rt(kit/item)
    return roots


def bundle_macos_runtime(stage, vulkan, *, prefix=None, lld=None, version=None, driver=False):
    # Match both the old unversioned install name and the versioned 23.1
    # install name. Resolve @rpath only inside the chosen, reviewed SDK.
    libraries = {"libzstd.1.dylib": "LICENSE"}
    required = set(libraries)
    roots = [stage/"aethc"]
    if vulkan:
        libraries["libMoltenVK.dylib"] = "LICENSE"
        required.add("libMoltenVK.dylib")
        roots.append(stage/"runtime/device/vulkan.so")
    private = stage/"lib"
    legal = private/"licenses"
    legal.mkdir(parents=True)
    records = {}
    known = {}
    if driver:
        roots.extend(stage_driver(stage, prefix, lld, version))
    if prefix:
        # The library in use is what the selected llvm-config reports.
        expected_llvm = (prefix/"lib/libLLVM.dylib").resolve(strict=True)
        libraries[expected_llvm.name] = "LICENSE.TXT"
        if driver:
            for f in (prefix/"lib").glob("libclang-cpp*.dylib"):
                libraries[f.name] = "LICENSE.TXT"
            if lld:
                for f in (lld/"lib").glob("liblld*.dylib"):
                    libraries[f.name] = "LICENSE.TXT"
    libraries["libLLVM.dylib"] = "LICENSE.TXT"

    def relocate(image, original=None):
        options = []
        if original or image.name == "libLTO.dylib":
            options += ["-id", "@rpath/" + image.name]
        expected = []
        for ref in dependencies(image):
            location = Path(ref)
            name = location.name
            if ref == "@rpath/" + name and driver:
                base = lld if name.startswith("liblld") else prefix
                if base:
                    location = base/"lib"/name
            if re.fullmatch(r"libz3\.[0-9]+\.[0-9]+\.dylib", name):
                libraries[name] = "LICENSE.txt"
            if not location.is_absolute() or name not in libraries:
                raise ValueError(f"unreviewed dependency of {image.name}: {ref}")
            source = location.resolve(strict=True)
            if name.startswith("libLLVM") and prefix and source != expected_llvm:
                raise ValueError("mixed LLVM installations in driver and seed")
            if source not in known:
                known[source] = name
                if name in records:
                    raise ValueError(f"multiple sources for {name}")
                dest = private/name
                notice = source.parents[1]/libraries[name]
                shutil.copyfile(notice, legal/(name + ".LICENSE"))
                shutil.copyfile(source, dest)
                dest.chmod(0o755)
                records[name] = {"version": source.parents[1].name, "source_sha256": sha(source)}
                relocate(dest, source)
            dest = private/known[source]
            target = "@loader_path/" + os.path.relpath(dest, image.parent)
            options += ["-change", ref, target]
            expected.append(target)
        if not options:
            raise ValueError(f"expected a dynamic dependency of {image.name}")
        subprocess.run(["install_name_tool", *options, image], check=True)
        subprocess.run(["codesign", "--force", "--sign", "-", "--timestamp=none", image], check=True)
        subprocess.run(["codesign", "--verify", "--strict", image], check=True)
        if dependencies(image) != expected:
            raise ValueError(f"relocation failed for {image.name}")
        if original:
            records[image.name]["installed_sha256"] = sha(image)

    for image in roots:
        relocate(image)
    if not required <= records.keys() or sum(n.startswith("libLLVM") for n in records) != 1:
        raise ValueError(f"unexpected macOS runtime closure: {sorted(records)}")
    if driver:
        actual = subprocess.check_output([stage/"llvm/bin/clang", "-dumpversion"], text=True).strip()
        if actual != version:
            raise ValueError(f"relocated Clang reports {actual}, expected {version}")
    (legal/"macos-runtime.json").write_text(json.dumps(records, sort_keys=True, indent=2) + "\n")
