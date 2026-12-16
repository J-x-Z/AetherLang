"""Stage the linked Homebrew runtimes privately, with verifiable relative links."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess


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


def bundle_macos_runtime(stage, vulkan):
    # Only copy this known closure. A changed SDK must be reviewed before sealing.
    libraries = {"libLLVM.dylib": "LICENSE.TXT", "libzstd.1.dylib": "LICENSE"}
    roots = [stage / "aethc"]
    if vulkan:
        libraries["libMoltenVK.dylib"] = "LICENSE"
        roots.append(stage / "runtime/device/vulkan.so")
    private = stage / "lib"
    legal = private / "licenses"
    legal.mkdir(parents=True)
    records = {}

    def relocate(image, original=None):
        options = []
        if original:
            options += ["-id", "@rpath/" + image.name]
        expected = []
        for ref in dependencies(image):
            location = Path(ref)
            name = location.name
            if not location.is_absolute() or name not in libraries:
                raise ValueError(f"unreviewed dependency of {image.name}: {ref}")
            source = location.resolve(strict=True)
            dest = private / name
            if name not in records:
                notice = source.parents[1] / libraries[name]
                shutil.copyfile(notice, legal / (name + ".LICENSE"))
                shutil.copyfile(source, dest)
                dest.chmod(0o755)
                records[name] = {"version": source.parents[1].name, "source_sha256": sha(source)}
                relocate(dest, source)
            elif records[name]["source_sha256"] != sha(source):
                raise ValueError(f"multiple sources for {name}")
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
    if set(records) != set(libraries):
        raise ValueError(f"unexpected macOS runtime closure: {sorted(records)}")
    (legal / "macos-runtime.json").write_text(json.dumps(records, sort_keys=True, indent=2) + "\n")
