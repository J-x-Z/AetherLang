#!/usr/bin/env python3
"""Use generated Aether clients with only the SDK's own modules in a moved kit."""
import json
import re
import shutil
import struct
import sys
from pathlib import Path

from support import Check, options, ROOT
sys.path.insert(0,str(ROOT/"scripts"))
from verify_systems import verify_sdk, sha


def main():
    p = options(__doc__)
    a = p.parse_args()
    if not a.sdk:
        p.error("supply a native SDK")
    t = Check(a)
    for key in ("AETHER_PATH","AETHC","AETHER_BACKEND"):
        t.env.pop(key,None)
    compiler = Path(shutil.which(a.compiler) or a.compiler).resolve(strict=True)
    sdk = t.out/"独立 Ω SDK"
    shutil.copytree(t.sdk,sdk,symlinks=True)
    checksum = sha(t.sdk/"sdk.json")
    meta = verify_sdk(sdk, checksum, native=True)
    for doc in (sdk/"docs").glob("*.md"):
        for target in re.findall(r"\]\(([^)\n]+)\)",doc.read_text()):
            if not target.startswith(("http://","https://","#")):
                assert (doc.parent/target.split("#")[0]).exists(), (doc,target)
    examples,lib = sdk/"examples",sdk/"lib"
    cc = [sdk/"include" if item == t.sdk/"include" else item for item in t.cc]
    assert not any(str(t.sdk) in str(opt) for opt in cc)
    def build(src,out,*opts):
        t.run(compiler,"build",src,"--sysroot",sdk,"--backend",meta["backend"],"-O2",*opts,"-o",t.out/out)
    gen = t.out/"input"
    t.run(sdk/"bin/aether-vdevice","generate",examples/"devices/input.json","--out",gen)
    build(gen/"device.aeth","generated.o","--emit-obj")
    t.run(*cc,gen/"fixture.c",t.out/"generated.o",lib/"libaether_device.a","-o",t.out/"input-test")
    t.run(t.out/"input-test")
    build(examples/"vector.aeth","vector.o","--emit-obj")
    t.run(*cc,t.out/"vector.o",lib/"libaether_vector.a","-o",t.out/"vector")
    t.run(t.out/"vector")
    t.run(sdk/"bin/aether-blocks","emit",examples/"blocks/words.asx","--name","words","--out",t.out/"words.aeth")
    build(t.out/"words.aeth","words.o","--emit-obj")
    protocol=examples/"protocol"
    shutil.copyfile(protocol/"generated/protocol.aeth",t.out/"protocol.aeth")
    shutil.copyfile(protocol/"relay.aeth",t.out/"relay.aeth")
    build(t.out/"relay.aeth","relay")
    t.run(*cc,"-I",protocol/"generated",protocol/"relay.c",lib/"libaether_protocol.a","-o",t.out/"seed")
    t.run(t.out/"seed","input.apr")
    t.run(t.out/"relay","input.apr","output.apr")
    expected = bytearray((t.out/"input.apr").read_bytes())
    assert len(expected)==96 and struct.unpack_from("<Q",expected,64)[0]==1<<32
    struct.pack_into("<Q",expected,64,(1<<32)+1)
    assert (t.out/"output.apr").read_bytes()==expected
    ex = examples/"lto"
    t.run(sys.executable,"-B",sdk/"scripts/systems_lto.py",ex/"queue.aeth","--name","QueueKit",
          "--header",ex/"QueueKit.h","--intrinsics","--mode","static","--host",ex/"host.c",
          "--compiler",compiler,"--out",t.out/"linked",cwd=sdk)
    assert t.run(t.out/"linked/bin/host","23","50000","17").split()[:3]==["71017","3732071922","1702205977"]
    verify_sdk(sdk, checksum, native=True)
    # Mutate only this temporary copy. These are regressions for the optional
    # compiler modules and the pool header/implementation packaging contract.
    def refuse(expected=None):
        try:
            verify_sdk(sdk,expected,native=True)
        except ValueError:
            return
        raise AssertionError("accepted incomplete SDK")
    refuse("0"*64)
    manifest = sdk/"sdk.json"
    contents = manifest.read_bytes()
    meta["archives"]["pool"].remove("gfx_pacing.o")
    manifest.write_text(json.dumps(meta))
    refuse()
    manifest.write_bytes(contents)
    item = sdk/"stdlib/atomic.aeth"
    item.unlink()
    refuse()
    item.symlink_to(t.sdk/"stdlib/atomic.aeth")
    refuse()
    t.save("standalone",dict(compiler_sha256=sha(compiler),sdk_sha256=checksum,invalid=4,
                             clients=["device","vector","aot-object","protocol","static-lto-host"]))


if __name__=="__main__":
    main()
