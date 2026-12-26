"""Offline bindings for the public AC1 headers. No per-element Python in the runtime."""
import ctypes as ct
import json
from pathlib import Path

U, I, V, P = ct.c_uint32, ct.c_int32, ct.c_uint64, ct.c_void_p
X, Y, NONE = 0xFFFFFFFF, 0xFFFFFFFD, 0xFFFFFFFE
CPU, METAL, VULKAN = 0, 1, 2
DOMAINS = ("cpu", "metal", "vulkan")
OBJECTIVES = ("latency", "throughput", "memory", "energy", "balanced", "real-time", "deterministic")
REASONS = ("ok", "unavailable", "unverified", "contract", "features", "alignment", "fusion", "policy", "cost")


def fields(s, t):
    return [(k,t) for k in s.split()]


def plain(item):
    return {k:getattr(item,k) for k,_ in item._fields_}


def array(cls, values):
    return (cls*len(values))(*values)


class Config(ct.Structure):
    _fields_ = (fields("objective flags beam hysteresis_ppm input_domain output_domain features alignment", U)
                +fields("memory_limit deadline_ns compile_divisor", V)+[("queue_ns", V*3)]
                +fields("latency_weight energy_weight memory_weight x_bytes y_bytes", V))


class Node(ct.Structure):
    _fields_ = fields("x y flags contract", U)+fields("bytes", V)


class Candidate(ct.Structure):
    _fields_ = fields("node id domain flags contract alignment features span", U)+fields(
        "ns scratch energy_pj dispatch_ns compile_ns", V)


class Transfer(ct.Structure):
    _fields_ = fields("fixed_ns ns_per_kib pj_per_kib", V)


class Choice(ct.Structure):
    _fields_ = fields("id domain span flags", U)+fields("start_ns finish_ns transfer_ns", V)


class Result(ct.Structure):
    _fields_ = fields("flags n visited pruned rejected groups transfers switches", U)+fields(
        "cost latency_ns period_ns peak energy_pj transfer_ns", V)


class Step(ct.Structure):
    _fields_ = fields("x y domain features",U)+[("kernel",I),("flags",U),("cpu",P)]


class Stats(ct.Structure):
    _fields_ = fields("scratch_bytes uploaded downloaded runs",V)+fields(
        "hosts metal vulkan commands calls dispatches",U)+[("error",I),("failed_command",U)]


class DeviceStats(ct.Structure):
    _fields_ = fields("device_id used_bytes peak_bytes uploaded_bytes downloaded_bytes passes waits transfer_submits transfer_bytes",V)+fields(
        "buffers kernels pending",U)+[("failure",I)]


class Options(ct.Structure):
    _fields_ = [("budget",V),("flags",U),("reserved",U),("metal_provider",ct.c_char_p),("vulkan_provider",ct.c_char_p)]


class Runtime:
    def __init__(self, path):
        self.path = Path(path).resolve(strict=True)
        lib = self.lib = ct.CDLL(str(self.path))
        def bind(name, restype, *args):
            fun = getattr(lib,name)
            fun.argtypes,fun.restype = args,restype
            return fun
        for x in ("acp","acd","acx"):
            if bind(x+"_abi", U)() != 1:
                raise ValueError("unsupported "+x+" ABI")
        if [ct.sizeof(x) for x in (Config,Node,Candidate,Transfer,Choice,Result,Step,Stats,DeviceStats)] != [120,24,72,24,40,80,32,64,88]:
            raise ValueError("AC1 requires a 64-bit C ABI")
        bind("acp_filter", I, P,P,U,P)
        bind("acp_plan", I, P,P,U,P,U,P,P,P,P)
        bind("acp_explain", I, P,P,U,P,U)
        bind("ac_host_features", U)
        bind("ac_host_info", I, P,U)
        bind("ac_host_time", V, P,P,P,P,V,U)
        bind("ac_host_invoke", None, P,P,P,P,V)
        bind("acb_host", V)
        bind("acd_open", P, I,ct.c_char_p,V,P,V,P)
        bind("acd_load", I, P,P,V)
        bind("acd_alloc", I, P,U,U)
        bind("acd_free", I, P,I)
        bind("acd_read", I, P,I,P,U)
        bind("acd_upload", I, P,I,P,U)
        bind("acd_submit", I, P,I,I,I,I,U)
        bind("acd_wait", I, P)
        bind("acd_stats", I, P,P)
        bind("acd_close", None, P)
        bind("acx_prepare", P, P,U,U,V,V,P,P,P)
        bind("acx_run", I, P,P,P,P,V)
        bind("acx_close", None, P)
        bind("acx_stats", I, P,P)
        bind("acb_open", P, P,V,P,P)
        bind("acb_run", I, P,P,P,P,V)
        bind("acb_repeat", I, P,P,P,P,V,U)
        bind("acb_close", None, P)
        bind("acb_selection", I, P,P)
        bind("acb_stats", I, P,P)
        self.hardware = self.info()

    def info(self):
        out = ct.create_string_buffer(2048)
        n = self.lib.ac_host_info(out,len(out))
        if n<=0 or n!=len(out.value):
            raise ValueError("hardware query failed")
        info=json.loads(out.value)
        if info["feature_bits"]!=self.lib.ac_host_features():
            raise ValueError("inconsistent runtime features")
        info["host_tag"]=self.lib.acb_host()
        return info

    def plan(self, config, nodes, candidates, transfers, previous=None):
        count=len(nodes)
        if not 1<=count<=128 or not 1<=len(candidates)<=1024 or len(transfers)!=9:
            raise ValueError("plan exceeds AC1 graph, candidate or transfer bounds")
        if previous is not None and len(previous)!=count:
            raise ValueError("bad previous selection length")
        graph=array(Node,nodes)
        result=Result()
        out=(Choice*count)()
        rc=self.lib.acp_plan(ct.byref(config),graph,count,array(Candidate,candidates),len(candidates),
            array(Transfer,transfers),None if previous is None else array(U,previous),out,ct.byref(result))
        if rc:
            raise ValueError("acp_plan failed (%d) for %s"%(rc,OBJECTIVES[config.objective]))
        buf=ct.create_string_buffer(32768)
        if self.lib.acp_explain(ct.byref(result),out,count,buf,len(buf))<0:
            raise ValueError("planner could not describe its own result")
        return dict(totals=plain(result),steps=[plain(x) for x in out],explanation=buf.value.decode())
