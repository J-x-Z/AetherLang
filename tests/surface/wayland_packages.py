"""Prepare optional, pinned Debian 13 headers and peers for the diskless tests."""
import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile

LIST=Path(__file__).with_suffix(".tsv")


def prepare(dest,cache,online):
    dest.parent.mkdir(parents=True,exist_ok=True)
    cache.mkdir(parents=True,exist_ok=True)
    if dest.exists() or dest.is_symlink():
        raise SystemExit("choose a new reference root")
    unpacker=shutil.which("bsdtar")
    if not unpacker and not shutil.which("dpkg-deb"):
        raise SystemExit("bsdtar or dpkg-deb is required")
    with tempfile.TemporaryDirectory(dir=dest.parent,prefix=".reference-") as tmp:
        root=Path(tmp)/"sysroot"
        for line in LIST.read_text().splitlines():
            arch,sha,size,url=line.split("\t")
            package=cache/url.rsplit("/",1)[-1]
            if not package.exists():
                if not online:
                    raise SystemExit(f"{package} missing, provide it or use --download")
                with tempfile.NamedTemporaryFile(dir=cache) as f:
                    subprocess.run(["curl","--fail","--location","--proto","=https","--retry","2",
                                    "--max-time","120","--max-filesize",size,"-o",f.name,url],check=True)
                    if hashlib.sha256(Path(f.name).read_bytes()).hexdigest()!=sha:
                        raise SystemExit(f"digest mismatch for {package}")
                    shutil.copyfile(f.name,package)
            if package.stat().st_size!=int(size) or hashlib.sha256(package.read_bytes()).hexdigest()!=sha:
                raise SystemExit(f"invalid cached package {package}")
            out=root/arch
            out.mkdir(parents=True,exist_ok=True)
            if unpacker:
                data=subprocess.check_output([unpacker,"-xOf",package,"data.tar.xz"])
                subprocess.run([unpacker,"-xf","-","-C",out,"./usr"],input=data,check=True)
            else:
                subprocess.run(["dpkg-deb","-x",package,out],check=True)
        root.rename(dest)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--cache",type=Path,required=True)
    p.add_argument("--download",action="store_true")
    a=p.parse_args()
    prepare(a.out,a.cache,a.download)
