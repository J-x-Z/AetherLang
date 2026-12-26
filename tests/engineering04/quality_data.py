"""Deterministic, bounded inputs and independent reference results for quality.py."""

from collections import deque
import hashlib
import math
import random
import struct


def arithmetic(seed, count):
    rng = random.Random(seed)
    lines = [
        'extern "C" { fn printf(fmt:*u8,...)->i32; }',
        'fn same<T>(x:T)->T {return x;}',
        'fn mix(start:u32,data:[u32;4])->u32 {',
        '    let mut x:u32=start;let mut i:u32=0;',
        '    while i<4 {',
        '        if (x&1)==0 {x=(x*31+data[i])&16777215;}',
        '        else {x=((x^data[i])*17+5)&16777215;}',
        '        i+=1;',
        '    }',
        '    return same(x);',
        '}',
        'fn main()->i32{',
    ]
    answers = []
    for _ in range(count):
        x = rng.randrange(1 << 24)
        xs = [rng.randrange(1 << 16) for _ in range(4)]
        lines.append('    printf("%%u\\n",mix(%d,[%s]));' % (x, ",".join(map(str, xs))))
        for y in xs:
            x = (31 * x + y if x % 2 == 0 else (x ^ y) * 17 + 5) % (1 << 24)
        answers.append(str(x))
    return ("\n".join(lines) + "\nreturn 0;\n}\n").encode(), ("\n".join(answers) + "\n").encode()


def frontend(root, seed, count):
    base = root / "tests/regressions"
    sources = ["bootstrap/block_values.aeth", "bootstrap/generic_values.aeth",
               "debug04/step.ath", "bootstrap/literal_control_flow.aeth", "quality04/literal_tail.aeth"]
    corpus = [(base / path).read_bytes() for path in sources]
    for name, data in zip(sources, corpus):
        yield name.split("/")[-1], data, True
    for name, text in [
        ("parse", "fn main()->i32 { return (1+; }"),
        ("lex", 'fn main()->i32 {let s:*u8="unfinished;}'),
        ("type", "fn main()->i32 {return true;}"),
        ("mutable", "fn main()->i32 {let x:i32=3;x+=1;return x;}"),
        ("unknown", "fn main()->i32 {return absent;}"),
        ("generic", "fn keep<T>(x:T)->T{return x;}fn main()->i32{return keep(false);}"),
    ]:
        yield name + ".aeth", text.encode(), False
    rng = random.Random(seed)
    for i in range(count):
        index = i % 3
        data = corpus[index]
        j = rng.randrange(len(data))
        k = j + rng.randrange(1, 12)
        token = rng.choice([b"?", b"(", b"}", b"\n", b"0", b"#", b"true", b"/*", b"->"])
        op = i % 4
        if op == 0:
            changed = data[:j] + data[k:]
        elif op == 1:
            changed = data[:j] + token + data[j:]
        elif op == 2:
            changed = data[:j] + token + data[k:]
        else:
            other = rng.choice(corpus[:4])
            start = rng.randrange(len(other))
            changed = data[:j] + other[start:start + 9] + data[j:]
        yield f"mutate-{i:04d}." + sources[index].rsplit(".", 1)[-1], changed, None


def seal(payload):
    return bytes(payload) + hashlib.sha256(payload).digest()


def model(seed, dtype, resume):
    """Independent ANM1 writer for one MLP schema, including an AdamW state."""
    rng = random.Random(seed)
    width = rng.randrange(1, 13)
    blocks = [(b"dense.weight", 1, 2, width), (b"dense.bias", 2, 1, width),
              (b"head.weight", 9, 1, width), (b"head.bias", 10, 1, 1)]
    entries = bytearray()
    values = []
    for name, role, rows, cols in blocks:
        scale = 1 / 128 if dtype == 3 else 1.0
        entries += struct.pack("<16s6Id", name, role, len(values), rows, cols, 1, 1, scale)
        values.extend(rng.randrange(-127, 128) for _ in range(rows * cols))
    n = len(values)
    fmt = {1: "d", 2: "f", 3: "b"}[dtype]
    data = struct.pack(f"<{n}{fmt}", *(values if dtype == 3 else [v / 128 for v in values]))
    state = b""
    if resume:
        state = struct.pack("<QddII", 4, .5, .75, 2, 1) + struct.pack("<dd", -.125, .25) * n
    length = 64 + len(entries) + len(data) + len(state) + 32
    header = struct.pack("<4s11I2Q", b"ANM1", 1, length, 1, 1, width, 2, dtype, len(blocks), n,
                         int(resume), 1 | 7 << 16, 2 if resume else 0, 345 if resume else 0)
    return seal(header + entries + data + state)


def fp64_payload(raw):
    _, _, _, _, _, _, _, dtype, blocks, count, *_ = struct.unpack_from("<4s11I2Q", raw)
    cursor = 64 + 48 * blocks
    result = bytearray()
    fmt = {1: "d", 2: "f", 3: "b"}[dtype]
    for index in range(blocks):
        _, _, offset, rows, cols, _, _, scale = struct.unpack_from("<16s6Id", raw, 64 + 48 * index)
        assert len(result) == offset * 8
        items = rows * cols
        values = struct.unpack_from(f"<{items}{fmt}", raw, cursor)
        result += struct.pack(f"<{items}d", *(x * scale for x in values))
        cursor += struct.calcsize(fmt) * items
    assert len(result) == count * 8
    return bytes(result)


def models(seed, count):
    valid = [model(seed, dtype, False) for dtype in (1, 2, 3)]
    checkpoint = model(seed, 1, True)
    for i, raw in enumerate(valid):
        yield f"public-{i}", "model", raw, True
    yield "checkpoint", "resume", checkpoint, True
    yield "checkpoint-readonly", "model", checkpoint, True
    yield "public-resume", "resume", valid[0], False
    for i in [0, 4, 63, 95, 255, len(valid[0]) - 1]:
        yield f"truncate-{i}", "model", valid[0][:i], False
    yield "excess", "model", valid[0] + b"\0", False
    yield "limit-exceeded", "model", valid[0].ljust(8193, b"\0"), False
    # A fresh checksum exercises semantic validation after the integrity check.
    for offset, fmt, invalid in [
        (0, "I", 0), (4, "I", 2), (12, "I", 2), (20, "I", 13), (24, "I", 0),
        (28, "I", 7), (32, "I", 0xffffffff), (36, "I", 0xffffffff), (40, "I", 2),
        (44, "I", 0), (48, "Q", 1), (64, "B", 0), (84, "I", 1), (88, "I", 0),
        (96, "I", 0), (100, "I", 2), (104, "d", math.nan), (256, "d", math.inf),
    ]:
        body = bytearray(valid[0][:-32])
        struct.pack_into("<" + fmt, body, offset, invalid)
        yield f"field-{offset}", "model", seal(body), False
    bad_i8 = bytearray(valid[2][:-32])
    bad_i8[256] = 128
    yield "int8-reserved", "model", seal(bad_i8), False
    bad_moment = bytearray(checkpoint[:-32])
    struct.pack_into("<d", bad_moment, len(bad_moment) - 8, -1.)
    yield "optimizer-variance", "resume", seal(bad_moment), False
    rng = random.Random(seed ^ 7231)
    for i in range(count):
        if i % 2:
            yield f"generated-{i}", "model", model(rng.getrandbits(32), rng.randrange(1, 4), False), True
        else:
            data = bytearray(rng.choice(valid))
            data[rng.randrange(len(data))] ^= 1 << rng.randrange(8)
            yield f"damage-{i}", "model", bytes(data), False


def qisa(words, angles):
    length = 32 + 24 * len(words) + 8 * len(angles)
    header = struct.pack("<4s7I", b"AQI1", 1, length, 1, 1, len(words), len(angles), 0)
    code = b"".join(struct.pack("<4I", *w) for w in words)
    locations = b"".join(struct.pack("<II", i + 1, 1) for i in range(len(words)))
    return header + code + struct.pack(f"<{len(angles)}d", *angles) + locations


def quantum(seed, count):
    # ALLOC, INIT, RY, measure, conditional branch, reset, release, END.
    words = [(11, 0, 0, 0), (12, 0, 0, 0), (6, 0, 0, 0), (13, 0, 0, 0),
             (14, 0, 1, 6), (1, 0, 0, 0), (16, 0, 0, 0), (17, 0, 0, 0), (20, 0, 0, 0)]
    raw = qisa(words, [.25])
    yield "branch", raw, True
    for n in (0, 1, 31, 32, 33, len(raw) - 1):
        yield f"truncate-{n}", raw[:n], False
    yield "extra", raw + b"\0", False
    yield "nonfinite", qisa(words, [math.nan]), False
    for pos, replacement in enumerate((0, 2, 32, 32, 33, 65537, 65537, 1)):
        changed = bytearray(raw)
        struct.pack_into("<I", changed, pos * 4, replacement)
        yield f"header-{pos}", bytes(changed), False
    for pos, word in [(0, (0, 0, 0, 0)), (1, (11, 0, 0, 0)), (2, (6, 0, 0, 1)),
                      (3, (18, 0, 0, 0)), (4, (14, 0, 1, 9)), (5, (8, 0, 0, 0)),
                      (6, (18, 0, 0, 0)), (7, (18, 0, 0, 0)), (8, (15, 8, 0, 0))]:
        changed = words.copy()
        changed[pos] = word
        yield f"word-{pos}", qisa(changed, [.25]), False
    rng = random.Random(seed ^ 131)
    for i in range(count):
        if i % 2 == 0:
            gates = [(rng.randrange(1, 5), 0, 0, 0) for _ in range(rng.randrange(10))]
            yield f"gates-{i}", qisa(words[:2] + gates + words[2:], [rng.uniform(-3, 3)]), True
        else:
            changed = bytearray(raw)
            changed[rng.randrange(len(changed))] ^= 1 << rng.randrange(8)
            yield f"mutate-{i}", bytes(changed), None


def channel(seed, count):
    rng = random.Random(seed ^ 351)
    for i in range(count):
        data = bytes(rng.randrange(255) for _ in range(160)) + b"\xff" + bytes(range(40))
        if i == 0:
            data = bytes(range(0, 40, 2)) + bytes(range(1, 42, 2)) + data
        queue = deque()
        closed = False
        expected = bytearray()
        for op in data:
            if op == 255:
                closed = True
                answer = 131
            elif op % 2 == 0:
                if closed or len(queue) == 7:
                    answer = 163 if closed else 162
                else:
                    queue.append(op // 2)
                    answer = 130
            elif queue:
                answer = queue.popleft()
            else:
                answer = 163 if closed else 161
            expected.extend((answer, len(queue)))
        yield f"fifo-{i}", data, bytes(expected)
