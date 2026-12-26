"""Optional ONNX reference and native FP32 / INT8 deployment replay."""
import argparse
import json
import math
from pathlib import Path
import statistics
import struct
import subprocess
import sys
import time
from measure import ROOT,build,checksum,sample
from training import CONFIG,unpack,must_fail


def f32(v):
    return struct.unpack("<f",struct.pack("<f",v))[0]


def independent(model,rows,limit=None):
    spec=unpack(model)
    n=spec["width"]
    p=spec["weights"]
    whole=[]
    if limit is not None:
        a,b=spec["blocks"][0][-1],spec["blocks"][2][-1]
        qs=[round(z/a) for z in p[:2*n]]
        last=[round(z/b) for z in p[3*n:4*n]]
        scale=f32(limit/127)
        bias=f32(p[-1])
        def q(x): return max(-127,min(127,math.trunc(f32(x+(.5 if x>=0 else -.5)))))
    for _,x,y in rows:
        if limit is None:
            hidden=[math.tanh(x*p[i]+y*p[n+i]+p[2*n+i]) for i in range(n)]
            score=sum(v*u for v,u in zip(hidden,p[3*n:4*n]))+p[-1]
        else:
            u,v=q(f32(f32(x)/scale)),q(f32(f32(y)/scale))
            head=0
            for i in range(n):
                dot=u*qs[i]+v*qs[n+i]
                z=f32(f32(dot*f32(scale*f32(a)))+f32(p[2*n+i]))
                head+=q(f32(127*f32(math.tanh(z))))*last[i]
            score=f32(f32(head*f32(f32(b)/127))+bias)
        whole.append(1/(1+math.exp(-score)))
    return whole


def ort_check(directory,repeats):
    # Isolate interpreter/framework startup and RSS from the native benchmark.
    import numpy as np
    import onnx
    import onnxruntime as ort
    from onnx import helper, numpy_helper, TensorProto
    src=directory/"dense.onnx"
    rows=np.loadtxt(directory/"inputs.txt")[:,1:].astype(np.float32)
    checked=onnx.load(src)
    onnx.checker.check_model(checked,full_check=True)
    options=ort.SessionOptions()
    options.intra_op_num_threads=options.inter_op_num_threads=1
    start=time.perf_counter_ns()
    session=ort.InferenceSession(str(src),options,providers=["CPUExecutionProvider"])
    load=time.perf_counter_ns()-start
    runtime=[]
    for size in (1,7,128):
        feed={"features":np.ascontiguousarray(rows[:size])}
        output=session.run(None,feed)[0]
        assert output.shape==(size,1)
        if size==128:
            for _ in range(5):
                begin=time.perf_counter_ns()
                for i in range(repeats): result=session.run(None,feed)[0]
                runtime.append(time.perf_counter_ns()-begin)
                assert np.array_equal(output,result)
    # A second producer uses different value names, node names and an
    # initializer permutation. No serialization from Aether copied across.
    weights=unpack(directory/"float.anm")
    w=weights["width"]
    v=np.array(weights["weights"],dtype=np.float32)
    values={"W":v[:2*w].reshape(2,w),"b":v[2*w:3*w],"U":v[3*w:4*w].reshape(w,1),"c":v[-1:]}
    initials=[numpy_helper.from_array(values[k],k) for k in ("c","W","U","b")]
    names=["X","h","a","t","out","s","Y"]
    nodes=[helper.make_node(op,[names[j]]+([k] if k else []),[names[j+1]],name="step"+str(j))
           for j,(op,k) in enumerate(zip(["MatMul","Add","Tanh","MatMul","Add","Sigmoid"],
                                          ["W","b",None,"U","c",None]))]
    def desc(name,width):
        return helper.make_tensor_value_info(name,TensorProto.FLOAT,["N",width])
    graph=helper.make_graph(nodes,"alternate",[desc("X",2)],[desc("Y",1)],initials)
    alt=helper.make_model(graph,ir_version=8,opset_imports=[helper.make_opsetid("",17)],producer_name="helper")
    onnx.checker.check_model(alt,full_check=True)
    (directory/"alt.onnx").write_bytes(alt.SerializeToString())
    bad={}
    def variant(label,mutate):
        model=onnx.ModelProto()
        model.CopyFrom(alt)
        mutate(model)
        bad[label]=model.SerializeToString()
    variant("ir",lambda m:setattr(m,"ir_version",9))
    variant("opset",lambda m:setattr(m.opset_import[0],"version",18))
    variant("training",lambda m:m.training_info.add())
    variant("function",lambda m:m.functions.add())
    variant("node-domain",lambda m:setattr(m.graph.node[0],"domain","custom"))
    variant("custom-op",lambda m:setattr(m.graph.node[0],"op_type","Gemm"))
    variant("attribute",lambda m:m.graph.node[0].attribute.add(name="transB",i=1))
    variant("reference",lambda m:m.graph.node[2].input.__setitem__(0,"other"))
    variant("output-alias",lambda m:m.graph.node[1].output.__setitem__(0,"X"))
    variant("empty-name",lambda m:m.graph.initializer[0].ClearField("name"))
    variant("duplicate",lambda m:setattr(m.graph.initializer[0],"name","W"))
    variant("rank",lambda m:m.graph.initializer[0].dims.append(1))
    variant("shape",lambda m:m.graph.initializer[1].dims.__setitem__(1,12))
    variant("data_type",lambda m:setattr(m.graph.initializer[1],"data_type",TensorProto.DOUBLE))
    variant("missing",lambda m:m.graph.initializer[1].ClearField("raw_data"))
    variant("external",lambda m:m.graph.initializer[1].external_data.add(key="location",value="no-file"))
    variant("forbidden-location",lambda m:setattr(m.graph.initializer[1],"data_location",1))
    variant("nonfinite",lambda m:setattr(m.graph.initializer[0],"raw_data",struct.pack("<f",float("nan"))))
    variant("dynamic",lambda m:setattr(m.graph.output[0].type.tensor_type.shape.dim[0],"dim_param","B"))
    variant("bad-output",lambda m:setattr(m.graph.output[0],"name","h"))
    for k,raw in bad.items(): (directory/("invalid-"+k)).write_bytes(raw)
    print(json.dumps(dict(onnx=onnx.__version__,onnxruntime=ort.__version__,onnx_load_ns=load,
                          output=output[:,0].tolist(),repeats=repeats,runtime_ns=runtime,bad=sorted(bad))))


def run(a):
    out=a.work_dir.resolve()
    out.mkdir(parents=True,exist_ok=True)
    src=ROOT/"examples/learning"
    exe=out/"deploy"
    trainer=out/"train"
    fuzz=out/"wire"
    evidence=dict(threads=1,batch=128,warmup=1,build=build(a.compiler,src/"deploy.aeth",exe,a.backend),
                  training=build(a.compiler,src/"train.aeth",trainer,a.backend),
                  limits=dict(fp32=CONFIG["limits"]["forward_pack_fp32"],q8_dot_reference=2e-6),
                  wire_build=build(a.compiler,ROOT/"tests/regressions/learning04/interchange.aeth",fuzz,a.backend))
    raw,evidence["wire_execution"]=sample([fuzz])
    evidence["mutations"]=json.loads(raw)
    repeats=50 if a.quick else 1500
    cases=[]
    def error(x,y): return max(abs(s-t) for s,t in zip(x,y,strict=True))
    for task in [1,2]:
        fields=[]
        for split in [0,2]:
            data=sample([trainer,"data",task,split])[0]
            fields.append([list(map(float,line.split())) for line in data.splitlines()])
        train,rows=fields
        calibration=f32(max(abs(v) for row in train for v in row[1:]))
        def accuracy(y): return sum((z>=.5)==bool(t[0]) for t,z in zip(rows,y,strict=True))/len(y)
        for seed in CONFIG["seeds"][:1] if a.quick else CONFIG["seeds"]:
            name=f"{task}-mlp-{seed}"
            d=out/name
            d.mkdir(exist_ok=True)
            (d/"inputs.txt").write_bytes(data)
            state=d/"checkpoint"
            if a.models: state=a.models/(name+".anm")
            else: sample([trainer,"fit",task,1,seed,32,state])
            f64,fp,q8=[d/x for x in ("base.anm","float.anm","int.anm")]
            for i,f in enumerate((f64,fp,q8),1):
                sample([trainer,"export",state,i,f])
            base=independent(f64,rows)
            info=dict(task=task,seed=seed,repeats=repeats,accuracy64=accuracy(base),
                      sizes=[f.stat().st_size for f in (f64,fp,q8)],source=checksum(state))
            for mode,path in [("fp32",fp),("int8",q8)]:
                records=[]
                for _ in range(1 if a.quick else 5):
                    raw,meta=sample([exe,"bench",path,mode,repeats])
                    measured=json.loads(raw)
                    probs=measured.pop("probabilities")
                    assert len(probs)==128 and measured["inference_ns"]>0
                    if records: assert probs==earlier
                    earlier=probs
                    records.append(dict(process=meta,**measured))
                if mode=="int8": assert f32(records[0]["calibration"])==calibration
                expected=independent(path,rows,None if mode=="fp32" else calibration)
                diff=error(probs,expected)
                assert diff<=evidence["limits"]["fp32" if mode=="fp32" else "q8_dot_reference"],(name,mode,diff)
                info[mode]=dict(accuracy=accuracy(probs),error_vs_fp64=error(base,probs),execution=records,
                                error_vs_reference=diff,probabilities=probs)
                if mode=="fp32": assert error(base,probs)<evidence["limits"]["fp32"]
            cases.append(info)
    evidence["cases"]=cases
    d=out/"1-mlp-11"
    fp=d/"float.anm"
    other=d/"converted.anm"
    graph=d/"dense.onnx"
    sample([exe,"export",fp,graph])
    sample([exe,"import",graph,other])
    assert unpack(other)["weights"]==unpack(fp)["weights"]
    # No local dataset identity in ONNX. Never guess a test/calibration split.
    assert unpack(other)["dataset"]==0
    for mode in ("fp32","int8"):
        must_fail([exe,"bench",other,mode,"1"])
    for mode,obj in [("int8",{"rows":[[2,3]],"calibration":1}),("fp32",{"rows":[[1.,0]]})]:
        y=json.loads(sample([exe,"predict",other,mode,json.dumps(obj)])[0])
        assert y["clipped"]==(2 if mode=="int8" else 0)
    invalid=[("int8",{}),("int8",{"rows":[[1,0]]}),("fp32",{"rows":[[1]]}),
             ("int8",{"rows":[[1,0]],"calibration":0}),("fp32",{"rows":[[1,0]]*129}),
             ("fp32",{"rows":[[1e120,1]]}),("fp32",{"rows":[]}),("int4",{"rows":[[1,2]]})]
    for mode,bad in invalid: must_fail([exe,"predict",other,mode,json.dumps(bad)])
    previous=checksum(other)
    negatives={"overlong":b"\x08"+b"\x80"*10,"out_of_range":b"\x08"+b"\xff"*9+b"\x02",
               "duplicate-version":graph.read_bytes()+b"\x08\x08","nonminimal":b"\x08\x88\x00"+graph.read_bytes()[2:],
               "oversize":b"0"*65537,"zero":b"\0","empty":b""}
    for reason,blob in negatives.items():
        (d/("invalid-"+reason)).write_bytes(blob)
    if a.onnx:
        result,rss=sample([sys.executable,"-B",__file__,"--reference",d,repeats])
        ref=json.loads(result)
        diff=error(ref["output"],cases[0]["fp32"]["probabilities"])
        assert diff<evidence["limits"]["fp32"]
        sample([exe,"import",d/"alt.onnx",other])
        assert checksum(other)==previous
        evidence["ort"]=dict(**ref,max_abs=diff,process=rss)
        negatives.update(dict.fromkeys(ref["bad"]))
    for reason in negatives:
        must_fail([exe,"import",d/("invalid-"+reason),other])
        assert checksum(other)==previous
    evidence["invalid"]={"predict":len(invalid),"preserved_on_import":sorted(negatives)}
    (out/"deploy.json").write_text(json.dumps(evidence,indent=2)+"\n")
    for mode in ("fp32","int8"):
        runs=[c[mode] for c in cases]
        print(mode,len(runs),"max ref",max(r["error_vs_reference"] for r in runs),
              "vs fp64",max(r["error_vs_fp64"] for r in runs),"accuracy",statistics.mean(r["accuracy"] for r in runs),
              "batch us",statistics.median(r["inference_ns"]/repeats/1000 for c in runs for r in c["execution"]))
    if a.onnx: print("ORT max abs",evidence["ort"]["max_abs"],"rejected",len(negatives))


if __name__=="__main__":
    if sys.argv[1:2]==["--reference"]:
        ort_check(Path(sys.argv[2]),int(sys.argv[3]))
    else:
        p=argparse.ArgumentParser()
        for k in ("compiler","work-dir","models"):
            p.add_argument("--"+k,type=Path,required=k!="models")
        p.add_argument("--backend",choices=("c","llvm"),default="llvm")
        p.add_argument("--onnx",action="store_true")
        p.add_argument("--quick",action="store_true")
        run(p.parse_args())
