"""Capture failing inputs and shrink a deterministic mismatch or process failure."""

from hashlib import sha256
import inspect
import json
import os
from pathlib import Path
import re
import subprocess
import sys


def observe(command, path, env):
    args = [str(path) if str(arg) == "@input" else str(arg) for arg in command]
    try:
        result = subprocess.run(args, env=env, timeout=10, capture_output=True)
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "code": None, "stderr": ""}, b""
    code = result.returncode
    err = result.stderr.decode(errors="replace")
    report = re.search(r"(?:ERROR|WARNING|SUMMARY): (AddressSanitizer|ThreadSanitizer|UndefinedBehaviorSanitizer): ([^\s]+)", err)
    if report:
        status = report[1] + "/" + report[2]
    elif "runtime error:" in err:
        status = "UBSan/" + err.split("runtime error:", 1)[1].strip().split(" ")[0]
    elif "panicked at" in err:
        status = "panic"
    elif code < 0:
        status = f"signal/{-code}"
    elif code == 1:
        diagnostic = re.search(r"\[(E\d{4})\]", err)
        status = "rejected" + ("/" + diagnostic[1] if diagnostic else "")
    elif code == 0:
        status = "accepted"
    else:
        status = f"exit/{code}"
    return dict(status=status, code=code, stderr=err[:1600], stdout_sha256=sha256(result.stdout).hexdigest()), result.stdout


def reduce_case(data, interesting, limit=480, source=False):
    """Delete contiguous byte ranges. Certify one-byte minimality only after a full pass."""
    attempts = 0
    if source:
        # Preserve syntax longer by trying complete lines and lexical units
        # before a byte-level pass. The predicate still controls every edit.
        for parts in (data.splitlines(keepends=True), None):
            if parts is None:
                # Treat a simple block as a unit before dropping single tokens.
                pattern = rb"\b(?:if|while|for)\s+[^{}\n]{1,120}\{[^{}]*\}"
                for match in reversed(list(re.finditer(pattern, data))[:16]):
                    candidate = data[:match.start()] + data[match.end():]
                    if attempts >= limit:
                        break
                    attempts += 1
                    if interesting(candidate):
                        data = candidate
                parts = re.findall(rb"[A-Za-z_0-9]+|\s+|.", data)
            if b"".join(parts) != data:
                raise ValueError("lossy reduction split")
            if len(parts) > 1:
                kept, calls, _ = reduce_case(parts, lambda xs: interesting(b"".join(xs)),
                                              limit=min(limit - attempts, 120))
                data = b"".join(kept)
                attempts += calls
    granularity = 2
    while data:
        width = (len(data) + granularity - 1) // granularity
        for start in range(0, len(data), width):
            if attempts >= limit:
                return data, attempts, False
            candidate = data[:start] + data[start + width:]
            attempts += 1
            if interesting(candidate):
                data = candidate
                granularity = max(2, granularity - 1)
                break
        else:
            if width == 1:
                return data, attempts, True
            granularity = min(len(data), granularity * 2)
    return data, attempts, True


def replay_script(commands, minimum, signature, output):
    # No shell interpolation or interpreter-specific test framework is required.
    return ("#!/usr/bin/env python3\nfrom hashlib import sha256\nfrom pathlib import Path\n"
            "import os, re, sys, subprocess, json\n" + inspect.getsource(observe)
            + f"\ncommands={commands!r}\nexpected={signature!r}\nstdout={output!r}\n"
            + "here=Path(__file__).resolve().parent\n"
            + f"path=Path(sys.argv[1]) if len(sys.argv)>1 else here/{minimum.name!r}\n"
            + "env=dict(os.environ, LLVM_PROFILE_FILE=str(here/'replay-%m.profraw'), "
            "ASAN_OPTIONS='halt_on_error=1:exitcode=86', UBSAN_OPTIONS='halt_on_error=1:exitcode=87')\n"
            + "results=[observe(cmd,path,env)[0] for cmd in commands]\n"
            + "print(json.dumps(results,indent=2))\n"
            + "same=[result['status'] for result in results]==expected\n"
            + "if stdout: same &= [result.get('stdout_sha256') for result in results]==stdout\n"
            + "sys.exit(0 if same else 1)\n")


def retain(folder, path, commands, observed, reason, env, shrink=True):
    folder.mkdir(parents=True)
    raw = path.read_bytes()
    original = folder / ("original" + path.suffix)
    original.write_bytes(raw)
    minimum = folder / ("minimum" + path.suffix)
    signature = [r["status"] for r in observed]
    commands = [list(map(str, cmd)) for cmd in commands]
    # A reduction or replay must not inflate normal-path coverage.
    isolated = dict(env, LLVM_PROFILE_FILE=str(folder / "reduction-%m.profraw"))

    def reproduces(candidate):
        minimum.write_bytes(candidate)
        return all(observe(cmd, minimum, isolated)[0]["status"] == expected
                   for cmd, expected in zip(commands, signature))

    reduced, attempts, complete = raw, 0, False
    deterministic = reproduces(raw)
    if deterministic and shrink and "timeout" not in signature:
        reduced, attempts, complete = reduce_case(raw, reproduces, source=path.suffix in ('.aeth', '.ath'))
    minimum.write_bytes(reduced)
    output = [r.get("stdout_sha256") for r in observed] if reason == "stdout" else None
    replay = folder / "replay.py"
    replay.write_text(replay_script(commands, minimum, signature, output))
    code = subprocess.run([sys.executable, replay], env=isolated, capture_output=True).returncode
    record = dict(path=str(path), reason=reason, observations=observed, commands=commands,
                  original_bytes=len(raw), minimum_bytes=len(reduced), attempts=attempts,
                  one_byte_minimal=complete, replay=str(replay), reproduced=code == 0)
    (folder / "failure.json").write_text(json.dumps(record, indent=2) + "\n")
    return record
