"""A signed public index, ordinary CMS chunks and two generations in one trusted store.

Private inputs are disposable and travel over pipes only. Tests use generated
non-sensitive bytes, never application files, system identities, or credentials.
"""
import argparse
import concurrent.futures
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engineering04"))
from measure import ROOT, checksum
from provider import Rig

CHUNK = 1 << 20
LIMIT = 32 << 30


def framed(*keys):
    return b"".join(len(k).to_bytes(2, "big") + k for k in keys)


class Fixtures(Rig):
    def __init__(self, directory, openssl, program, pipe_peer=None):
        super().__init__(directory, openssl, program)
        self.pipe_peer = pipe_peer

    def generate(self, alg, label):
        key = self.tool("genpkey", "-algorithm", alg, "-outform", "DER")
        pub = self.tool("pkey", "-inform", "DER", "-outform", "DER", "-pubout", data=key)
        (self.w / label).write_bytes(pub)
        return key

    def recipient(self, label="recipient"):
        if not self.pipe_peer:
            return super().recipient(label)
        key = self.generate("ML-KEM-768", label + ".pub")
        cert = self.call(self.pipe_peer, "cert", label + ".pub")
        (self.w / (label + ".der")).write_bytes(cert)
        return key

    def decrypt_fixture(self, private):
        if self.pipe_peer:
            return self.call(self.pipe_peer, "open", "part.cms", data=private)
        return self.tool("cms", "-decrypt", "-inform", "DER", "-binary", "-in", "part.cms",
                         "-inkey", "/dev/stdin", "-keyform", "DER", data=private)

    def sign_inventory(self, signer):
        if self.pipe_peer:
            return self.call(self.pipe_peer, "sign", "inventory", data=signer)
        return self.tool("pkeyutl", "-sign", "-rawin", "-inkey", "/dev/stdin", "-keyform", "DER",
                         "-in", "inventory", data=signer)


def data_file(path, n):
    # 251 KiB repeating period. Non-multiple of the stream chunk length.
    pattern = bytes(range(251)) * 1024
    with path.open("wb") as f:
        while n:
            n -= f.write(pattern[:n])


def inventory(r, n, table, gen=1, audience="local.pub"):
    obj = dict(format="aether.stream.1", id=17, kind=3, generation=gen, length=n, chunk=CHUNK,
               recipient=checksum(r.w / audience), index_sha256=hashlib.sha256(table).hexdigest())
    # This is the signed wire representation. Never translate LF to CRLF.
    (r.w / "inventory").write_bytes((json.dumps(obj, separators=(",", ":")) + "\n").encode("ascii"))


def audit(r, db, private, n, gen=1, audience="local.pub", issuer="issuer.pub"):
    with contextlib.closing(sqlite3.connect(db)) as c:
        assert c.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        (table, sig), = c.execute("SELECT digests,sig FROM stream_head WHERE id=17").fetchall()
        inventory(r, n, table, gen, audience)
        (r.w / "sig").write_bytes(sig)
        r.tool("pkeyutl", "-verify", "-rawin", "-inkey", issuer, "-pubin", "-keyform", "DER",
               "-in", "inventory", "-sigfile", "sig")
        assert len(table) == 32 * ((n + CHUNK - 1) // CHUNK)
        assert c.execute("SELECT count(*) FROM stream_body").fetchone()[0] == len(table) // 32
        with (r.w / "data").open("rb") as f:
            for i, (generation, part, der) in enumerate(c.execute(
                    "SELECT generation,part,record FROM stream_body ORDER BY part")):
                assert generation == gen and part == i
                assert hashlib.sha256(der).digest() == table[i * 32:(i + 1) * 32]
                (r.w / "part.cms").write_bytes(der)
                raw = r.decrypt_fixture(private)
                assert raw == f.read(CHUNK)
            assert not f.read(1)
        return table


def broken_inputs(r, db, n, signer, reject):
    """Check ordinary corrupt, incomplete and incorrectly assembled inputs."""
    alt = r.w / "damaged"
    with contextlib.closing(sqlite3.connect(db)) as src, contextlib.closing(sqlite3.connect(alt)) as other:
        def variant(label, rc, query, args=()):
            src.backup(other)
            with other:
                other.execute(query, args)
            reject(alt, label, rc)

        last = (n - 1) // CHUNK
        assert last >= 2
        variant("signature", 64, "UPDATE stream_head SET sig=zeroblob(64)")
        variant("index", 64, "UPDATE stream_head SET digests=zeroblob(length(digests))")
        variant("generation", 64, "UPDATE stream_head SET generation=4")
        variant("zero length", 65, "UPDATE stream_head SET length=0")
        variant("too large", 65, "UPDATE stream_head SET length=?", (LIMIT + 1,))
        variant("invalid kind", 67, "UPDATE stream_head SET kind=4")
        variant("missing last", 66, "DELETE FROM stream_body WHERE part=?", (last,))
        variant("extra part", 66, "INSERT INTO stream_body SELECT id,generation,?,record FROM stream_body "
                "WHERE part=0", (last + 1,))
        variant("wrong part", 64, "UPDATE stream_body SET record=(SELECT record FROM stream_body "
                "WHERE part=1) WHERE part=0")
        variant("clear record", 64, "UPDATE stream_body SET record=? WHERE part=?", (b"plain", last))
        der = src.execute("SELECT record FROM stream_body WHERE part=?", (last,)).fetchone()[0]
        damaged = der[:-1] + bytes([der[-1] ^ 1])
        variant("damaged last", 64, "UPDATE stream_body SET record=? WHERE part=?", (damaged, last))
        # The fixture publisher now signs a bad final tag. A signature alone
        # is insufficient to authorize even the first call to the consumer.
        table = src.execute("SELECT digests FROM stream_head").fetchone()[0]
        table = table[:-32] + hashlib.sha256(damaged).digest()
        inventory(r, n, table)
        sig = r.sign_inventory(signer)
        with other:
            other.execute("UPDATE stream_head SET digests=?,sig=?", (table, sig))
        reject(alt, "signed failing last GCM tag", 23)


def exercise(r, peer=None, large=False):
    signer = r.generate("ED25519", "issuer.pub")
    new = r.generate("ML-DSA-65", "issuer2.pub")
    first = r.recipient("local")
    second = r.recipient("next")
    results = []

    def check(label, op, db, gen, arg, label1, label2="-", *, key, rc=0, count=0, program=None):
        p = subprocess.run([program or r.bin, op, db, str(gen), str(arg), label1, label2],
                           cwd=r.w, input=key, capture_output=True, timeout=90)
        if p.returncode != rc or p.stdout != (b"" if rc == 73 else f"{count}{os.linesep}".encode()) or p.stderr:
            # Do not expose output even on a failed provider operation.
            raise RuntimeError((label, p.returncode, "expected", rc, "out/err bytes",
                                len(p.stdout), len(p.stderr)))
        results.append([label, rc, count])

    def read(label, db, n, **kw):
        check(label, "read", db, 1, 1, "issuer.pub", key=first, count=n, **kw)

    def invalid(db, label, rc):
        read(label, db, 0, rc=rc)

    path = r.w / "data"
    missing = r.w / "absent"
    check("no implicit create", "recover", missing, 0, 0, "-", key=b"", rc=66)
    assert not missing.exists()
    sizes = [1, CHUNK, CHUNK + 1, CHUNK * 2 + 17]
    for n in sizes:
        data_file(path, n)
        db = r.w / f"sample-{n}"
        check(f"write {n}", "write", db, 1, n, "local.der", path, key=signer)
        read(f"read {n}", db, n, program=peer)
    table = audit(r, db, first, n)
    check("read abort", "stop", db, 1, 1, "issuer.pub", key=first, rc=75, count=CHUNK)
    check("floor", "read", db, 2, 1, "issuer.pub", key=first, rc=67)
    check("publisher", "read", db, 1, 1, "issuer2.pub", key=first, rc=64)
    check("recipient", "read", db, 1, 1, "issuer.pub", key=second, rc=64)
    check("clear file", "read", path, 1, 1, "issuer.pub", key=first, rc=66)
    check("duplicate", "write", db, 1, n, "local.der", path, key=signer, rc=67)
    for size, code in [(0, 65), (LIMIT+1, 65), (n-1, 66), (n+1, 66)]:
        check(f"size {size}", "write", db, 2, size, "local.der", path, key=signer, rc=code)
    broken_inputs(r, db, n, signer, invalid)
    for journal in ("delete", "wal"):
        with contextlib.closing(sqlite3.connect(db)) as conn:
            assert conn.execute("PRAGMA journal_mode=" + journal).fetchone() == (journal,)
        for op, rc in [("cancel", 72), ("interrupt", 73)]:
            check(f"{journal} {op}", op, db, 2, n, "next.der", path, key=new, rc=rc)
            # Reopen as an authorized writer so SQLite can finish recovery
            # even where a read-only handle cannot roll a hot journal back.
            check("recover", "recover", db, 0, 0, "-", key=b"")
            check("retain floor", "write", db, 1, n, "local.der", path, key=signer, rc=67)
            read(f"{journal} after {op}", db, n)
        assert audit(r, db, first, n) == table
    rotation = framed(first, new)
    for why, signer_file, raw, code in [
            ("short input", "issuer.pub", rotation[:-1], 61),
            ("trailing input", "issuer.pub", rotation + b"\0", 61),
            ("wrong old recipient", "issuer.pub", framed(second, new), 64),
            ("untrusted publisher", "issuer2.pub", rotation, 64),
            ("wrong signing type", "issuer.pub", framed(first, second), 65)]:
        check(why, "rotate", db, 1, 2, signer_file, "next.der", key=raw, rc=code)
    assert audit(r, db, first, n) == table
    with contextlib.closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)) as con:
        # A read-only snapshot must not unlink a native writer's WAL sidecars.
        # Use a separate short-lived writer to install and remove this fixture.
        with contextlib.closing(sqlite3.connect(db)) as edit:
            edit.execute("CREATE TRIGGER refuse BEFORE UPDATE ON stream_head "
                         "BEGIN SELECT RAISE(ABORT,'fixture'); END")
            check("rotation rollback", "rotate", db, 1, 2, "issuer.pub", "next.der", key=rotation, rc=66)
            edit.execute("DROP TRIGGER refuse")
            assert audit(r, db, first, n) == table
        # A non-persistent third-party writer can remove the sidecars on
        # close. Reopen using the native writer before pinning the snapshot.
        check("reopen after third-party close", "recover", db, 0, 0, "-", key=b"")
        read("readonly after recovery", db, n)
        con.execute("BEGIN")
        query = "SELECT generation,digests FROM stream_head WHERE id=17"
        assert con.execute(query).fetchone() == (1, table)
        # Two writers compete for the same next generation in WAL mode.
        # A reader pinned before either writer sees one consistent snapshot.
        def compete(program):
            p = subprocess.run([program, "rotate", db, "1", "2", "issuer.pub", "next.der"],
                               cwd=r.w, input=rotation, capture_output=True, timeout=90)
            assert p.stdout == ("0" + os.linesep).encode() and not p.stderr
            return p.returncode
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(compete, (r.bin, peer or r.bin))) == [0, 67]
        assert con.execute(query).fetchone() == (1, table)
        assert con.execute("SELECT DISTINCT generation FROM stream_body").fetchall() == [(1,)]
        con.commit()
        assert con.execute(query).fetchone()[0] == 2
        results.append(["rotation race and snapshot", [0, 67], 0])
    check("old keys", "read", db, 1, 2, "issuer.pub", key=first, rc=64)
    check("old recipient", "read", db, 1, 2, "issuer2.pub", key=first, rc=64)
    check("old publisher", "read", db, 1, 2, "issuer.pub", key=second, rc=64)
    check("latest", "read", db, 1, 2, "issuer2.pub", key=second, count=n)
    check("old generation", "rotate", db, 1, 3, "issuer2.pub", "next.der", key=framed(second, new), rc=67)
    check("no advance", "rotate", db, 2, 2, "issuer2.pub", "next.der", key=framed(second, new), rc=65)
    assert audit(r, db, second, n, 2, "next.pub", "issuer2.pub") != table
    if large:
        big = 17 * CHUNK + 7
        data_file(path, big)
        check("large", "write", db, 3, big, "next.der", path, key=new)
        check("large read", "read", db, 3, 3, "issuer2.pub", key=second, count=big, program=peer)
        audit(r, db, second, big, 3, "next.pub", "issuer2.pub")
        # Even a crash after earlier pages have reached SQLite must not
        # publish the pending generation, in either journal mode.
        for journal in ("delete", "wal"):
            with contextlib.closing(sqlite3.connect(db)) as conn:
                assert conn.execute("PRAGMA journal_mode=" + journal).fetchone() == (journal,)
            check(f"{journal} late interruption", "interrupt", db, 4, 6 * CHUNK + 1, "next.der",
                  path, key=new, rc=73)
            check(f"{journal} owner recovery", "recover", db, 0, 0, "-", key=b"")
            check(f"{journal} still generation 3", "read", db, 3, 3, "issuer2.pub",
                  key=second, count=big, program=peer)
        sizes.append(big)
    return dict(exercises=results, sizes=sizes, engine=checksum(r.bin),
                peer=checksum(peer) if peer else None, cli=r.tool("version").decode().strip())


def main():
    if not __debug__:
        raise SystemExit("Run without -O")
    p = argparse.ArgumentParser()
    for k in ("openssl", "work-dir"):
        p.add_argument("--" + k, type=Path, required=True)
    p.add_argument("--program", type=Path)
    p.add_argument("--peer", type=Path)
    p.add_argument("--pipe-peer", type=Path, help="stream_peer.c linked with the test OpenSSL library")
    p.add_argument("--compiler", type=Path)
    p.add_argument("--sysroot", type=Path, default=ROOT)
    p.add_argument("--libcrypto", type=Path)
    p.add_argument("--sqlite-library", type=Path, help="optional SQLite library or Windows import library")
    p.add_argument("--backend", choices=("c", "llvm"), default="llvm")
    p.add_argument("--opt", choices=("0", "2", "3"), default="2")
    p.add_argument("--large", action="store_true")
    a = p.parse_args()
    a.work_dir.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(dir=a.work_dir.resolve(), prefix="stream-"))
    if a.program:
        exe = a.program.resolve()
    else:
        if not a.compiler or not a.libcrypto:
            p.error("Pass --compiler and --libcrypto, or --program")
        exe = out / ("stream.exe" if os.name == "nt" else "stream")
        sqlite = ["--link-object", a.sqlite_library.resolve(strict=True)] if a.sqlite_library else ["-l", "sqlite3"]
        subprocess.run([a.compiler.resolve(), "build", ROOT / "tests/consolidation041/stream.aeth",
                        "--sysroot", a.sysroot.resolve(), "-I", ROOT / "examples/security", "-O" + a.opt,
                        "--backend", a.backend, "--link-object", a.libcrypto.resolve(),
                        *sqlite, "-o", exe], check=True)
    if os.name == "nt" and not a.pipe_peer:
        p.error("Windows needs --pipe-peer for the OpenSSL fixture operations using /dev/stdin")
    helper = a.pipe_peer.resolve(strict=True) if a.pipe_peer else None
    with tempfile.TemporaryDirectory(dir=out) as w:
        result = exercise(Fixtures(Path(w), a.openssl.resolve(), exe, helper),
                          a.peer.resolve() if a.peer else None, a.large)
    if helper:
        result["pipe_peer_sha256"] = checksum(helper)
    (out / "checks.json").write_text(json.dumps(result, indent=2) + "\n")
    print(out, len(result["exercises"]), max(result["sizes"]))


if __name__ == "__main__":
    main()
