"""Translation validation of one scalar rewrite, using two checked IRs."""
import argparse
import json
import subprocess


def validate(before, after):
    def compare(n,m):
        if type(n) is not type(m):
            raise ValueError("IR value kind changed")
        if isinstance(n,list):
            if len(n)!=len(m):
                raise ValueError("changed argument or statement count")
            for x,y in zip(n,m):
                compare(x,y)
        elif isinstance(n,dict):
            if n.get("k")==16 and n["id"]!=m.get("id"):
                t=n["t"]
                literal={43:0,45:0,42:1,124:0,94:0}.get(n["op"])
                right=n["y"]
                if not (2<=t<=9 and literal is not None and n["x"]["t"]==t==right["t"]
                        and right["k"]==22 and right["v"]==literal):
                    raise ValueError("not a fixed-width integer identity")
                claims.append({"id":n["id"],"line":n.get("line"),"column":n.get("column"),
                               "type":t,"op":n["op"],"literal":literal})
                compare(n["x"],m)
                return
            if n.keys()!=m.keys():
                raise ValueError("IR fields changed")
            for k,v in n.items():
                compare(v,m[k])
        elif n!=m:
            raise ValueError("unjustified change to typed IR")
    claims=[]
    compare(before,after)
    return claims


def check(command):
    def dump(options):
        return json.loads(subprocess.check_output([command[0],"proof-ir",*options,*command[1:]],timeout=60))
    a=dump([])
    b=dump(["--fold-identities"])
    claims=validate(a,b)
    if not claims:
        raise ValueError("no identity removed")
    return {"kind":"checked-local-rewrite","claims":claims,"target":a["target"],"bits":a["bits"]}


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("command",nargs=argparse.REMAINDER,help="compiler, source and search options")
    args=p.parse_args()
    print(json.dumps(check(args.command)))
