"""Measure strict JSON parsing on the same compiler with two sysroots."""
import argparse
import json
import os
from pathlib import Path
import tempfile

from cpu import HERE, analyze, compare, checksum, dump, sample

SRC = Path(__file__).with_suffix(".aeth")


def nodes(value):
    if isinstance(value, dict):
        return 1 + sum(map(nodes, value.values()))
    return 1 + sum(map(nodes, value)) if isinstance(value, list) else 1


def cases(costs):
    if costs:
        yield "schedule", costs.read_bytes(), 6
    for width in (1, 4, 8, 16, 17, 32, 256):
        value = [{f"key{j}": i+j for j in range(width)} for i in range(2048//width)]
        yield f"rows-{width}", json.dumps(value, separators=(",", ":")).encode(), 6
    yield "inference", b'{"op":"infer","x":[[0.125,0.25],[0.75,1]]}', 2048
    yield "long", json.dumps({("x"*1024)+str(i): i for i in range(64)}).encode(), 5


def timed(binary, fixture, iterations, n):
    stdout, meta = sample([binary, fixture, iterations])
    values = [list(map(int, row.split())) for row in stdout.splitlines()]
    assert len(values)==25 and all(t>0 and seen==iterations*n for t,seen in values)
    return dict(wall_ns=[t for t,_ in values], rss_bytes=meta["rss_bytes"])


def run(a, dest):
    env = {k:v for k,v in os.environ.items() if k not in ("AETHER_PATH","AETHER_SYSROOT","AETHC")}
    timer = dest/"timer.o"
    sample([env.get("CC", "clang"), "-std=c11", "-O2", "-c", HERE/"timer.c", "-o", timer], env=env)
    builds = {}
    for name,root in [("before",a.before),("after",a.after)]:
        for backend in a.backends:
            key = name+"-"+backend
            binary = dest/key
            sample([a.compiler, "build", SRC, "--sysroot", root, "--backend", backend, "-O2",
                    "--link-object", timer, "-o", binary], env=env)
            builds[key] = dict(binary=checksum(binary), library=checksum(root/"stdlib/json.aeth"),
                               bytes=binary.stat().st_size)
    dump(dest/"context.json", dict(compiler=checksum(a.compiler),source=checksum(SRC), driver=checksum(__file__),
                                    builds=builds,pairs=a.pairs))
    results = {}
    with (dest/"raw.jsonl").open("w") as raw:
        for ix,(name,data,iters) in enumerate(cases(a.costs)):
            fixture = dest/(name+".json")
            fixture.write_bytes(data)
            count = nodes(json.loads(data))
            rows = []
            for i in range(a.pairs):
                order = list(builds)
                if (i+ix)%2:
                    order.reverse()
                cell = {k:timed(dest/k,fixture,iters,count) for k in order}
                rows.append(dict(case=name,round=i,order=order,results=cell))
                raw.write(json.dumps(rows[-1], separators=(",", ":"))+"\n")
            obs = analyze(rows,iters)
            pairs = {b:compare(obs,"before-"+b,"after-"+b) for b in a.backends}
            results[name] = dict(bytes=len(data),sha256=checksum(fixture),nodes=count,iterations=iters,
                                 stats=obs,pairs=pairs)
            dump(dest/"summary.json",results)
            print(name, *[f"{k}={v['ns']['median']:.1f}" for k,v in obs.items()], flush=True)


if __name__=="__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for opt in ("compiler","before","after","work-dir"):
        p.add_argument("--"+opt,type=Path,required=True)
    p.add_argument("--pairs",type=int,default=12)
    p.add_argument("--backends",nargs="+",choices=("llvm","c"),default=["llvm","c"])
    p.add_argument("--costs",type=Path,help="optional scheduler cost file from tests/schedule")
    args=p.parse_args()
    if not __debug__ or args.pairs%2 or not 6<=args.pairs<=40 or len(set(args.backends))!=len(args.backends):
        p.error("enable assertions, use 6..40 even rounds and distinct backends")
    args.work_dir.mkdir(parents=True,exist_ok=True)
    where=Path(tempfile.mkdtemp(prefix="json-cost-",dir=args.work_dir.resolve()))
    print(where,flush=True)
    run(args,where)
