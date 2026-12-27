"""Replay installed scalar library contracts and compare the unannotated code on C and LLVM.

The asset gate is verified in place. Other proofs use verbatim function
bodies with local test contracts and the installed stream constants folded
to integer literals. No general proof of the queue, storage, or cipher.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


SPECS = {
    "aq_index": ("sys_queue", "requires n==64,requires at<128,ensures result<64"),
    "aq_advance": ("sys_queue", "requires n==64,requires at<128,requires steps<=64,ensures result<128"),
    "pauli_code": ("quantum_pauli", "ensures result<=4"),
    "qt_bytes": ("quantum_tableau", "ensures result<=8455176"),
    "stream_count": ("asset_stream", "ensures result<=32768"),
    "stream_extent": ("asset_stream", None),
}
CONTROLS = """
fn residue(x:u64,m:u64)->u64
    [requires m>0,requires m<=64,ensures result<64] pure {x%m}
fn bound(x:u64,m:u64)->u64
    [requires x<=34359738368,requires m>=1048576,ensures result<=32768] pure {x/m}
fn low(x:u32,m:u32)->u32
    [requires x>=120,requires x<=160,requires m>=3,requires m<=6,
     ensures result>=20,ensures result<=53] pure {x/m}
"""
BAD = """
fn wrapped(x:u8)->u8 [requires x<=8,ensures result<=2] pure {x%4}
fn less(x:u8)->u8 [ensures result<=126] pure {x/2}
fn unsafe_zero(x:u32,m:u32)->u32 [ensures result<=x] pure {x/m}
fn signed(x:i32,m:i32)->i32 [ensures result<=2147483647] pure {x/m}
"""


def sha(data):
    return hashlib.sha256(data).hexdigest()


def source(lib, report):
    raw = (lib / "asset_stream.aeth").read_text()
    constants = dict(re.findall(r"^pub const (STREAM_(?:CHUNK|MAX)):u64=([0-9]+);", raw, re.M))
    assert constants == {"STREAM_CHUNK":"1048576", "STREAM_MAX":"34359738368"}
    test = ""
    original = "".join(f"pub const {k}:u64={v};\n" for k,v in constants.items())
    report["definitions"] = {}
    # Named, small, non-generic functions. Fail on comments or string literals
    # so braces from future edits cannot silently change the extracted body.
    for name,(module,contract) in SPECS.items():
        content = (lib / (module+".aeth")).read_text()
        signature, = re.finditer(r"^(?:pub )?fn "+name+r"\([^)]+\)->u(?:32|64)\s*\{",content,re.M)
        depth = 1
        end = signature.end()
        while depth:
            depth += int(content[end]=="{") - int(content[end]=="}")
            end += 1
        body = content[signature.end()-1:end]
        assert not any(x in body for x in ('"', "'", "//", "/*"))
        snippet = content[signature.start():end]
        original += snippet + "\n"
        report["definitions"][name] = dict(module=module, original=sha(snippet.encode()), contract=contract)
        if contract:
            for k,v in constants.items():
                body = re.sub(r"\b"+k+r"\b", v, body)
            test += signature[0][:-1] + " [" + contract + "] pure " + body + "\n"
    return test+CONTROLS, original


def divmod_rules(verifier):
    # Exhaust every combination of contiguous four-bit input intervals,
    # including dividends which span several remainder wraps.
    sys.path.insert(0,str(verifier))
    from kernel import unsigned_division_range
    count = 0
    for x in range(16):
        for y in range(x,16):
            for u in range(1,16):
                for v in range(u,16):
                    for op in (37,47):
                        lo,hi = unsigned_division_range(op,x,y,u,v)
                        for left in range(x,y+1):
                            for right in range(u,v+1):
                                q,r = divmod(left,right)
                                assert lo <= (q if op==47 else r) <= hi
                        count += 1
    return count


def run(kit, work, verifier):
    root = Path(tempfile.mkdtemp(prefix="contracts-",dir=work))
    print(root,flush=True)
    (root/"Jxz.toml").write_text('[package]\nname = "bounds"\nversion = "0.1.0"\n')
    lib = kit/"stdlib"
    driver = kit/"aethc-native"
    base = dict(os.environ, AETHC=str(driver), AETHER_VERIFY=str(verifier/"aether-verify"),
                AETHER_PYTHON=sys.executable, AETHER_PATH=str(lib), PYTHONDONTWRITEBYTECODE="1")
    report = dict(intervals=divmod_rules(verifier), driver=sha(driver.read_bytes()),
                  kernel=sha((verifier/"kernel.py").read_bytes()), checks={})
    projected, unmodified = source(lib,report)
    test = root/"proofs.aeth"
    test.write_text(projected)
    negative = root/"bad.aeth"
    negative.write_text(BAD)
    native = root/"runnable.aeth"
    native.write_text((lib/"asset_gate.aeth").read_text()+"\n"+unmodified+CHECKS)
    report.update(projection=sha(test.read_bytes()), executable_source=sha(native.read_bytes()))

    def call(command, expected=0):
        r = subprocess.run(command,cwd=root,env=env,timeout=60,capture_output=True)
        if r.returncode!=expected:
            raise RuntimeError((command,r.returncode,r.stdout[-640:],r.stderr[-640:]))
        return r.stdout

    for backend in ("c","llvm"):
        env = dict(base,AETHER_BACKEND=backend)
        for level in ("0","3"):
            key = backend+"-O"+level
            items = report["checks"][key] = {}
            def verify(file,*flags,expect=0):
                return json.loads(call([kit/"jxz","verify",file,"-O",level,"--json",*flags],expect))
            for path,expected in ((lib/"asset_gate.aeth",3),(test,8)):
                cert = root/(key+"-"+path.stem+".proof")
                a = verify(path,"--strict","--certificate",cert)
                b = verify(path,"--strict","--replay",cert)
                assert b["replayed"] and a["results"]==b["results"]
                assert a["counts"]==dict(checked=expected,counterexample=0,unknown=0)
                binding = a["binding"]
                assert binding["backend"]==backend and binding["opt"]=="-O"+level
                assert binding["kernel"]=="zone-4" and binding["checksums"]["kernel.py"]==report["kernel"]
                items[path.stem] = dict(cert=sha(cert.read_bytes()),ir=binding["ir"],
                    claims={x["name"]:[c["rule"] for c in x["claims"]] for x in a["results"]})
            bad = verify(negative,"--strict",expect=1)
            items["rejected"] = {c["name"]:c["kind"] for c in bad["results"]}
            assert items["rejected"] == dict.fromkeys(("wrapped","less","unsafe_zero","signed"),"counterexample")
            for name in ("qt_bytes","stream_count","residue","bound","low"):
                assert "unsigned-divmod" in items["proofs"]["claims"][name]
            for name,args in (("wrapped",[3]),("less",[255]),("unsafe_zero",[100,0]),
                              ("signed",[-2147483648,-1])):
                assert verify(negative,"--function",name,"--execute",json.dumps(args),expect=1)["kind"]=="trap"
            exe = root/key
            call([driver,"build",native,"--sysroot",kit,"--backend",backend,"-O"+level,"-o",exe])
            assert not call([exe])
            items["native"] = sha(exe.read_bytes())
            print(key,"verified and replayed, native boundaries passed",flush=True)
            (root/"report.json").write_text(json.dumps(report,indent=2)+"\n")


CHECKS = """
fn main()->i32 {
    let mut flags:u32=0;
    while flags<8 {
        if asset_authorize(flags&1,(flags>>1)&1,flags>>2)!=(if flags==7 {1} else {0}) {return 1;}
        flags+=1;
    }
    if asset_pending(0)!=1 || asset_pending(1)!=0 || asset_checked_len(16777216,16777216)!=16777216 ||
       asset_checked_len(3,4)!=0 || asset_checked_len(4,3)!=0 {return 2;}
    let mut n:u32=1;
    while n<=32768 {
        let mut at:u32=0;
        while at<2*n {
            if aq_index(at,n)!=at%n {return 3;}
            let mut steps:u32=0;
            while steps<=n {
                if aq_advance(at,steps,n)!=(at+steps)%(2*n) {return 4;}
                if n<=64 || steps==0 || steps>=n-1 {steps+=1;} else {steps=n-1;}
            }
            at+=1;
        }
        n*=2;
    }
    n=0;
    while n<256 {
        let code:u32=if n==73 {0} else if n==88 {1} else if n==90 {2} else if n==89 {3} else {4};
        if pauli_code(n as u8)!=code {return 5;}
        n+=1;
    }
    if qt_bytes(0)!=0 || qt_bytes(4097)!=0 || qt_bytes(4294967295)!=0 {return 6;}
    n=1;
    while n<=4096 {
        let words:u64=(((n-1)>>6)+1) as u64;
        if qt_bytes(n)!=((2*n+1) as u64)*(16*words+8) {return 7;}
        n+=1;
    }
    if stream_count(0)!=0 || stream_extent(0,0)!=0 || stream_count(STREAM_MAX+1)!=0 ||
       stream_count(((-1) as i64) as u64)!=0 {return 8;}
    let mut i:u64=0;
    while i<32768 {
        let first:u64=i*STREAM_CHUNK+1;
        let last:u64=(i+1)*STREAM_CHUNK;
        if stream_count(first)!=i+1 || stream_count(last)!=i+1 ||
           stream_extent(first,i)!=1 || stream_extent(last,i)!=STREAM_CHUNK ||
           stream_extent(last,i+1)!=0 || stream_extent(last-1,i)!=STREAM_CHUNK-1 {return 9;}
        i+=1;
    }
    return 0;
}
"""


if __name__=="__main__":
    if not __debug__:
        raise SystemExit("run without -O")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--kit",type=Path,required=True)
    ap.add_argument("--work-dir",type=Path,required=True)
    ap.add_argument("--verifier",type=Path,help="staged tools/verify directory, defaults to SDK")
    args = ap.parse_args()
    kit = args.kit.resolve(strict=True)
    args.work_dir.mkdir(parents=True,exist_ok=True)
    run(kit,args.work_dir.resolve(),(args.verifier or kit/"tools/verify").resolve(strict=True))
