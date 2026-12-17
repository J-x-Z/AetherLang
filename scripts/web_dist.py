"""Create a single immutable static application tree and matching host oracles."""
import argparse
import gzip
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from web_build import ROOT, VERSION, compiler, digest, native

DEMOS = ("fit", "lab", "mote")


def inventory(base):
    return {str(path.relative_to(base).as_posix()): digest(path) for path in sorted(base.rglob("*"))
            if path.is_file() and path != base/"SHA256SUMS"}


def verify(base):
    expected = {}
    for line in (base/"SHA256SUMS").read_text().splitlines():
        sha, name = line.split("  ", 1)
        if name in expected:
            raise SystemExit(f"duplicate digest: {name}")
        expected[name] = sha
    if any(p.is_symlink() for p in base.rglob("*")):
        raise SystemExit("unexpected symlink in distribution")
    actual = inventory(base)
    if actual != expected:
        changed = [k for k in sorted(set(actual)|set(expected)) if actual.get(k) != expected.get(k)]
        raise SystemExit(f"distribution mismatch: {changed}")
    for name in DEMOS:
        folder = base/"public"/name
        manifest = json.loads((folder/"manifest.json").read_text())
        files = {p.name: {"sha256":digest(p), "bytes":p.stat().st_size}
                 for p in folder.iterdir() if p.is_file() and p.name != "manifest.json"}
        if manifest["files"] != files or manifest["version"] != VERSION:
            raise SystemExit(f"wrong version or content in {name}")
        if not (base/"offline"/(name+".html")).is_file():
            raise SystemExit(f"missing single-file distribution: {name}")
    print(f"Verified {len(actual)} files, catalog SHA-256 {digest(base/'SHA256SUMS')}")


def sizes(files):
    raw = compressed = 0
    for file in files:
        data = file.read_bytes()
        raw += len(data)
        compressed += len(gzip.compress(data, compresslevel=9, mtime=0))
    return {"bytes":raw, "gzip9":compressed}


def build(dest):
    if dest.exists() or dest.is_symlink():
        raise SystemExit("choose an unused output directory")
    dest.parent.mkdir(parents=True, exist_ok=True)
    driver = compiler()

    def executable(name):
        return name + ".exe" if os.name == "nt" else name

    info = {"version":VERSION, "compiler":digest(Path(driver)), "demos":{}}
    with tempfile.TemporaryDirectory(prefix=".web-build-",dir=dest.parent) as tmp:
        stage = Path(tmp)/"package"
        public, native_dir, offline = (stage/n for n in ("public", "native", "offline"))
        for folder in (public,native_dir,offline):
            folder.mkdir(parents=True)
        for name in ("index.html", "embed.html", "catalog.css"):
            shutil.copyfile(ROOT/"examples/web"/name, public/name)
        for name in DEMOS:
            src = ROOT/"examples/web"/(name+".aeth")
            folder, single = public/name, offline/(name+".html")
            options = [sys.executable, "-B", ROOT/"scripts/aether-web.py",src,"--compiler",driver,
                       "--ui",src.with_suffix(""),"--out-dir",folder,"--single-file","-o",single]
            if name != "fit":
                options.extend(["--profile","quantum"])
            if name == "lab":
                options.extend(["--playground",ROOT/"src_aether/core/web_playground.aeth"])
            subprocess.run(options,check=True)
            native(src,native_dir/executable(name),driver)
            manifest = json.loads((folder/"manifest.json").read_text())
            base = [p for p in folder.iterdir() if p.name not in
                    ("aether.d.ts","gpu.mjs","statevector.wgsl","simd.wasm","playground.wasm")]
            info["demos"][name] = {
                "profile":manifest["profile"], "directory":sizes(folder.iterdir()), "baseline":sizes(base),
                "offline":sizes([single]),"native":sizes([native_dir/executable(name)]),
                "files":{p.name:sizes([p]) for p in sorted(folder.iterdir())},
            }
        native(ROOT/"src_aether/core/web_playground.aeth",native_dir/executable("editor"),driver)
        shutil.copyfile(ROOT/"examples/web/bell.json",stage/"bell.json")
        info["public"]=sizes(p for p in public.rglob("*") if p.is_file())
        (stage/"build.json").write_text(json.dumps(info,indent=2,sort_keys=True)+"\n")
        (stage/"SHA256SUMS").write_text("".join(f"{h}  {n}\n" for n,h in inventory(stage).items()))
        verify(stage)
        stage.rename(dest)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["bundle","verify"])
    parser.add_argument("directory",type=Path)
    args=parser.parse_args()
    (build if args.action=="bundle" else verify)(args.directory.absolute())
