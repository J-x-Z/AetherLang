"""AQP1 wire helpers and the checked, bound portable circuit language."""

import json
import math
import re
import struct
from pathlib import Path

HERE = Path(__file__).resolve().parent
REQUEST = struct.Struct("<8IQdQQ")
GATE = struct.Struct("<iIIId")
REPLY = struct.Struct("<IIIiIIQQ8I32s32s256s")
FRAME = struct.Struct("<4sIII")
MAGIC = 0x31505141
OPERATIONS = ("", "h", "x", "y", "z", "rx", "ry", "rz", "cx", "cz", "swap")
CLIFFORD = {"h", "x", "y", "z", "s", "sdg", "cx", "cz", "swap"}
DYNAMIC = {"mz", "reset"}
ROTATION = {"rx", "ry", "rz"}
FEATURES = (
    "fp64_state",
    "quake",
    "template",
    "shots",
    "flip_x",
    "gpu",
    "legacy",
    "mid_measure",
    "feedback",
    "density",
    "gradient",
    "qasm3",
    "qir",
    "detectors",
    "steps",
    "extension",
    "reset",
    "import_state",
    "adjoint",
    "noise",
)
MAX_INPUT = 1 << 20
MAX_OUTPUT = 1 << 24


class Failure(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def require(ok, why, status=1):
    if not ok:
        raise Failure(status, why)


def integer(x, lo, hi, name):
    require(type(x) is int and lo <= x <= hi, f"{name} must be an integer in [{lo}, {hi}]")
    return x


def number(x, name="angle"):
    require(type(x) in (int, float) and math.isfinite(x), f"{name} must be finite")
    return float(x)


def strict_json(data):
    def obj(pairs):
        d = dict(pairs)
        require(len(d) == len(pairs), "duplicate field", 43)
        return d

    def bad(x):
        raise Failure(43, f"invalid constant {x}")

    try:
        return json.loads(
            data.decode("utf8"),
            parse_constant=bad,
            object_pairs_hook=obj,
            parse_float=lambda x: number(float(x), "JSON number"),
        )
    except (ValueError, RecursionError, OverflowError) as error:
        raise Failure(43, f"invalid JSON: {error}") from error


def dump(value):
    return json.dumps(value, allow_nan=False, ensure_ascii=True, separators=(",", ":")).encode()


def fields(x, mandatory, optional=()):
    require(isinstance(x, dict), "object expected")
    require(set(mandatory) <= set(x), f"missing fields {sorted(set(mandatory) - set(x))}")
    require(
        set(x) <= set(mandatory) | set(optional),
        f"unsupported fields {sorted(set(x) - set(mandatory) - set(optional))}",
        42,
    )


def features(manifest):
    return sum(1 << FEATURES.index(f) for f in set(manifest["features"]))


def gate_mask(manifest):
    return sum(1 << i for i, g in enumerate(OPERATIONS) if g in manifest["gates"])


def program_n(n, manifest):
    return integer(n, 1, manifest["max_qubits"], "qubits")


def decode_gates(data, n, manifest):
    require(len(data) % GATE.size == 0, "invalid gate records", 43)
    gates = []
    for op, a, b, pad, theta in GATE.iter_unpack(data):
        integer(op, 1, 10, "opcode")
        require(pad == 0 and math.isfinite(theta), "invalid gate record")
        g = {"op": OPERATIONS[op], "q": [b, a] if op >= 8 else [a]}
        if 5 <= op <= 7:
            g["angle"] = theta
        gates.append(g)
    return checked({"qubits": n, "gates": gates}, manifest)


def checked(source, manifest):
    fields(source, ["qubits", "gates"], ["parameters", "bits"])
    n = program_n(source["qubits"], manifest)
    bits = integer(source.get("bits", 0), 0, 16, "bits")
    params = source.get("parameters", {})
    require(isinstance(params, dict) and len(params) <= 256, "invalid parameters")
    for k, v in params.items():
        require(re.fullmatch(r"p[0-9]{1,3}", k), "expected p0 to p999")
        number(v)
    gates = source["gates"]
    require(type(gates) is list and len(gates) <= 65536, "invalid gate list")
    assigned, used = set(), set()
    for pos, g in enumerate(gates):
        fields(g, ["op", "q"], ["angle", "bit", "when"])
        op, q = g["op"], g["q"]
        require(isinstance(op, str) and op in manifest["gates"], f"gate {pos} unsupported: {op}", 42)
        arity = 2 if op in {"cx", "cz", "swap"} else 1
        require(type(q) is list and len(q) == arity, f"gate {pos} arity")
        for i in q:
            integer(i, 0, n - 1, "wire")
        require(len(set(q)) == arity, f"gate {pos} aliases a wire")
        require(("angle" in g) == (op in ROTATION), f"gate {pos} angle")
        if op in ROTATION:
            if type(g["angle"]) is str:
                require(g["angle"] in params, f"unbound parameter at gate {pos}")
                used.add(g["angle"])
            else:
                number(g["angle"])
        require(("bit" in g) == (op == "mz"), f"gate {pos} classical destination")
        if "when" in g:
            require("feedback" in manifest["features"] and op not in DYNAMIC, "conditional operation", 42)
            w = g["when"]
            require(type(w) is list and len(w) == 2, "condition requires bit and value")
            require(integer(w[0], 0, bits - 1, "condition") in assigned, "read of undefined bit")
            integer(w[1], 0, 1, "condition value")
        if op == "mz":
            bit = integer(g["bit"], 0, bits - 1, "destination")
            require(bit not in assigned, "write-once bit already measured")
            assigned.add(bit)
    require(len(assigned) == bits, "each result bit must be measured exactly once")
    require(set(params) == used, "unused parameter")
    return dict(qubits=n, bits=bits, gates=gates, parameters=params)


def angle(gate, program):
    a = gate["angle"]
    return float(program["parameters"][a] if isinstance(a, str) else a)


def unitary(program):
    require(
        all(g["op"] not in DYNAMIC and "when" not in g for g in program["gates"]),
        "requires a unitary circuit",
        42,
    )


def pure(values, n):
    data = bytearray()
    total = 0.0
    for v in values:
        z = complex(v)
        data.extend(struct.pack("<dd", z.real, z.imag))
        total += z.real * z.real + z.imag * z.imag
    require(len(data) == 16 << n and abs(total - 1.0) <= 1e-9, "bad state norm or size", 44)
    return bytes(data)


def counts(bins, width, shots):
    require(len(bins) == 1 << width and sum(bins) == shots and min(bins) >= 0, "bad histogram", 44)
    return struct.pack(f"<{len(bins)}Q", *bins)


def shot_count(x, manifest):
    return integer(x, 1, manifest["max_shots"], "shots")


def histogram(rows, width):
    result = [0] * (1 << width)
    for row in rows:
        require(len(row) == width, "invalid measurement width", 44)
        result[sum(int(bit) << i for i, bit in enumerate(row))] += 1
    return result


def as_frame(meta, blob=b""):
    data = dump(meta)
    require(
        len(data) <= MAX_INPUT and len(data) + len(blob) + 16 <= MAX_OUTPUT, "extension result too large", 3
    )
    return FRAME.pack(b"AQX1", 1, len(data), len(blob)) + data + blob


def read_frame(frame):
    require(len(frame) >= 16, "truncated extension reply", 43)
    magic, version, n, size = FRAME.unpack_from(frame)
    require(
        magic == b"AQX1" and version == 1 and n <= MAX_INPUT and 16 + n + size == len(frame),
        "invalid extension reply",
        43,
    )
    return strict_json(frame[16 : 16 + n]), frame[16 + n :]
