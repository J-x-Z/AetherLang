"""Cross-check generated bindings against Debian's actual wayland-scanner, offline."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "engineering04")]
from engineering04.linux_guest import ARCH, boot
from measure import checksum, ROOT

INPUT = ROOT / "examples/surface"
XML = INPUT / "xml"
SOURCES = [XML/"wayland.xml", XML/"xdg-shell.xml", XML/"viewporter.xml",
           XML/"fractional-scale-v1.xml", INPUT/"paint.xml"]
INIT = """#!/bin/busybox sh
set -eu
[ "$$" = 1 ] && [ -f /aether-test-ramdisk ] || exit 64
trap 'echo AETHER-LINUX-EXIT "$?"; /bin/busybox reboot -f' EXIT
/bin/busybox --install -s /bin
export PATH=/bin
mount -t devtmpfs devtmpfs /dev
mount -t proc proc /proc
uname -mrs
cd /tmp
"""


def libs(arch, reference, names):
    isa = ARCH[arch][0].split("-")[0]
    base = reference / arch / "usr/lib" / f"{isa}-linux-gnu"
    return {"lib/"+name: base/name for name in names}


def run_scanner(work, assets, reference, generated):
    arch = "arm64"
    files = libs(arch, reference, ["libexpat.so.1", "libxml2.so.2", "liblzma.so.5", "libz.so.1"])
    scanner = reference / arch / "usr/bin/wayland-scanner"
    files["bin/wayland-scanner"] = scanner
    script = INIT + "wayland-scanner --version\n"
    for path in SOURCES:
        files["xml/"+path.name] = path
        script += f"""echo BEGIN-{path.name}
for mode in client-header server-header private-code; do
  wayland-scanner --strict "$mode" /xml/{path.name} "$mode"
  sha256sum "$mode"
done
cat private-code
echo END-{path.name}
"""
    script += "echo AETHER-LINUX-PASS\n"
    report = boot(arch, assets, work, files, script.encode(), 120)
    output = "\n".join(report.pop("console"))
    messages = []
    for p in SOURCES:
        block = output.split("BEGIN-"+p.name+"\n",1)[1].split("END-"+p.name,1)[0]
        (work / (p.stem + ".ref.c")).write_text(block[block.index("/*"):])
        for face, direction, body in re.findall(
            r"static const struct wl_message (\w+)_(requests|events)\[\] = \{(.*?)\n\};", block, re.S):
            pairs = re.findall(r'\{\s*"([^"]+)",\s*"([^"]*)",',body)
            assert pairs, (face, direction)
            for i,(name,sig) in enumerate(pairs):
                messages.append((face,direction[:-1],i,name,sig))
    data = json.loads((generated/"fixtures.json").read_text())
    actual = [(e["interface"],e["direction"],e["opcode"],e["name"],e["signature"])
              for e in data["messages"]]
    assert messages and sorted(actual)==sorted(messages), (set(actual)-set(messages),set(messages)-set(actual))
    report.update(messages=len(actual), interfaces=len(set(x[0] for x in actual)),
                  scanner=next(s for s in output.splitlines() if s.startswith("wayland-scanner ")),
                  scanner_sha256=checksum(scanner), inputs={p.name:checksum(p) for p in SOURCES},
                  headers_and_code=re.findall(r"(?m)^([a-f0-9]{64})  (client-header|server-header|private-code)$",output))
    assert len(report["headers_and_code"]) == len(SOURCES)*3
    (work/"scanner.json").write_text(json.dumps(report,indent=2)+"\n")
    print(report["scanner"],"matched",len(actual),"messages in",report["interfaces"],"interfaces")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("assets","reference","tool","work-dir"):
        parser.add_argument("--"+key, type=Path, required=True)
    args=parser.parse_args()
    work=args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=False)
    subprocess.run([args.tool, "wayland", "generate", *SOURCES, "--out", work/"bindings"],check=True)
    run_scanner(work,args.assets.resolve(),args.reference.resolve(),work/"bindings")


if __name__=="__main__":
    main()
