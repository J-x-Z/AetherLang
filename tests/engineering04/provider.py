"""Optional EVP/CMS interoperability. The CLI is a separate API on the same library.
Only public DER and sealed documents cross the temporary directory.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from measure import ROOT, build, checksum

class Rig:
    def __init__(self, directory, openssl, program):
        self.w, self.ssl, self.bin=directory,openssl,program
        self.checks=[]
    def call(self, program,*cmd, data=b"",code=0,env=None):
        p=subprocess.run([str(program), *map(str,cmd)],input=data,capture_output=True,
                         cwd=self.w,timeout=25,env=env)
        if p.returncode!=code:
            # In particular don't report any output of a failed private operation.
            raise RuntimeError((Path(program).name,cmd[:3],p.returncode,code))
        return p.stdout
    def tool(self,*cmd,**kw):
        return self.call(self.ssl,*cmd,**kw)
    def op(self,*cmd,**kw):
        return self.call(self.bin,*cmd,**kw)
    def generate(self,alg,label):
        key=self.tool("genpkey","-algorithm",alg,"-outform","DER")
        pub=self.tool("pkey","-inform","DER","-outform","DER","-pubout",data=key)
        (self.w/label).write_bytes(pub)
        assert self.op("key-id",label).strip().decode()==hashlib.sha256(pub).hexdigest()
        return key
    def recipient(self,label="recipient"):
        key=self.generate("ML-KEM-768",label+".pub")
        (self.w/"extensions").write_text("keyUsage=critical,keyEncipherment\nbasicConstraints=critical,CA:FALSE\n")
        (self.w/"recipient.pem").write_bytes(self.tool("pkey","-inform","DER","-pubout",data=key))
        cert=self.tool("x509","-new","-key","/dev/stdin","-force_pubkey","recipient.pem",
                       "-set_serial","1","-days","1","-subj","/CN=Disposable","-extfile","extensions",
                       "-outform","DER",data=self.tool("genpkey","-algorithm","ED25519"))
        (self.w/(label+".der")).write_bytes(cert)
        return key

def vectors(r, *, cms_disabled=False):
    w=r.w
    (w/"abc").write_bytes(b"abc")
    (w/"empty").write_bytes(b"")
    assert r.op("hash","abc").strip()==b"ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    r.checks.append("SHA-256 abc")
    # RFC 8032 section 7.1, test #1. No signing key in this fixture.
    (w/"rfc.pub").write_bytes(bytes.fromhex("302a300506032b6570032100"
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"))
    (w/"sig").write_bytes(bytes.fromhex("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
                                        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"))
    r.op("verify","rfc.pub","empty","sig")
    r.op("verify","rfc.pub","abc","sig",code=64)
    r.checks+=["RFC8032/7.1/1","changed message"]
    for alg in ["ED25519","ML-DSA-65"]:
        k=r.generate(alg,"sign.pub")
        r.op("sign","abc","sig",data=k)
        r.tool("pkeyutl","-verify","-rawin","-inkey","sign.pub","-pubin","-keyform","DER",
               "-in","abc","-sigfile","sig")
        (w/"sig").write_bytes(r.tool("pkeyutl","-sign","-rawin","-inkey","/dev/stdin","-keyform","DER",
                                     "-in","abc",data=k))
        r.op("verify","sign.pub","abc","sig")
        r.op("verify","rfc.pub","abc","sig",code=64)
        for bad in (k+b"\0",b"",k[:11],bytes(16385),(w/"sign.pub").read_bytes()):
            r.op("sign","abc","bad",data=bad,code=61)
            assert not (w/"bad").exists()
        r.checks.extend(alg+" "+case for case in ("Aether -> CLI","CLI -> Aether","wrong key",
                      "trailing","missing","truncated","oversized","public for private"))
    key=r.recipient()
    r.op("sign","abc","bad",data=key,code=61)
    r.op("seal","recipient.der","empty","bad",code=61)
    r.op("seal","rfc.pub","abc","bad",code=61)
    assert not (w/"bad").exists()
    r.checks+=["wrong operation","empty plaintext","invalid certificate"]
    if cms_disabled:
        r.op("seal","recipient.der","abc","sample.cms",code=63)
        assert not (w/"sample.cms").exists()
        r.tool("cms","-encrypt","-binary","-outform","DER","-aes-256-gcm","-aes256-wrap",
               "-in","abc","-recip","recipient.der",code=3)
        r.checks+=["CMS API unavailable, no output","CMS CLI unavailable"]
        return
    r.op("seal","recipient.der","abc","sample.cms")
    assert r.tool("cms","-decrypt","-inform","DER","-binary","-in","sample.cms","-inkey",
                  "/dev/stdin","-keyform","DER",data=key)==b"abc"
    r.op("seal","recipient.der","abc","more.cms")
    assert (w/"sample.cms").read_bytes()!=(w/"more.cms").read_bytes()
    r.checks+=["CMS Aether -> CLI","fresh envelope"]

def options():
    if not __debug__:
        raise SystemExit("Provider checks require Python assertions. Run without -O.")
    p=argparse.ArgumentParser()
    for k in ("compiler","openssl","libcrypto","work-dir"):
        p.add_argument("--"+k,required=True,type=Path)
    p.add_argument("--backend",default="llvm",choices=["llvm","c"])
    return p

def prepare(a):
    w=a.work_dir.resolve()
    w.mkdir(exist_ok=True,parents=True)
    program=w/"provider"
    info=build(a.compiler,ROOT/"examples/security/provider.aeth",program,a.backend,
               extra=("--link-object",a.libcrypto.resolve()))
    return w,program,info

if __name__=="__main__":
    parser=options()
    parser.add_argument("--expect-cms-disabled",action="store_true",
                        help="Require working EVP keys and signatures but failed CMS ML-KEM, e.g. OpenSSL 3.5.10")
    a=parser.parse_args()
    w,p,info=prepare(a)
    with tempfile.TemporaryDirectory(dir=w) as d:
        r=Rig(Path(d),a.openssl.resolve(),p)
        report=dict(build=info,provider=r.tool("version").decode().strip(),
                    library=checksum(a.libcrypto),discovery=json.loads(r.op("probe")),cases=r.checks)
        print(report["provider"],report["discovery"],flush=True)
        report["runtime"]=r.op("version").decode().strip()
        assert report["runtime"] in report["provider"]
        vectors(r,cms_disabled=a.expect_cms_disabled)
        print(len(r.checks),"checks passed")
        (w/"provider.json").write_text(json.dumps(report,indent=2)+"\n")
