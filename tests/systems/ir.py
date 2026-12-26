"""Exercise packed fields, effect preservation, mapped pages and overlap admission."""
from support import Check, EXAMPLES, TESTS, options
import csv
import hashlib
import json
from pathlib import Path


def replay(t, libs, captures):
    # Extract aggregate reservations only. These traces do not associate
    # CREATE with resource IDs, GPU completions, pins or native lifetimes.
    results=[]
    src=t.out/"admit.c"
    src.write_text("""#include "asys_region.h"
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
int main(int argc,char **argv){
    if(argc!=9)return 1;
    uint64_t v[8];
    for(int i=0;i<8;i++)v[i]=strtoull(argv[i+1],NULL,10);
    ASWindow w={v[0],v[1],v[2],v[3],16384,(uint32_t)v[7]};
    ASRequest q={v[4],0,v[5],(uint32_t)v[6],0};
    ASDecision d;
    if(asys_admit(&w,&q,&d))return 2;
    printf("%u,%" PRIu64 ",%" PRIu64,d.action,d.projected,d.extra);
}
""")
    exe=t.out/"admit"
    t.run(*t.cc,src,*libs,"-o",exe)
    for capture in captures:
        raw=capture.read_bytes()
        trace=json.loads(raw)
        assert trace["schema"]=="cocoa-way.g2.resources.v1"
        cfg=trace["bridge_1080p_policy"]
        req=trace["turnover_model"]
        values=[cfg[k] for k in ("aperture_bytes","base_bytes","turnover_bytes","blob_bytes")]
        assert req["acknowledged_bytes"]==req["mapped_bytes"]
        values += [req["mapped_bytes"],req["request_bytes"]]
        assert all(type(x)==int and 0<=x<2**64 for x in values)
        decisions=[]
        for eligible,slots in [(0,1),(1,0),(1,1)]:
            a,n,extra=map(int,next(csv.reader([t.run(exe,*values,eligible,slots)])))
            assert (n,extra)==(req["projected_bytes"],req["over_base_bytes"])
            assert a==(1 if eligible and slots else 2)
            decisions.append(a)
        results.append(dict(source_sha256=hashlib.sha256(raw).hexdigest(), after_metal=req["after_metal"],
                            code=req["observed_reply_code"], projected=n,extra=extra,
                            actions=decisions, not_captured=trace["not_captured"]))
    return results


def main():
    p=options(__doc__)
    p.add_argument("--trace",type=Path,action="append")
    args=p.parse_args()
    t=Check(args)
    results={}
    for b in t.backends:
        libs=[t.library("ir","sys_ir",b), t.library("region","sys_region",b), t.library("pool","gfx_pool",b)]
        checks={}
        for path in (TESTS/"ir.c",EXAMPLES/"region.c"):
            exe=t.out/(path.stem+"-"+b)
            t.run(*t.cc,path,*libs,"-o",exe)
            checks[path.stem]=json.loads(t.run(exe))
        if args.trace:
            checks["traces"]=replay(t,libs,args.trace)
        results[b]=checks
    assert len({json.dumps(a,sort_keys=True) for a in results.values()})==1
    t.save("ir",results)


if __name__=="__main__":
    main()
