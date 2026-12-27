"""Read-only offline check of an extracted POSIX SDK from scripts/package.py.

Use the verifier from a trusted checkout. Supply the manifest digest and the
full revision independently. No executable or script from the SDK is run.
"""
import argparse
from collections import Counter
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import stat
import struct
import subprocess
import sys
import unicodedata


COMPONENTS = ("graphics", "systems", "surface", "composite")
SOURCES = {"docs", "tests", "stdlib", "examples", "runtime", "scripts", "tools"}
DRIVERS = set("""aethc aethc-c aethc-core aethc-native jxz jxz-c jxz-native jxz-native-c
    aether-device aether-equiv aether-graphics aether-qplugins aether-schedule aq-broker aqprobe
    devicec qisac qresume vqobserve vqrun vqsample""".split())
COPIES = {n: "scripts/"+n for n in ("aether04", "aether-cc", "aether-ir", "aether-web",
                                    "llvm-select.sh", "aether-verify")}
COPIES.update({"aether-mcp": "tools/mcp/aether-mcp", "aether-qplugins-sdk": "scripts/qplugins.py",
               "device_cpu.h": "runtime/compute/device_cpu.h", "device_cuda.h": "runtime/compute/device_cuda.h",
               "LICENSE": "LICENSE", "install.sh": "install.sh"})
RUNNABLE = DRIVERS | (COPIES.keys() - {"LICENSE", "device_cpu.h", "device_cuda.h", "llvm-select.sh", "install.sh"})
BIN_DIRS = ("llvm/bin/", *(c+"/bin/" for c in COMPONENTS))
GENERATED = re.compile(r"runtime/device/(?:metal\.dylib|(?:vulkan|cuda)\.so|"
                       r"[a-z0-9_]+-(metal|vulkan|cuda)\.adk(?:\.json)?)\Z")
SHA = re.compile(r"[a-f0-9]{64}\Z")
COMMIT = re.compile(r"[a-f0-9]{40}\Z")
MACH = {bytes.fromhex(tag) for tag in ("cffaedfe", "feedfacf", "cefaedfe", "feedface")}
FAT = {bytes.fromhex(tag): struct.Struct(fmt) for tag, fmt in (
    ("cafebabe", ">IIIII"), ("bebafeca", "<IIIII"), ("cafebabf", ">IIQQII"), ("bfbafeca", "<IIQQII"))}
MARKERS = {
    "user_home": (b"/Users/", b"/home/", b"\\Users\\", "\\Users\\".encode("utf-16-le")),
    "mounted_volume": (b"/Volumes/",),
    "private_build_directory": (b"/var/folders/", b"/private/tmp/"),
    "private_key_label": tuple(b"-----BEGIN "+label+b"PRIVATE KEY-----"
                               for label in (b"", b"ENCRYPTED ", b"EC ", b"RSA ", b"OPENSSH ")),
}


class Invalid(Exception):
    """Only static reason codes may be returned to the caller."""


def require(ok, reason):
    if not ok:
        raise Invalid(reason)


def unique(pairs):
    data = {}
    for k, v in pairs:
        require(k not in data, "duplicate_json_key")
        data[k] = v
    return data


def read_json(path, expected):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 16 << 20,
            "metadata_file_type_or_size")
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == expected, "metadata_pin")
    return json.loads(raw, object_pairs_hook=unique)


def safe(name):
    require(isinstance(name, str) and name and not re.search(r"[:\\\x00-\x1f\x7f]", name), "path")
    p = PurePosixPath(name)
    require(p.parts and not p.is_absolute() and ".." not in p.parts and p.as_posix() == name, "path")
    return name


def inventory(m):
    # install.sh splits stdlib from the artifact table. Check this split,
    # regular-file sizes, duplicates and names that collide on macOS.
    files = {}
    folded = {"manifest.json"}

    def add(name, sha, size, stdlib):
        key = unicodedata.normalize("NFC", safe(name)).casefold()
        require(key not in folded and name.startswith("stdlib/") == stdlib, "duplicate_or_misplaced_entry")
        require(SHA.fullmatch(sha) and (stdlib or type(size) is int and size >= 0), "file_record")
        folded.add(key)
        files[name] = (sha, size)

    for item in m["artifacts"]:
        add(item["name"], item["sha256"], item["bytes"], False)
    for name, sha in m["stdlib"]["files"].items():
        add(name, sha, None, True)
    require({"aethc", "aethc-c", "aethc-core", "aethc-native", "jxz", "stdlib/vec.aeth",
             "src_aether/core/aethc.aeth"} <= files.keys(), "missing_core")
    return files


def identity(m, files, commit, version):
    require(m["source_commit"] == commit, "source_revision")
    require(re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9a-zA-Z.-]+)?", m["version"])
            and (not version or m["version"] == version), "version")
    require(m["platform"]["system"] in ("Linux", "Darwin") and
            m["platform"]["machine"] in ("x86_64", "arm64", "aarch64"), "unsupported_platform")
    require(SHA.fullmatch(m["core_generated_c_sha256"]), "bootstrap_record")
    for backend, binary in (("llvm", "aethc"), ("c", "aethc-c")):
        b = m["bootstrap"][backend]
        require(b["seed"] == files[binary][0] and SHA.fullmatch(b["stage4"])
                and type(b["checks"]) is int and b["checks"] > 0, "bootstrap_seed")
    # package.py compares stage4.c across backends, and ships only LLVM stage4.
    core, regular = files["aethc-core"][0], m["regular_compiler"]
    require(m["bootstrap"]["llvm"]["stage4"] == regular["seed_sha256"] == core
            and regular["executable_sha256"] == files["aethc-native"][0]
            and regular["entry"] == "src_aether/core/aethc.aeth" and regular["backend"] == "llvm",
            "selfhost_chain")
    for form in ("c", "ll"):
        fp = regular["fixed_point"][form]
        require(SHA.fullmatch(fp["sha256"]) and type(fp["bytes"]) is int and fp["bytes"] > 0,
                "fixed_point_record")
    tc = m["toolchain"]
    require(tc["clang"] == tc["llvm"] and m["llvm_feature"] == "llvm"+tc["llvm"].split(".")[0],
            "toolchain")
    if tc["bundled"]:
        require({"llvm/bin/clang", "llvm/bin/opt", "llvm/bin/llvm-dis"} <= files.keys(), "bundled_llvm")


def git_sources(repo, commit, extra=()):
    # Local Git identities only. Do not fetch missing objects or run checkout filters.
    def git(*args):
        env = dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_OPTIONAL_LOCKS="0")
        p = subprocess.run(["git", "--no-replace-objects", "-C", repo, *args], capture_output=True,
                           env=env, timeout=30)
        require(not p.returncode, "source_repository")
        return p.stdout

    require(git("rev-parse", "--verify", commit+"^{commit}").strip().decode() == commit, "source_object")
    records = {}
    for line in git("ls-tree", "-rz", "--full-tree", commit, "--", *sorted(SOURCES),
                    "src_aether/core", "LICENSE", "install.sh", *extra).split(b"\0"):
        if line:
            fields, name = line.split(b"\t", 1)
            mode, kind, oid = fields.split()
            if kind == b"blob" and mode in (b"100644", b"100755"):
                records[os.fsdecode(name)] = oid.decode("ascii")
    return records


def category(name):
    root = name.split("/")[0]
    if name in DRIVERS:
        return "driver"
    if name in COPIES:
        return "packaged_source"
    if root in COMPONENTS:
        return root
    if GENERATED.fullmatch(name):
        return "device_build"
    if name.startswith("src_aether/core/") and name.endswith(".aeth"):
        return "web_core_source"
    if root in SOURCES:
        return root
    if name.startswith(("llvm/lib/", "llvm/bin/")):
        return "bundled_llvm"
    if name.startswith(("lib/", "licenses/")):
        return "runtime_dependency"
    if name == "manifest.json":
        return "manifest"
    return "unexpected"


def path_issue(name):
    p = PurePosixPath(name.lower())
    if any(piece == ".env" or piece.startswith(".env.") for piece in p.parts):
        return "private_configuration"
    if p.suffix in (".key", ".pem", ".p12", ".pfx", ".jks", ".keychain", ".kdbx", ".keystore") or (
            p.name in ("id_rsa", "id_ed25519", "credentials", ".netrc", ".npmrc")):
        return "private_material"
    if any(piece.endswith(".dsym") for piece in p.parts) or p.suffix in (
            ".o", ".obj", ".pdb", ".dwarf", ".dwo", ".bc", ".ll", ".debug", ".dmp", ".core"):
        return "debug_or_object"
    if any(piece.startswith(".") or piece in ("__pycache__", "node_modules", "target") for piece in p.parts):
        return "workspace_or_cache"
    if p.suffix in (".db", ".sqlite", ".sqlite3", ".log", ".pyc", ".tmp", ".bak", ".trace"):
        return "local_state"
    if p.suffix in (".ini", ".cfg", ".conf", ".yaml", ".yml", ".plist"):
        return "configuration"
    if p.suffix in (".a", ".so", ".dylib", ".dll", ".exe") and category(name) not in (
            "runtime_dependency", "bundled_llvm", "device_build", *COMPONENTS):
        return "unexpected_binary"
    if category(name) == "unexpected":
        return "unexpected_path"


def enumerate_files(root):
    entries = {}

    def fail(_):
        raise Invalid("directory_read")

    for folder, dirs, names in os.walk(root, onerror=fail, followlinks=False):
        for item in dirs:
            require(stat.S_ISDIR((Path(folder)/item).lstat().st_mode), "directory_link")
        for item in names:
            path = Path(folder)/item
            info = path.lstat()
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "file_type_or_link")
            entries[safe(path.relative_to(root).as_posix())] = info
    return entries


def check_file(path, info, git_oid):
    sha = hashlib.sha256()
    # SHA-1 here reproduces the local Git blob ID, not a release trust anchor.
    git = hashlib.sha1(f"blob {info.st_size}\0".encode(), usedforsecurity=False) if git_oid else None
    findings, tail, head = set(), b"", b""
    with path.open("rb") as stream:
        require(os.path.samestat(info, os.fstat(stream.fileno())), "file_changed")
        for chunk in iter(lambda: stream.read(1024*1024), b""):
            if not head:
                head = chunk[:64]
            sha.update(chunk)
            if git:
                git.update(chunk)
            probe = tail + chunk
            for label, markers in MARKERS.items():
                if label not in findings and any(token in probe for token in markers):
                    findings.add(label)
            tail = probe[-64:]
    if git:
        require(git.hexdigest() == git_oid, "source_blob")
    return sha.hexdigest(), head, findings


def component_receipts(root, m, files):
    counts = {}
    for item in COMPONENTS:
        name = item+"/sdk.json"
        members = {k[len(item)+1:]: v[0] for k, v in files.items() if k.startswith(item+"/") and k != name}
        if item not in m:
            require(not members and name not in files, "undeclared_component")
            continue
        info = m[item]
        require(info["sdk"] == name and name in files, "component_reference")
        x = read_json(root/name, files[name][0])
        require(x["files"] == members and x["abi"] == info["abi"] == 1, "component_inventory")
        require(x["system"] == m["platform"]["system"] and
                x["arch"].replace("arm64", "aarch64") == m["platform"]["machine"].replace("arm64", "aarch64")
                and x["compiler_sha256"] == files["aethc-native"][0]
                and x["compiler"] == "aethc "+m["version"]+" (self-hosted)", "component_identity")
        for member in members:
            if member.startswith("stdlib/"):
                require(member in files and members[member] == files[member][0], "component_stdlib")
        if item == "graphics":
            require(x["devices"] == info["devices"]
                    and members["bin/devicec"] == x["devicec_sha256"] == files["devicec"][0]
                    and members["bin/aether-graphics"] == files["aether-graphics"][0], "graphics_build")
        else:
            require(x["tools"] == info["tools"] and sorted(x["archives"]) == info["archives"],
                    "component_tools")
        counts[item] = len(members)
    return counts


def checkout_checks(repo, root, components, target):
    # Import only the pre-existing validators in the trusted verifier checkout,
    # never the verify.py or other Python files shipped in the inspected kit.
    checks = {}
    if not repo:
        return checks
    for item in components:
        # The existing graphics test requires a native host. Nested file hashes,
        # compiler and device bindings were already checked by component_receipts.
        if item == "graphics" and (target["system"], target["machine"]) != (platform.system(), platform.machine()):
            checks[item] = "requires_native_host"
            continue
        path = repo/("tests/graphics/sdk_manifest.py" if item == "graphics" else f"scripts/verify_{item}.py")
        require(path.resolve().is_relative_to(repo) and not path.resolve().is_relative_to(root),
                "validator_location")
        spec = importlib.util.spec_from_file_location("_trusted_"+item, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        try:
            mod.verify_sdk(root/item)
        except Exception:
            raise Invalid("component_validator_"+item) from None
        checks[item] = True
    return checks


def runtime_receipt(root, files):
    receipt = "lib/licenses/macos-runtime.json"
    libs = {p[4:] for p in files if p.startswith("lib/") and p.endswith(".dylib")}
    if receipt not in files:
        require(not libs, "missing_runtime_receipt")
        return 0
    data = read_json(root/receipt, files[receipt][0])
    require(data.keys() == libs, "runtime_inventory")
    for name, info in data.items():
        require(info["installed_sha256"] == files["lib/"+name][0] and SHA.fullmatch(info["source_sha256"])
                and "lib/licenses/"+name+".LICENSE" in files, "runtime_provenance")
    return len(libs)


def image_kind(path, head, size):
    # A universal file may contain static ar archives instead of Mach-O images.
    # Inspect every slice before deciding whether codesign applies.
    magic = head[:4]
    if magic not in FAT:
        return "macho" if magic in MACH else "digest_only"
    fmt = FAT[magic]
    count = int.from_bytes(head[4:8], "big" if fmt.format.startswith(">") else "little")
    end = 8+fmt.size*count
    require(0 < count <= 64 and end <= size, "universal_header")
    with path.open("rb") as f:
        f.seek(8)
        table = f.read(end-8)
        require(len(table) == end-8, "universal_header")
        kinds = set()
        for offset, length in sorted(row[2:4] for row in fmt.iter_unpack(table)):
            require(offset >= end and length >= 8 and offset+length <= size, "universal_slice")
            f.seek(offset)
            prefix = f.read(8)
            require(prefix[:4] in MACH or prefix == b"!<arch>\n", "universal_format")
            kinds.add("macho" if prefix[:4] in MACH else "universal_archive")
            end = offset+length
    require(len(kinds) == 1, "universal_mixed")
    return kinds.pop()


def signature(path):
    tool = "/usr/bin/codesign"
    if sys.platform != "darwin" or not Path(tool).is_file():
        return "not_available"
    verify = subprocess.run([tool, "--verify", "--strict", "--all-architectures", path],
                            capture_output=True, timeout=45)
    if verify.returncode:
        return "missing_or_invalid"
    meta = subprocess.run([tool, "-d", "--verbose=4", path], capture_output=True, timeout=15)
    if b"Signature=adhoc" in meta.stderr or b"(adhoc" in meta.stderr:
        return "ad_hoc"
    if b"Authority=" in meta.stderr:
        return "authority_present"
    return "valid_unclassified"


def inspect_sdk(a, report):
    require(SHA.fullmatch(a.manifest_sha256) and COMMIT.fullmatch(a.source_commit), "invalid_pin")
    require(not a.sdk.is_symlink(), "package_link")
    root = a.sdk.resolve(strict=True)
    repo = a.source_repo.resolve(strict=True) if a.source_repo else None
    require(not repo or not repo.is_relative_to(root), "untrusted_source_location")
    m = read_json(root/"manifest.json", a.manifest_sha256)
    files = inventory(m)
    identity(m, files, a.source_commit, a.version)
    entries = enumerate_files(root)
    require(entries.pop("manifest.json", None) is not None, "missing_receipt")
    extra, missing = entries.keys()-files.keys(), files.keys()-entries.keys()
    report.update(extra=Counter(path_issue(n) or category(n) for n in extra),
                  missing=Counter(category(n) for n in missing))
    require(not extra and not missing, "package_inventory")
    components = component_receipts(root, m, files)
    report.update(components=components, runtime_libraries=runtime_receipt(root, files),
                  version=m["version"], commit=a.source_commit, manifest_sha256=a.manifest_sha256)
    source = git_sources(repo, a.source_commit) if repo else None
    if source is not None:
        public = {s for s in source if re.fullmatch(r"stdlib/(?:windows/)?[^/]+\.aeth", s)}
        require(public <= files.keys(), "incomplete_stdlib")
    tree = hashlib.sha256()
    review, signed, coverage, groups = Counter(), Counter(), Counter(), Counter()
    report.update(review=review, signatures=signed, coverage=coverage, signature_groups=groups)
    source_count = 0
    # Include the manifest in the marker review. The separate inventory digest
    # deliberately excludes release_id, formatting and the manifest itself.
    for name in ["manifest.json", *sorted(files)]:
        kind, path = category(name), root/name
        info = path.lstat() if name == "manifest.json" else entries[name]
        expected, size = files.get(name, (a.manifest_sha256, None))
        require(size is None or info.st_size == size, "file_size")
        problem = path_issue(name)
        if problem:
            review[problem+"/"+kind] += 1
        oid = None
        if source is not None and kind in SOURCES | {"packaged_source", "web_core_source"}:
            oid = source.get(COPIES.get(name, name))
            require(oid, "untracked_source")
            source_count += 1
        actual, head, labels = check_file(path, info, oid)
        require(actual == expected, "file_checksum")
        for label in labels:
            review[label+"/"+kind] += 1
        executable = bool(info.st_mode & 0o111)
        if name in RUNNABLE or name.startswith(BIN_DIRS):
            require(executable, "driver_permission")
        if name != "manifest.json":
            row = json.dumps([name, info.st_size, actual, executable], separators=(",", ":"))
            tree.update(row.encode()+b"\n")
        image = image_kind(path, head, info.st_size)
        if m["platform"]["system"] == "Darwin" and name in DRIVERS:
            require(image == "macho", "driver_format")
        coverage[image+"/"+kind] += 1
        if image == "macho":
            result = signature(path)
            signed[result] += 1
            groups[result+"/"+kind] += 1
    report.update(files=len(files), payload_bytes=sum(t.st_size for t in entries.values()),
                  inventory_sha256=tree.hexdigest(), git_source_matches=source_count if repo else None,
                  git_scope="tracked source copies only" if repo else "declared commit matched only",
                  fixed_point="receipt chain checked, no rebuild", publisher_signature="not established",
                  signature_scope="individual Mach-O images only", manifest_pin_match=True)
    require(not a.inventory_sha256 or tree.hexdigest() == a.inventory_sha256, "reproducible_inventory")
    checks = report["repository_checks"] = checkout_checks(repo, root, components, m["platform"])
    require(not signed["missing_or_invalid"], "code_signature")
    if a.require_codesign:
        require(signed and not signed["not_available"], "codesign_unavailable")
    return "review" if review or signed["not_available"] or "requires_native_host" in checks.values() else "verified"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sdk", type=Path, required=True)
    p.add_argument("--manifest-sha256", required=True, type=str.lower)
    p.add_argument("--source-commit", required=True, type=str.lower)
    p.add_argument("--version")
    p.add_argument("--source-repo", type=Path, help="trusted AetherLang checkout with existing SDK checkers")
    p.add_argument("--inventory-sha256", type=str.lower, help="payload digest from an independent build")
    p.add_argument("--require-codesign", action="store_true")
    args = p.parse_args()
    sys.dont_write_bytecode = True
    result = {"schema": "aether.posix.distribution.v1"}
    try:
        result["status"] = inspect_sdk(args, result)
    except Invalid as e:
        result.update(status="failed", reason=str(e))
    except (AttributeError, KeyError, TypeError, ValueError, OSError, OverflowError, RecursionError,
            subprocess.SubprocessError, ImportError):
        result.update(status="failed", reason="invalid_input_or_missing_validator")
    print(json.dumps(result, sort_keys=True, indent=2))
    return {"verified": 0, "failed": 1, "review": 2}[result["status"]]


if __name__ == "__main__":
    sys.exit(main())
