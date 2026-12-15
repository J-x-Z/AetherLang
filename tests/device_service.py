"""Check GPU-only control, the CPU replay and an independent arithmetic oracle."""
import argparse
import ctypes
import random
import struct
from device_support import ROOT, Tools, options, cpu_dispatch

U, F = ctypes.c_uint32, ctypes.c_float
MASK = (1 << 32) - 1


def checksum(seed):
    total = 0
    for lane in range(64):
        x = (seed ^ lane * 2654435769) & MASK
        x = (x ^ (x >> 16)) * 2146121005 & MASK
        x = (x ^ (x >> 15)) * 2221713035 & MASK
        total ^= x ^ (x >> 16)
    return total


def expected(root, seed, word):
    h = checksum(seed)
    path = h & 1
    value = h ^ word
    for child in range(1, 2+path):
        d = checksum(h ^ (child * 2246822519))
        value ^= ((d << 7) & MASK) | (d >> 25) if path else d
    return [91, root, 0, (value * 16777619 & MASK) ^ seed, h, path, 1+path, word]


def reference(lib, word):
    # Two inputs differ by one bit, the third uses a stale vQPU sensor.
    groups = 3
    board, mail, trace, q, sense = buf = [(U*(n*groups))() for n in (256,64,256,640)] + [(F*96)()]
    for i in range(groups):
        b, k = i*256, i*640
        board[b:b+8] = [1,1,700,4,1,1,2,1]
        board[b+16:b+18] = [91,2]
        board[b+192:b+200] = [i,3,3,0,12648430,0,0,0]
        q[k] = 102
        q[k+12:k+14] = [31,5]
        q[k+21] = 2
        q[k+24:k+26] = [5,1 if i == 2 else 2]
        sense[32*i] = 1
    cpu_dispatch(lib, 83012, buf, groups)
    for i in range(groups):
        b, m = i*256, i*64
        assert list(mail[m:m+16]) == list(struct.unpack("<16I", struct.pack(
            "<4s15I", b"ABUS", 1,64,2,700,4,1,1,1,0,4,2,1,0,0,0)))
        assert board[b+26] == board[b+25] == 1 and board[b+64] == 3
        mail[m+16:m+33] = mail[m:m+14] + [0,4,word]
    cpu_dispatch(lib, 83012, buf, groups)
    traces = {}
    for i in range(groups):
        b, k = i*256, i*640
        assert board[b+25] == 2 and board[b+13] == 0
        assert board[b+32:b+40] == expected(1, 12648430, 0)
        if i == 2:
            assert board[b+42] == 4 and q[k+17] == 0
            continue
        assert board[b+40:b+48] == expected(0,i,word)
        assert q[k+17:k+20] == [1+(word&1),5,2]
        traces[i] = [trace[j:j+4] for j in range(b,b+board[b+11]*4,4)]
    assert traces[0] != traces[1] and len(traces[0]) == 8 and len(traces[1]) == 9
    return traces


def rows(s, name):
    return [list(map(int,line.split()[1:])) for line in s.splitlines() if line.startswith(name+" ")]


def main():
    p = argparse.ArgumentParser()
    options(p)
    args = p.parse_args()
    t = Tools(args)
    source = "runtime/device/scheduler.aeth"
    word = random.Random(92).getrandbits(32)
    file = t.out/"grant"
    file.write_bytes(struct.pack("<I",word)+b"out of bounds")
    traces = reference(t.kernel(source, "cpu")[0], word)
    if not t.device:
        print("PASS CPU scheduler, replay, 3 shards, stale observation rejected")
        return
    compiler = t.out/"qisac"
    t.build("src_aether/core/qisac.aeth",compiler,args.backends[0],False)
    scheduler = t.kernel(source)[0]
    vqpu = t.kernel("runtime/device/vqpu.aeth")[0]
    for i, theta in enumerate(("0.4","2.4")):
        t.run([compiler,"build",ROOT/"examples/vqpu/dispatch.aeth",t.out/f"{i}.aqi",theta])
    for backend in args.backends:
        host = t.out/f"schedule-{backend}"
        t.build("tests/regressions/devbus/schedule.aeth",host,backend)
        for seed, angle in ((0,0),(1,0),(1,1)):
            s = t.run([host,t.provider,vqpu,t.device,scheduler,file,t.out/f"{angle}.aqi","one" if seed else "zero"])
            bit = (word&1)^angle
            assert f"progress=1 signal={bit+1} state=103 bits={bit*3} submits=5 passes=9 io=1 bytes=64 fault=0" in s
            assert rows(s,"done") == [expected(1,12648430,0),expected(0,seed,word)]
            assert rows(s,"trace") == traces[seed]
            if not seed:
                assert "completed=54 retries=1 stale=4 reads=2" in s
                assert "cancel race=2 active=1 reused=ok" in s
                assert rows(s,"shard") == [[i, expected(0,i*13331+883,0)[3] ^
                                             expected(1,i*379+173,0)[3]] for i in range(16)]
            assert " used=0" in s
        print("PASS",t.device,backend,"device branches, file reply, quantum response, 16 concurrent shards and recovery")


if __name__ == "__main__":
    main()
