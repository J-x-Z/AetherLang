"""Regenerate the public UI fixture only from the published synthetic task.
No user file, signed release, checkpoint bytes or private key is bundled.
"""
from pathlib import Path
import argparse
import base64
import hashlib
import json
import struct
import subprocess
import tempfile

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/"examples/web/hybrid/models.mjs"


def public_fixture(train):
    train=Path(train).resolve()
    def run(*cmd):
        return subprocess.run([train,*map(str,cmd)],capture_output=True,check=True,timeout=30).stdout
    with tempfile.TemporaryDirectory() as d:
        rows=[list(map(float,l.split())) for l in run("data",1,0).splitlines()]
        assert len(rows)==128
        points=[[int(label),round(x,5),round(y,5)] for label,x,y in rows]
        lines=["// Public synthetic two-moons task. Regenerate via scripts/hybrid_fixture.py.",
               "export const points="+json.dumps(points,separators=(",",":"))+";"]
        for kind,w,name in [(1,3,"mlp"),(3,4,"hybrid")]:
            state=Path(d)/"state"
            model=Path(d)/"public"
            run("fit",1,kind,11,32,state)
            run("export",state,1,model)
            data=model.read_bytes()
            tag,v,n,ops,m,width,inputs,typ,blocks,count,checkpoint,layout,epoch,rng=struct.unpack_from("<4s11I2Q",data)
            assert tag==b"ANM1" and (v,n,ops,m,width,inputs,typ)==(1,len(data),1,kind,w,2,1)
            assert n==64+48*blocks+13*8+32 and count==13 and layout==65537
            assert (checkpoint,epoch,rng)==(0,0,0) and hashlib.sha256(data[:-32]).digest()==data[-32:]
            lines.append(f'export const {name}="{base64.b64encode(data).decode()}";')
        return "\n".join(lines)+"\n"


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--trainer",type=Path,required=True)
    p.add_argument("--output",type=Path)
    a=p.parse_args()
    body=public_fixture(a.trainer)
    if a.output:
        with a.output.open("x",encoding="utf-8",newline="\n") as stream: stream.write(body)
    else:
        if OUT.read_text(encoding="utf-8")!=body:
            raise SystemExit("public fixture differs, check compiler/host math and compare predictions before updating")
    print(hashlib.sha256(body.encode()).hexdigest())
