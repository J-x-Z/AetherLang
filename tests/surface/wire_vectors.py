"""Independent, language-neutral byte cases for SurfaceCommitV1."""
import argparse
import hashlib
import json
from pathlib import Path
import struct

FIXED = struct.Struct("<4Q10I")
REGION = struct.Struct("<iiII")
HEADER = struct.Struct("<4sIIHBBIIQQQII")
SESSION = 0x876543210ABCDEF1
SURFACE = 0xFEDCBA9800000001
BASE = (SESSION, 1, SURFACE, 0xABCDEF0187654321, 3, 4,
        1280, 720, 1920, 1080, 180, 0, 0, 0)


def envelope(data):
    return HEADER.pack(b"APR1", len(data) + HEADER.size, 826495809, 1, 3, 0, 1,
                       FIXED.size, 0, 0, 0, 0, 0) + data


def cases():
    assert (HEADER.size, FIXED.size, REGION.size) == (56, 72, 16)
    valid = {}
    invalid = {}

    def commit(rects=(), **changes):
        values = list(BASE)
        values[12] = len(rects)
        for field, value in changes.items():
            values[int(field[1:])] = value
        return FIXED.pack(*values) + b"".join(REGION.pack(*rect) for rect in rects)

    valid["empty"] = commit()
    valid["edges"] = commit([(0, 0, 640, 64), (1919, 1079, 1, 1)], f1=3)
    valid["rotated_full"] = commit(f1=4, f11=7, f13=1)
    valid["tiles"] = commit([(i * 30, 0, 30, 1080) for i in range(64)], f1=5)
    valid["detach"] = FIXED.pack(SESSION, 6, SURFACE, 0, 3, *([0] * 8), 2)
    valid["last"] = commit([(2147483647, 0, 2147483648, 1)],
                           f1=2**64-1, f4=2**32-1, f8=2**32-1)
    for i, field in enumerate(("session", "serial", "surface", "buffer", "generation",
                               "buffer_generation", "logical_width", "logical_height",
                               "pixel_width", "pixel_height", "scale")):
        invalid["zero_" + field] = commit(**{"f" + str(i): 0})
    invalid.update(truncated=commit()[:-1], trailing=commit()+b"\0",
                   count=commit(f12=1), excessive=commit([(0,0,1,1)]*65),
                   bad_transform=commit(f11=8), flags=commit(f13=4),
                   both=commit(f13=3), attached_detach=commit(f13=2),
                   dirty_detach=valid["detach"][:40]+b"\1"+valid["detach"][41:],
                   dirty_full=commit([(0,0,1,1)], f13=1))
    for name, rect in (("negative_x", (-1,0,1,1)), ("negative_y", (0,-1,1,1)),
                       ("wide", (1919,0,2,1)), ("tall", (0,1079,1,2)),
                       ("wrap_x", (100,0,2**32-1,1)), ("wrap_y", (0,100,1,2**32-1)),
                       ("zero_w", (0,0,0,1)), ("zero_h", (0,0,1,0))):
        invalid[name] = commit([(0,0,1,1), rect])
    return valid, invalid


def write(output):
    output.mkdir(parents=True)
    documents = []
    for ok, group in zip((True, False), cases()):
        for name, data in group.items():
            path = ("valid-" if ok else "invalid-") + name + ".bin"
            (output / path).write_bytes(data)
            documents.append(dict(file=path, bytes=len(data), valid=ok,
                                  sha256=hashlib.sha256(data).hexdigest()))
            if ok:
                (output / (name + ".apr")).write_bytes(envelope(data))
    document = dict(schema="SurfaceCommitV1", endian="little", fixed_bytes=72,
                    description="Stateless wire checks only. Resource limits, session and "
                                "monotonicity are checked after structural validation.",
                    cases=documents)
    (output / "cases.json").write_text(json.dumps(document, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    write(parser.parse_args().output)
