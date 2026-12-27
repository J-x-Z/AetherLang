"""Match local copies of published ZIP and tar assets to a pinned release receipt.

Read file streams without extraction. Counts of marker hits are for manual review,
not assertions of secrecy, debug symbols or publisher trust.
"""
import argparse
import hashlib
import json
import re
import stat
import subprocess
import tarfile
import zipfile
from collections import Counter
from pathlib import Path, PurePosixPath

import dist


def check(ok, why):
    if not ok:
        raise SystemExit(why)


def sums(path):
    out = {}
    for line in path.read_text().splitlines():
        if line:
            h, name = line.split("  ", 1)
            check(dist.SHA.fullmatch(h) and name not in out, "invalid sums")
            out[name] = h
    return out


def files(p):
    if p.suffix == ".zip":
        with zipfile.ZipFile(p) as z:
            for i in z.infolist():
                if not i.is_dir():
                    check(not stat.S_ISLNK(i.external_attr >> 16), "link in zip")
                    with z.open(i) as f:
                        yield i.filename, i.file_size, f
    else:
        with tarfile.open(p, "r|gz") as z:
            for i in z:
                if not i.isdir():
                    check(i.isfile(), "non-file in tar")
                    with z.extractfile(i) as f:
                        yield i.name, i.size, f


def debug_sections(tool, data):
    # A compiler can contain the spelling of a debugger section as data.
    # Read section metadata separately. Never execute an archive member.
    proc = subprocess.run([tool, "--sections", "-"], input=data, capture_output=True, timeout=45)
    check(proc.returncode == 0, "cannot read image sections")
    names = re.findall(rb"^\s*Name: (\S+)", proc.stdout, re.MULTILINE)
    check(names, "no section metadata")
    return sum(n.startswith((b".debug", b".zdebug", b"__debug", b"__zdebug")) for n in names)


def walk(path, ref, sources, tool):
    names = set()
    flags = Counter()
    classes = Counter()
    hits = []
    found = False
    images = 0
    debug = 0
    total = 0
    marks = dict(dist.MARKERS, debug_name=(b"__DWARF", b".debug_info", b".pdb\x00"))
    for name, size, stream in files(path):
        entry = PurePosixPath(name)
        check(entry.parts and name not in names and not entry.is_absolute() and ".." not in entry.parts
              and "\\" not in name and len(names) < 100000, "invalid member")
        names.add(name)
        total += size
        check(0 <= size <= 512*1024**2 and total <= 2*1024**3, "inventory limit")
        rel = entry.relative_to(entry.parts[0]) if entry.parts[0].startswith("aetherlang-v") else entry
        blob = hashlib.sha1(f"blob {size}\0".encode())
        sha = hashlib.sha256()
        issue = dist.path_issue(str(rel))
        # Legacy kits use different roots and a different library layout.
        notes = set() if issue in (None, "unexpected_binary", "unexpected_path") else {issue}
        tail = b""
        count = 0
        data = None
        for part in iter(lambda: stream.read(1024**2), b""):
            if not count and tool and (part[:4] in dist.MACH or part.startswith((b"\x7fELF", b"MZ"))):
                data = bytearray()
            if data is not None:
                data.extend(part)
            blob.update(part)
            sha.update(part)
            count += len(part)
            probe = tail + part
            for key, tokens in marks.items():
                if key not in notes and any(t in probe for t in tokens):
                    notes.add(key)
            tail = probe[-64:]
        check(size == count, "short member")
        # Web archives are rooted at their contents. The adjacent release
        # sums use the distribution name as a virtual directory.
        key = name
        if name == "release.json" and path.name.endswith(("-offline.zip", "-web.zip")):
            key = path.stem.rsplit("-", 1)[-1] + "/" + name
        if key in ref:
            check(not found and sha.hexdigest() == ref.pop(key), "manifest mismatch")
            found = True
        if rel.suffix.lower() in (".rs", ".aeth", ".ath", ".c", ".cpp", ".h", ".m", ".py", ".sh", ".swift"):
            match = blob.hexdigest() in sources
            classes["source_equal_git_blob" if match else "source_review"] += 1
            if not match:
                notes.add("source_review")
        if data is not None:
            sections = debug_sections(tool, data)
            images += 1
            debug += sections
            if sections:
                notes.add("debug_sections")
        if notes:
            flags.update(notes)
            hits.append(dict(file=name, markers=sorted(notes)))
    check(found, "no expected manifest")
    return dict(files=len(names), payload_bytes=total, matched_manifest=True, inspected_images=images,
                debug_sections=debug, source_counts=classes, markers=flags, review=hits)


def inspect(args):
    record = json.loads(args.receipt.read_bytes(), object_pairs_hook=dist.unique)
    check(record["tag"] == args.tag and not record["draft"] and not record["prerelease"]
          and dist.COMMIT.fullmatch(args.commit) and record["files"], "release identity")
    digests = {}
    for entry in record["files"]:
        name = entry["name"]
        check(name and Path(name).name == name and name not in digests, "invalid asset")
        path = args.assets / name
        check(path.is_file() and not path.is_symlink() and path.stat().st_size == entry["size"], "asset size")
        sha = hashlib.sha256()
        with path.open("rb") as f:
            for part in iter(lambda: f.read(1024**2), b""):
                sha.update(part)
        digests[name] = sha.hexdigest()
        check("sha256:" + digests[name] == entry["digest"], "asset digest")
    check({"SHA256SUMS", "MANIFEST-SHA256SUMS"} <= digests.keys(), "missing sums")
    archives = sums(args.assets / "SHA256SUMS")
    refs = sums(args.assets / "MANIFEST-SHA256SUMS")
    declared = {k for k in digests if k.endswith((".zip", ".tgz", ".tar.gz"))}
    check(archives and len(refs) == len(archives) and declared == archives.keys(), "incomplete archive set")
    sources = set(dist.git_sources(args.repo, args.commit, ("jxz", "src")).values())
    results = {}
    for name, sha in sorted(archives.items()):
        check(sha == digests[name], "SHA256SUMS mismatch")
        report = walk(args.assets / name, refs, sources, args.readobj)
        print(name, report["files"], report["markers"], flush=True)
        results[name] = report
    check(not refs, "unexpected manifest")
    return dict(schema="aether.release-inspection/1", tag=args.tag, source=args.commit,
                digests=digests, archives=results)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--assets", type=Path, required=True)
    p.add_argument("--receipt", type=Path, required=True)
    p.add_argument("--repo", type=Path, required=True)
    p.add_argument("--readobj", type=Path, help="optional trusted llvm-readobj for thin images")
    p.add_argument("--commit", required=True)
    p.add_argument("--tag", required=True)
    p.add_argument("-o", type=Path, required=True)
    args = p.parse_args()
    result = inspect(args)
    with args.o.open("x") as f:
        json.dump(result, f, indent=2, sort_keys=True)
        f.write("\n")


if __name__ == "__main__":
    main()
