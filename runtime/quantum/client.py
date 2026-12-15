"""Host-only AQP1 reader, shared by CLI, tests and differential replay."""

from dataclasses import dataclass
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
from portable import (
    HERE,
    REQUEST,
    REPLY,
    MAGIC,
    MAX_INPUT,
    MAX_OUTPUT,
    GATE,
    Failure,
    dump,
    strict_json,
    require,
    read_frame,
    FEATURES,
)

NAMES = tuple(sorted(p.stem for p in (HERE / "plugins").glob("*.json")))


def manifest(name):
    require(name in NAMES, "unknown worker", 40)
    return HERE / "plugins" / (name + ".json")


def installed(env, name):
    return Provider(
        Path(env).resolve() / name / "bin" / "aether-qworker",
        manifest(name),
        strict_json(manifest(name).read_bytes())["id"],
    )


@dataclass(frozen=True)
class Provider:
    broker: Path
    plugin: Path
    target: int
    timeout: float = 60

    def message(self, op=0, n=0, shots=0, noise=0.0, gates=(), serial=1, extension=None, limit=MAX_OUTPUT):
        if op == 3:
            body = dump(extension)
            require(2 <= len(body) <= MAX_INPUT and 16 <= limit <= MAX_OUTPUT, "extension bounds", 43)
            count = len(body)
        else:
            body = b"".join(GATE.pack(kind, a, b, 0, theta) for kind, a, b, theta in gates)
            count = len(gates)
            limit = (1 << n) if op else 0
        header = REQUEST.pack(MAGIC, 1, 64, op, n, shots, self.target, 0, count, noise, limit, serial)
        return header + body

    def exchange(self, request, cancel=None):
        require(self.broker.is_file() and self.plugin.is_file(), "missing worker or plugin", 40)
        start = time.perf_counter_ns()
        # Give each request its own anonymous file pair. A hung SDK cannot
        # deadlock the parent on a full pipe, including during cancellation.
        with (
            tempfile.TemporaryFile() as src,
            tempfile.TemporaryFile() as dst,
            tempfile.TemporaryFile() as err,
        ):
            src.write(request)
            src.seek(0)
            try:
                child = subprocess.Popen(
                    [str(self.broker), str(self.plugin)],
                    stdin=src,
                    stdout=dst,
                    stderr=err,
                    start_new_session=True,
                )
            except OSError as exc:
                raise Failure(45, str(exc)) from exc
            deadline = time.monotonic() + self.timeout
            try:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise Failure(48, "cancelled")
                    budget = deadline - time.monotonic()
                    if budget <= 0:
                        raise Failure(46, "worker timeout")
                    try:
                        status = child.wait(min(0.05, budget) if cancel is not None else budget)
                        break
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                if child.poll() is None:
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    child.wait()
            if status:
                err.seek(0)
                raise Failure(45, f"worker exited {status}: {err.read(300).decode(errors='replace')}")
            dst.seek(0)
            raw = dst.read(REPLY.size + MAX_OUTPUT + 1)
        require(REPLY.size <= len(raw) <= REPLY.size + MAX_OUTPUT, "reply length", 43)
        values = REPLY.unpack_from(raw)
        (
            magic,
            version,
            size,
            status,
            executed,
            placement,
            num,
            seq,
            abi,
            bs,
            target,
            cap,
            gates,
            qubits,
            shots,
            reserved,
        ) = values[:16]
        sdk, engine, diag = (x.split(b"\0", 1)[0].decode(errors="replace") for x in values[-3:])
        _, _, _, op, _, _, _, _, _, _, limit, serial = REQUEST.unpack_from(request)
        require(
            (magic, version, size, seq) == (MAGIC, 1, REPLY.size, serial) and executed <= 1,
            "invalid reply",
            43,
        )
        body = raw[size:]
        if status:
            require(not body and not num, "error with payload", 43)
            raise Failure(status, diag)
        require(
            (abi, bs, reserved) == (1, 96, 0) and self.target in (0, target) and executed == int(op != 0),
            "target, ABI or execution mismatch",
            43,
        )
        stride = (0, 16, 8, 1)[op]
        require(
            len(body) == stride * num and (num <= limit if op == 3 else num == limit), "payload length", 43
        )
        if op == 1:
            require(
                placement in (1, 2) and cap & 1 and (not target or (placement == 2) == bool(cap & 32)),
                "unexpected state placement",
                47,
            )
        info = dict(
            target=target,
            sdk=sdk,
            engine=engine,
            features=[f for i, f in enumerate(FEATURES) if cap & (1 << i)],
            gates=gates,
            max_qubits=qubits,
            max_shots=shots,
            loaded=True,
            executed=bool(executed),
            placement=placement,
            elapsed_ns=time.perf_counter_ns() - start,
            sent=len(request),
            received=len(raw),
        )
        return info, body

    def call(self, **args):
        return self.exchange(self.message(**args))

    def extend(self, extension, **kwargs):
        info, frame = self.call(op=3, extension={"extension": extension, **kwargs})
        metadata, blob = read_frame(frame)
        return info, metadata, blob
