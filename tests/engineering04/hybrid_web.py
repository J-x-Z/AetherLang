"""One package hash, no cross-origin isolation, no service, no network."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import sys
from measure import ROOT,checksum,sample,sdk_environment
from training import CONFIG

a=argparse.ArgumentParser(description=__doc__)
a.add_argument("--compiler",type=Path,required=True)
a.add_argument("--work-dir",type=Path,required=True)
a.add_argument("--async-report",type=Path,action="append",default=[],
               help="cross-check a locker.json result for the same public model and inputs")
a.add_argument("--browsers",nargs="+",choices=["chromium","firefox","webkit"],default=[])
args=a.parse_args()
if not __debug__:
    a.error("Run without Python -O to check the model and results")
args.compiler=args.compiler.resolve(strict=True)
d=args.work_dir.resolve()
d.mkdir(parents=True,exist_ok=True)
src=ROOT/"examples/web/hybrid.aeth"
html=d/"compare.html"
native=d/"reference"
bundle=[sys.executable,"-B",ROOT/"scripts/aether-web.py",src,"--compiler",args.compiler]
_,cpu=sample([*bundle,"--target","native","-o",native],env=sdk_environment())
info,wasm=sample([*bundle,"--scalar-only","--ui",src.with_suffix(""),"--out-dir",d/"web",
                  "--single-file","-o",html],env=sdk_environment())
fixtures=(src.with_suffix("")/"models.mjs").read_text()
weights=[base64.b64decode(re.search(r'export const '+name+r'="([^"]+)"',fixtures)[1],validate=True)
         for name in ["mlp","hybrid"]]
reference=[]
cases=[(.37,-.25,256,0,11),(.37,-.25,256,0,12),(0,0,16,.05,11),
                           (-1.8,1.2,4096,.5,11),(1.8,-1.2,64,.12,11),(1,-1,1024,0,11)]
for i,args_in in enumerate(cases*2):
    op=2 if i>=len(cases) else 0
    raw=struct.pack("<5dII",*args_in,*map(len,weights))+b"".join(weights)
    f=d/(str(i)+".in")
    f.write_bytes(raw)
    p=subprocess.run(list(map(str,[native,f,"-",d/"out.bin","-",op,42,0,0,0,240,16777216,6])),
                     capture_output=True,timeout=15,check=True)
    values=struct.unpack("<30d",(d/"out.bin").read_bytes())
    assert values[4]==(1 if op==2 else 4)*args_in[2] and values[5]==2 and values[6]>0
    assert all(0<=x<=1 for x in values[:4]) and all(-1<=x<=1 for x in values[8:16])
    if op==2:
        marginal=reference[i-len(cases)]["native"]
        assert all(values[j]==marginal[j] for j in [0,1,*range(5,12),*range(16,30)])
    reference.append(dict(op=op,args=args_in,native=values,trace=json.loads(p.stderr)))
report=dict(html_sha256=checksum(html),compiler_sha256=checksum(args.compiler),
            build=json.loads(info),native_build=cpu,web_build=wasm,
            reference=reference,limit=CONFIG["limits"]["browser_probability"])
report["async"]=[]
for result in args.async_report:
    rows=json.loads(result.read_text())["async"]
    assert {str(r["build"]["opt"]) for r in rows}=={"0","2"}
    for row in rows:
        assert row["public_sha256"]==hashlib.sha256(weights[1]).hexdigest()
        assert row["xy"]==list(cases[0][:2])
        assert abs(row["probability"]-reference[0]["native"][1])<=report["limit"]
        report["async"].append(dict(backend=row["build"]["backend"],opt=row["build"]["opt"],
                                    probability=row["probability"],report_sha256=checksum(result)))
(d/"reference.json").write_text(json.dumps(report))
raw,meta=sample(["node",Path(__file__).with_suffix(".mjs"),d,*args.browsers],timeout=185)
report.update(checks=json.loads(raw),driver=meta)
(d/"hybrid.json").write_text(json.dumps(report,indent=2)+"\n")
print(report["html_sha256"],report["checks"])
