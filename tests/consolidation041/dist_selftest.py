"""Small generated POSIX fixtures. No installed kit, credential or signing tool is used."""
import argparse
from hashlib import sha1, sha256
import json
from pathlib import Path
import struct
import subprocess
import sys
from types import SimpleNamespace
import tempfile
from unittest.mock import patch
import zipfile
import dist
import public_records


def digest(data):
    return sha256(data).hexdigest()


def fixture(root):
    blobs = {name: ("fixture "+name).encode() for name in (
        "aethc", "aethc-c", "aethc-core", "aethc-native", "jxz", "stdlib/vec.aeth",
        "src_aether/core/aethc.aeth", "examples/demo.aeth", "llvm-select.sh")}
    ids = {name: digest(data) for name, data in blobs.items()}
    key = "1"*40
    m = dict(version="0.4.1-dev", source_commit=key, platform=dict(system="Linux", machine="aarch64"),
             llvm_feature="llvm23", toolchain=dict(llvm="23.1.8", clang="23.1.8", bundled=False),
             bootstrap={k: dict(seed=ids[name], checks=2, stage4=ids["aethc-core"])
                        for k, name in (("c", "aethc-c"), ("llvm", "aethc"))},
             core_generated_c_sha256=digest(b"stage4"),
             regular_compiler=dict(entry="src_aether/core/aethc.aeth", backend="llvm",
                                   seed_sha256=ids["aethc-core"], executable_sha256=ids["aethc-native"],
                                   fixed_point={k: dict(bytes=1, sha256=digest(k.encode())) for k in ("c", "ll")}),
             artifacts=[], stdlib=dict(files={}))
    a = SimpleNamespace(sdk=root, source_commit=key, version=m["version"], source_repo=None,
                        require_codesign=False, inventory_sha256=None)

    def add(name, data):
        path = root/name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(data)
        if name in dist.DRIVERS:
            path.chmod(0o755)
        if name.startswith("stdlib/"):
            m["stdlib"]["files"][name] = digest(data)
        else:
            m["artifacts"].append(dict(name=name, bytes=len(data), sha256=digest(data)))
        return path

    for name, data in blobs.items():
        add(name, data)
    return a, m, add


def check_release(root):
    # The published Web ZIP has a virtual manifest prefix. Source comparison
    # uses the release commit's blob ids even when the package path changes.
    arc = root / "aetherlang-v1-web.zip"
    source = b"fn demo() {}"
    manifest = b"{}"
    with zipfile.ZipFile(arc, "x") as z:
        z.writestr("release.json", manifest)
        z.writestr("demo.aeth", source)
    blob = sha1(f"blob {len(source)}\0".encode() + source).hexdigest()
    refs = {"web/release.json": digest(manifest)}
    record = public_records.walk(arc, refs, {blob}, None)
    assert not refs and record["source_counts"] == {"source_equal_git_blob": 1}
    reviewed = public_records.walk(arc, {"web/release.json": digest(manifest)}, set(), None)
    assert reviewed["markers"]["source_review"] == 1
    for other, why in ((digest(b"wrong"), "manifest mismatch"), (None, "no expected manifest")):
        try:
            public_records.walk(arc, {"web/release.json": other} if other else {}, {blob}, None)
        except SystemExit as exc:
            assert str(exc) == why
        else:
            raise AssertionError(why)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work-dir", type=Path, required=True)
    args = p.parse_args()
    if not __debug__:
        p.error("run without Python -O")
    args.work_dir.mkdir(parents=True, exist_ok=True)
    checks = 0
    with tempfile.TemporaryDirectory(dir=args.work_dir) as tmp:
        check_release(Path(tmp))
        root = Path(tmp)/"kit"
        a, m, add = fixture(root)
        foreign = {"system": "Darwin", "machine": "arm64"}
        with patch.object(dist.platform, "system", return_value="Linux"):
            result = dist.checkout_checks(Path(tmp), root, ["graphics"], foreign)
            assert result == {"graphics": "requires_native_host"}
            checks += 1

        def write(raw=None):
            b = raw if raw is not None else json.dumps(m).encode()
            (root/"manifest.json").write_bytes(b)
            a.manifest_sha256 = digest(b)

        def check(expected):
            nonlocal checks
            result = {}
            try:
                status = dist.inspect_sdk(a, result)
            except dist.Invalid as exc:
                status = str(exc)
            assert expected == status, (expected, status)
            assert "redacted" not in json.dumps(result)
            checks += 1
            return result

        write()
        clean = check("verified")
        assert clean["files"] == 9 and not clean["review"]
        # As in install.sh, accept upper-case digests copied from other platforms.
        run = subprocess.run([sys.executable, "-B", dist.__file__, "--sdk", root, "--source-commit", a.source_commit,
                              "--manifest-sha256", a.manifest_sha256.upper(), "--inventory-sha256",
                              clean["inventory_sha256"].upper()], capture_output=True, timeout=10)
        assert not run.returncode and json.loads(run.stdout)["status"] == "verified" and not run.stderr
        checks += 1
        a.inventory_sha256 = clean["inventory_sha256"]
        m["artifacts"].reverse()
        write()
        check("verified")
        a.inventory_sha256 = "0"*64
        check("reproducible_inventory")
        a.inventory_sha256 = None
        a.require_codesign = True
        check("codesign_unavailable")
        a.require_codesign = False
        a.manifest_sha256 = "0"*64
        check("metadata_pin")
        write(b'{"duplicate":0,"duplicate":1}')
        check("duplicate_json_key")
        for key, val, reason in (("source_commit", "0"*40, "source_revision"), ("version", "0.3.1", "version")):
            old, m[key] = m[key], val
            write()
            check(reason)
            m[key] = old
        old = m["regular_compiler"]["seed_sha256"]
        m["regular_compiler"]["seed_sha256"] = "f"*64
        write()
        check("selfhost_chain")
        m["regular_compiler"]["seed_sha256"] = old
        for name, reason in (("../redacted", "path"), ("C:\\redacted", "path"), ("/redacted", "path"),
                             ("a//redacted", "path"), ("AETHC", "duplicate_or_misplaced_entry"),
                             ("manifest.json", "duplicate_or_misplaced_entry"),
                             ("stdlib/extra", "duplicate_or_misplaced_entry")):
            m["artifacts"].append(dict(name=name, bytes=0, sha256=digest(b"")))
            write()
            check(reason)
            m["artifacts"].pop()
        write()
        tool = root/"jxz"
        data = tool.read_bytes()
        tool.write_bytes(b"."*len(data))
        check("file_checksum")
        tool.write_bytes(b"")
        check("file_size")
        tool.unlink()
        check("package_inventory")
        tool.symlink_to("missing")
        check("file_type_or_link")
        tool.unlink()
        tool.write_bytes(data)
        tool.chmod(0o644)
        check("driver_permission")
        tool.chmod(0o755)
        extra = root/"redacted.key"
        extra.touch()
        assert check("package_inventory")["extra"] == {"private_material": 1}
        extra.unlink()
        extra.symlink_to("stdlib", target_is_directory=True)
        check("directory_link")
        extra.unlink()
        # Simulated response codes test aggregation only, never a real OS signature.
        add("lib/redacted.dylib.synthetic", b"\xcf\xfa\xed\xfe"+bytes(60))
        write()
        with patch.object(dist, "signature", return_value="missing_or_invalid"):
            check("code_signature")
        with patch.object(dist, "signature", return_value="ad_hoc"):
            assert check("verified")["signatures"] == {"ad_hoc": 1}
        m["artifacts"].pop()
        (root/"lib/redacted.dylib.synthetic").unlink()
        # Same filename and FAT header, different payloads. Inspect all slices.
        prefix = struct.pack(">II", 0xcafebabe, 2) + b"".join(
            struct.pack(">IIIII", i, 0, 48+i*8, 8, 0) for i in range(2))
        archive, image = b"!<arch>\n", b"\xcf\xfa\xed\xfe"+bytes(4)
        for chunks, expected in ((archive+archive, "verified"), (archive+image, "universal_mixed"),
                                 (image+image, "code_signature"), (archive, "universal_slice")):
            file = add("llvm/lib/redacted.a", prefix+chunks)
            write()
            with patch.object(dist, "signature", return_value="missing_or_invalid"):
                check(expected)
            file.unlink()
            m["artifacts"].pop()
        add("private/redacted.pem", b"synthetic placeholder")
        add("src/redacted.rs", b"fixture")
        add("stdlib/redacted.o", b"fixture")
        add("tests/.env.redacted", b"fixture")
        add("docs/redacted.txt", b"x"*((1 << 20)-2)+b"/Users/redacted/test")
        write()
        assert len(check("review")["review"]) == 5
        add("systems/sdk.json", b'{"files":{},"abi":1}')
        write()
        check("undeclared_component")
        m["systems"] = dict(abi=1, sdk="systems/sdk.json")
        add("systems/include/redacted.h", b"fixture")
        write()
        check("component_inventory")
    print(json.dumps(dict(synthetic=checks, signing="mocked results only", candidate_access=False)))


if __name__ == "__main__":
    main()
