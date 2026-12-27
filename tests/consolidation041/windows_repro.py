#!/usr/bin/env python3
"""Compare independent Windows bundles byte-for-byte, including the cross-link evidence.

Inputs are unmodified, trusted build outputs. This regression neither executes the
SDK nor establishes the publisher's identity.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path


def inventory(root):
    files = {}
    for path in root.rglob("*"):
        if path.is_symlink() or path.suffix.lower() == ".pdb":
            raise ValueError("unexpected bundle entry: " + path.name)
        if path.is_file():
            files[path.relative_to(root).as_posix()] = sha256(path.read_bytes()).hexdigest()
    manifest = json.loads((root / "manifest.json").read_bytes())
    expected = {row["name"]: row["sha256"] for row in manifest["files"]}
    if len(expected) != len(manifest["files"]) or "manifest.json" in expected:
        raise ValueError("invalid manifest inventory")
    expected["manifest.json"] = files["manifest.json"]
    if files != {**expected, "SHA256SUMS": files["SHA256SUMS"]}:
        raise ValueError("manifest does not match bundle")
    sums = (root / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    if sorted(sums) != sorted(f"{value}  {name}" for name, value in expected.items()):
        raise ValueError("checksum inventory mismatch")
    for target, exe in (("compiler", "aethc"), ("jxz", "jxz")):
        receipt = json.loads((root / "evidence" / f"{target}-cross.json").read_bytes())
        built = {row["file"]: row["sha256"] for row in receipt["products"]}
        names = {f"{exe}-{backend}-O{level}.exe" for backend in ("c", "llvm") for level in (0, 2)}
        if set(built) != names or built[f"{exe}-llvm-O2.exe"] != files[exe + ".exe"]:
            raise ValueError("cross-link evidence mismatch: " + target)
    return files, manifest["source_commit"]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("first", type=Path)
    p.add_argument("second", type=Path)
    a = p.parse_args()
    if a.first.samefile(a.second):
        p.error("supply two independent build directories")
    first, left = inventory(a.first)
    second, right = inventory(a.second)
    differing = sorted(name for name in first.keys() | second.keys() if first.get(name) != second.get(name))
    print(json.dumps(dict(source_commit=left, same_commit=left == right, files=len(first),
                          manifest_sha256=first["manifest.json"], differing=differing)))
    return int(left != right or bool(differing))


if __name__ == "__main__":
    raise SystemExit(main())
