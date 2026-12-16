#!/usr/bin/env python3
"""Prepare named environments or invoke a single local quantum worker."""

import argparse
import json
from pathlib import Path
import shlex
import subprocess
import sys

HERE = Path(__file__).resolve()
Q = (HERE.parent if HERE.name in ("aether-qplugins", "aether-qplugins-sdk") else HERE.parents[1]) / "runtime" / "quantum"
sys.dont_write_bytecode = True
sys.path.insert(0, str(Q))
from client import NAMES, installed, manifest
from portable import Failure, MAX_INPUT, strict_json, require, read_frame


def prepare(env, name, existing, python):
    home = env / name
    if not existing:
        if home.exists():
            raise Failure(40, f"{home} already exists, use --existing or a fresh --env")
        subprocess.run(["uv", "venv", "--python", python, home], check=True)
        subprocess.run(
            ["uv", "pip", "install", "--python", home / "bin/python", "-r", Q / "locks" / f"{name}.lock"],
            check=True,
        )
    exe = home / "bin/python"
    require((home / "pyvenv.cfg").is_file() and exe.is_file(), "isolated virtual environment required", 40)
    subprocess.run(["uv", "pip", "check", "--python", exe], check=True)
    script = installed(env, name).broker
    wrapper = "#!/bin/sh\nexec " + shlex.join([str(exe), "-I", "-B", str(Q / "worker.py")]) + ' "$@"\n'
    if script.exists():
        require(
            script.read_text().startswith("#!/bin/sh\nexec ") and "quantum/worker.py" in script.read_text(),
            "unrelated file in worker path",
        )
    script.write_text(wrapper)
    script.chmod(0o755)
    print(script, manifest(name))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--env", type=Path, required=True)
    subs = p.add_subparsers(dest="action", required=True)
    for verb in ("prepare", "query", "run"):
        sub = subs.add_parser(verb)
        if verb == "run":
            sub.add_argument("name", choices=NAMES)
            sub.add_argument("request", type=Path)
            sub.add_argument("--binary", type=Path, required=True)
        else:
            sub.add_argument("names", nargs="*")
        if verb == "prepare":
            sub.add_argument("--existing", action="store_true")
            sub.add_argument("--python", default="3.13")
    args = p.parse_args()
    if args.action != "run" and any(name not in NAMES for name in args.names):
        p.error(f"known workers: {', '.join(NAMES)}")
    env = args.env.resolve()
    if args.action == "run":
        with args.request.open("rb") as f:
            x = f.read(MAX_INPUT + 1)
        require(len(x) <= MAX_INPUT, "request too large")
        info, frame = installed(env, args.name).call(op=3, extension=strict_json(x))
        meta, data = read_frame(frame)
        args.binary.write_bytes(data)
        print(json.dumps(dict(worker=info, result=meta, bytes=len(data)), indent=2))
        return
    failures = 0
    for name in args.names or NAMES:
        provider = installed(env, name)
        try:
            if args.action == "prepare":
                prepare(env, name, args.existing, args.python)
            else:
                info, _ = provider.call()
                print(
                    json.dumps(
                        dict(
                            name=name, found=True, **info, manifest=strict_json(provider.plugin.read_bytes())
                        )
                    )
                )
        except (Failure, subprocess.CalledProcessError) as e:
            failures += 1
            print(
                json.dumps(
                    dict(
                        name=name,
                        found=provider.broker.is_file(),
                        loaded=False,
                        error=str(e),
                        status=getattr(e, "status", 40),
                    )
                )
            )
    return int(failures != 0)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Failure as exc:
        print(json.dumps(dict(error=str(exc), status=exc.status)), file=sys.stderr)
        sys.exit(1)
