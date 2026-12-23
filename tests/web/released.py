"""Exercise the installed desktop Web tool without importing checkout code."""
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

kit = Path(sys.argv[1]).absolute()
env = {k:v for k,v in os.environ.items()
       if k not in ("WEB_COMPILER", "PYTHONPATH", "AETHC", "AETHER_PATH", "AETHER_SYSROOT")}
env["AETHER_WEB_PYTHON"] = sys.executable
tool = kit / ("aether-web.cmd" if os.name == "nt" else "aether-web")
examples = kit / "examples/web"
with tempfile.TemporaryDirectory(prefix="aether web ") as temp:
    cwd = Path(temp)
    if os.name != "nt":
        (cwd / "web").symlink_to(tool)
        tool = cwd / "web"
        # A different compiler on PATH must not override the packaged compiler.
        trap = cwd / "aethc-native"
        trap.write_text("#!/bin/sh\nexit 65\n")
        trap.chmod(0o755)
        env["PATH"] = str(cwd) + os.pathsep + env["PATH"]

    def run(*args, failure=False):
        proc = subprocess.run([str(a) for a in args], cwd=cwd, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=120)
        assert bool(proc.returncode) == failure, (args, proc.stdout[-1200:])
        return proc.stdout.decode("utf-8").strip()

    assert run(tool, "--version") == "aether-web 0.3.3-dev"
    source = examples / "lab.aeth"
    run(tool, source, "--ui", examples / "lab", "--playground", kit / "src_aether/core/web_playground.aeth",
        "--out-dir", "site", "--profile", "quantum", "--single-file", "-o", "pages/lab.html")
    page = cwd / "pages/lab.html"
    contents = page.read_bytes()
    assert b"inlinePackage" in contents and "量子" in contents.decode()
    meta = json.loads((cwd / "site/manifest.json").read_bytes())
    assert meta["webgpu"] and meta["simd"] and meta["playground"]
    assert {"gpu.mjs","statevector.wgsl","scalar.wasm","simd.wasm","playground.wasm"} <= meta["files"].keys()
    for name, expected in meta["files"].items():
        data = (cwd / "site" / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == expected["sha256"], name
    run(tool, source, "--single-file", "-o", "pages/lab.html", failure=True)
    assert page.read_bytes() == contents
    run(tool, source, "--out-dir", "bad/path", "--single-file", "-o", "bad", failure=True)
    assert not (cwd / "bad").exists()
    (cwd / "return.aeth").write_bytes(b"fn main()->i32 { 6 * 7 }\n")
    run(tool, "return.aeth", "--scalar-only", "--out-dir", "small")
    assert not (cwd / "small/simd.wasm").exists()
    run("node", "--input-type=module", "-e", """
import {openModule} from "./small/core.mjs";
import {readFileSync} from "node:fs";
import assert from "node:assert/strict";
const app=await openModule(readFileSync("./small/scalar.wasm"));
assert.equal(new DataView(app.invoke(null,{capacity:4}).output.buffer).getInt32(0,true),42);
assert.equal(app.memory().live,0);
app.close();
""")
    exe = cwd / ("fit.exe" if os.name == "nt" else "fit")
    run(tool, examples / "fit.aeth", "--target", "native", "-o", exe)
    (cwd / "data").write_bytes(struct.pack("<6d", -4.5, -2.5, -.5, 1.5, 3.5, 48))
    run(exe, "data", "-", "result", "-", 0, 42, 0, 0, 0, 65536, 268435456, 2)
    w, b, mse, steps = struct.unpack("<4d", (cwd / "result").read_bytes())
    assert abs(w-2)<1e-12 and abs(b+.5)<1e-6 and mse<1e-12 and steps==48
    print("Installed Web kit: Lab + playground, scalar main = 42, native Fit, output protection OK")
