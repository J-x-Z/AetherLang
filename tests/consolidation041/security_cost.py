"""Matched public and signed QISA inputs with identical authenticated workload.

Use a trusted OpenSSL CLI and library pair, not machine keys or application
assets. Reports do not include payloads, private inputs or child diagnostics.
The compiler, task, libcrypto and companion support code are pinned per run.
"""
import argparse
import hashlib
import math
import os
from pathlib import Path
import platform
import re
import subprocess
import tempfile

from cpu import HERE, PROTOCOL, checksum, dump, identity, sample, stats
from stream import Fixtures, data_file

MODES = ("plain", "guard")


def fixtures(w, sdk, openssl):
    # Generate once. K4 and D must consume the same file and envelope.
    r = Fixtures(w, openssl, None)
    r.call(sdk/"jxz", "qisa", "build", sdk/"examples/vqpu/two_spin.aeth", "task.aqi",
           math.pi/3, 0.7)
    data_file(w/"data", 1 << 20)
    key = r.recipient("local")
    der = r.tool("cms","-encrypt","-binary","-outform","DER","-aes-256-gcm","-aes256-wrap",
                 "-in","task.aqi","-recip","local.der")
    (w/"envelope").write_bytes(der)
    manifest = ('{"format":1,"id":31,"kind":4,"generation":2,"length":%d,"recipient":"%s","sha256":"%s"}\n'
                % ((w/"task.aqi").stat().st_size, checksum(w/"local.pub"), checksum(w/"envelope")))
    (w/"manifest").write_text(manifest, encoding="ascii")
    for name, sig, alg in (("publisher","signature","ED25519"),("pq","pq.sig","ML-DSA-65")):
        sk = r.generate(alg,name)
        (w/sig).write_bytes(r.tool("pkeyutl","-sign","-rawin","-inkey","/dev/stdin","-keyform","DER",
                                  "-in","manifest",data=sk))
    r.generate("ED25519","other")
    return key


def run_child(cmd, where, key=b"", expected=0):
    # Reuse the suite timer but disclose no text from a failed private operation.
    try:
        out, info = sample(cmd,cwd=where,stdin=key,accepted=(expected,))
    except (subprocess.SubprocessError, RuntimeError):
        raise RuntimeError("workload did not return the required status") from None
    if info.pop("warnings"):
        raise RuntimeError("unexpected diagnostic while loading")
    return out, info


def read_trials(exe, w, instruction, key):
    cmd = [exe,*instruction]
    result, info = run_child(cmd,w,key)
    mode = "task" if not instruction or instruction[0]=="run" else instruction[0]
    rows = []
    for i,line in enumerate(result.splitlines()):
        if not re.fullmatch(rb"[a-z]+( [0-9]+){3,5}",line):
            raise RuntimeError("unexpected child output format")
        name, *raw = line.split()
        fields = list(map(int,raw))
        assert name.decode()==mode and fields[0]==i and fields[1]>0
        if mode=="seal":
            assert len(fields)==5 and fields[2]==1<<20 and fields[3]>fields[2] and fields[4]>0
        else:
            assert len(fields)==3
            if mode=="task":
                assert 0<=fields[2]<=128
        rows.append(fields[1:])
    assert len(rows)==(22 if mode=="seal" else 132)
    return dict(process=info,rows=rows)


def summary(blocks, label):
    warmup = 2 if label=="seal" else 4
    times = [[row[0] for row in b["rows"][warmup:]] for b in blocks]
    ns = [x for values in times for x in values]
    mem = [b["process"]["rss_bytes"] for b in blocks]
    info = dict(ns=stats(ns),per_pair=[stats(values) for values in times],
                wall_ms=stats([b["process"]["ms"] for b in blocks]),
                rss_bytes=stats(mem) if all(mem) else None)
    if label=="seal":
        records = [r for b in blocks for r in b["rows"][warmup:]]
        info.update(seal_mib_s=len(ns)*1e9/sum(ns),der_bytes=stats([r[2] for r in records]),
                    open_pin_mib_s=len(ns)*1e9/sum(r[3] for r in records))
    return info


def measure(w, out, kits, openssl, lib, backend, pairs):
    cc = os.environ.get("CC","clang")
    timer = out/"clock.o"
    sample([cc,"-std=c11","-O2","-c",HERE/"timer.c","-o",timer])
    key = fixtures(w,kits["C"][0],openssl)
    report=dict(host=platform.platform(),pairs=pairs,backend=backend,libcrypto=checksum(lib),
                cli=subprocess.check_output([openssl,"version"],text=True).strip(),
                snapshots={},timings={},input_bytes={},source={})
    for name in ("task.aqi","manifest","signature","envelope","data","pq.sig"):
        report["input_bytes"][name]=(w/name).stat().st_size
    report["qisa"]=checksum(w/"task.aqi")
    for file in ("timer.c","security_job.aeth","security_plain.aeth","security_guard.aeth"):
        report["source"][file]=checksum(HERE/file)
    standard = kits["C"][0]/"examples/security"
    units = {f"{tag}-{mode}":(kit,root,mode)
             for tag,(kit,root) in kits.items() for mode in MODES}
    order = list(units)
    env=dict(os.environ)
    for k in ("AETHER_PATH","AETHC","AETHER_SYSROOT","AETHER_BACKEND"):
        env.pop(k,None)
    compile_rows = {name:[] for name in units}
    for name,(kit,root,mode) in units.items():
        item=report["snapshots"][name]=dict(compiler=identity(kit/"aethc-native"))
        item["stdlib"]={f:checksum(root/"stdlib"/f) for f in ("qisa.aeth","vq_sample.aeth","crypto_provider.aeth")}
        if mode=="guard":
            assert checksum(root/"examples/security/provider_io.aeth")==checksum(standard/"provider_io.aeth")
    for it in range(pairs+1):
        # Rotate starting position without changing output basename or flags.
        for name in order[it%4:]+order[:it%4]:
            kit,root,mode=units[name]
            exe=out/name
            cmd=[kit/"aethc-native","build",HERE/f"security_{mode}.aeth","--sysroot",root,
                 "-I",standard,"--backend",backend,"-O2","--link-object",timer]
            if mode=="guard":
                cmd.extend(("--link-object",lib))
            _,build=sample([*cmd,"-o",exe],env=env)
            sig=checksum(exe)
            assert report["snapshots"][name].setdefault("sha256",sig)==sig
            assert report["snapshots"][name].setdefault("size",exe.stat().st_size)==exe.stat().st_size
            compile_rows[name].append(build)
    dump(out/"build.json",compile_rows)
    for name,blocks in compile_rows.items():
        peaks=[row["rss_bytes"] for row in blocks[1:]]
        report["snapshots"][name].update(compile_ms=stats([row["ms"] for row in blocks[1:]]),
                         compile_rss=stats(peaks) if all(peaks) else None)
    tasks={}
    for name,(_,_,mode) in units.items():
        exe=out/name
        tasks[name]=(exe,[],b"")
        if mode=="guard":
            tasks[name]=(exe,["run","publisher"],key)
            tasks[name+"-ed"]=(exe,["verify","publisher","signature"],b"")
            tasks[name+"-pq"]=(exe,["verify","pq","pq.sig"],b"")
            tasks[name+"-seal"]=(exe,["seal"],key)
            # The valid public fixture remains alongside the failed release.
            # No fallback and no observation before authentication.
            assert run_child([exe,"run","other"],w,key,64)[0]==b""
    raw={name:[] for name in tasks}
    fingerprint=None
    for i in range(pairs):
        for name in (list(tasks) if i%2==0 else list(reversed(tasks))):
            exe,instruction,pipe=tasks[name]
            block=read_trials(exe,w,instruction,pipe)
            if name in units:
                actual=bytes(row[1] for row in block["rows"])
                if fingerprint is None:
                    fingerprint=actual
                assert actual==fingerprint
            raw[name].append(block)
        dump(out/f"runs-{i}.json",{name:trials[-1] for name,trials in raw.items()})
    # two_spin has Pr(1)=sin²(pi/6)=1/4. Per-shot streams for each
    # iteration are disjoint. Freeze the distribution tolerance up front.
    eps=math.sqrt(math.log(4e6)/(2*len(fingerprint)*128))
    fraction=sum(fingerprint)/(128*len(fingerprint))
    assert abs(fraction-0.25)<=eps
    report.update(output=hashlib.sha256(fingerprint).hexdigest(),ones=fraction,epsilon=eps)
    for name,blocks in raw.items():
        report["timings"][name]=summary(blocks,name.split("-")[-1])
    dump(out/"summary.json",report)
    print(out,report["output"][:16])


def main():
    if not __debug__:
        raise SystemExit("Run without -O")
    p=argparse.ArgumentParser(description=__doc__)
    for arg in ("frozen","candidate","work-dir","libcrypto","openssl"):
        p.add_argument("--"+arg,type=Path,required=True)
    p.add_argument("--sysroot",type=Path,help="explicit candidate library override for staged checks")
    p.add_argument("--pairs",type=int,default=8)
    p.add_argument("--backend",choices=["llvm","c"],default="llvm")
    a=p.parse_args()
    if a.pairs<PROTOCOL["min_pairs"]:
        p.error("too few pairs")
    a.work_dir.mkdir(parents=True,exist_ok=True)
    kits={"C":(a.frozen.resolve(),a.frozen.resolve()),"D":(a.candidate.resolve(),(a.sysroot or a.candidate).resolve())}
    out=Path(tempfile.mkdtemp(dir=a.work_dir.resolve(),prefix="protection-"))
    with tempfile.TemporaryDirectory(dir=out) as w:
        measure(Path(w),out,kits,a.openssl.resolve(),a.libcrypto.resolve(),a.backend,a.pairs)


if __name__=="__main__":
    main()
