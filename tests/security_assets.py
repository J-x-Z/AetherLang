#!/usr/bin/env python3
"""Exercise the installed SDK against independent OpenSSL and two-spin references."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def check(args, w):
    sdk = args.jxz.parent
    env = dict(os.environ, AETHC=str(args.compiler), JXZ_OPENSSL=str(args.openssl),
               PATH=os.pathsep.join([str(sdk), str(args.openssl.parent), os.environ["PATH"]]),
               TMPDIR=str(w), TEMP=str(w), TMP=str(w))
    for name in ("JXZ_FILEVEIL", "JXZ_TRUST", "JXZ_OFFLINE", "AETHER_QISAC", "AETHER_VQOBSERVE"):
        env.pop(name, None)
    if args.fileveil:
        env["JXZ_FILEVEIL"] = str(args.fileveil)
    if (sdk / "stdlib").is_dir():
        env["AETHER_PATH"] = str(sdk / "stdlib")

    def run(*cmd, data=b"", code=0):
        proc = subprocess.run(list(map(str, cmd)), cwd=w, env=env, input=data,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
        if proc.returncode != code:
            raise RuntimeError((cmd[:4], proc.returncode, "wanted", code,
                                (proc.stderr + proc.stdout)[-1200:].decode(errors="replace")))
        return proc.stdout

    def ssl(*cmd, data=b""):
        return run(args.openssl, *cmd, data=data)

    def jxz(*cmd, code=0):
        return run(args.jxz, *cmd, code=code)

    def certificate(algorithm, name):
        # A disposable signing identity for the test certificate. The ML-KEM
        # decryption key itself never leaves memory or the anonymous pipes.
        key = ssl("genpkey", "-algorithm", algorithm, "-outform", "DER")
        (w / "pub.pem").write_bytes(ssl("pkey", "-inform", "DER", "-pubout", data=key))
        ca = w / "disposable-ca.pem"
        try:
            ca.write_bytes(ssl("genpkey", "-algorithm", "ED25519"))
            (w / name).write_bytes(ssl("x509", "-new", "-key", ca, "-force_pubkey", "pub.pem",
                                       "-set_serial", "1", "-subj", "/CN=Asset test", "-days", "1",
                                       "-extfile", "cert.ext"))
        finally:
            ca.unlink(missing_ok=True)
        return key

    report = {"jxz": jxz("--version").decode().strip(),
              "compiler": run(args.compiler, "--version").decode().strip(),
              "openssl": ssl("version").decode().strip(), "cases": []}
    pins = {}
    theta = math.pi / 3
    (w / "job.json").write_text(json.dumps({"terms": [{"pauli": p} for p in ("XX", "YX", "ZI", "IZ", "ZZ")]}))
    for name, phi in [("sample.aqi", .7), ("other.aqi", 1.7)]:
        jxz("qisa", "build", ROOT / "examples/vqpu/two_spin.aeth", name, repr(theta), repr(phi))
        measured = json.loads(jxz("qisa", "observe", "cpu", name, "job.json"))
        xx, yx, zi, iz, zz = measured["results"][0]["terms"]
        p = [(1+zi+iz+zz)/4, (1+zi-iz-zz)/4, (1-zi+iz-zz)/4, (1-zi-iz+zz)/4]
        assert all(abs(x-y) < 1e-12 for x, y in zip(p, [.75, 0., 0., .25])), p
        phase = phi-theta+.125
        assert abs(xx-math.sin(theta)*math.cos(phase)) < 1e-12
        assert abs(yx-math.sin(theta)*math.sin(phase)) < 1e-12
        pins[name] = dict(xx=xx, yx=yx, p=p)
    assert abs(pins["sample.aqi"]["yx"]-pins["other.aqi"]["yx"]) > .5
    report["expected"] = pins
    raw = (w / "sample.aqi").read_bytes()
    (w / "cert.ext").write_text("keyUsage=critical,keyEncipherment\nbasicConstraints=critical,CA:FALSE\n")
    key = certificate("ML-KEM-768", "public.crt")
    wrong = ssl("genpkey", "-algorithm", "ML-KEM-768", "-outform", "DER")
    other_key = certificate("ML-KEM-512", "wrong.crt")
    (w / "src").mkdir()
    shutil.copyfile(ROOT / "examples/security/protected_aqi.aeth", w / "src/main.aeth")
    jxz("asset", "pin", "sample.aqi", "-o", "local.aeth")
    local = (w / "local.aeth").read_bytes()
    assert hashlib.sha256(raw).hexdigest().encode() in local
    jxz("asset", "pin", "other.aqi", "-o", "local.aeth", code=1)
    assert (w / "local.aeth").read_bytes() == local
    (w / "empty").touch()
    with (w / "large").open("wb") as f:
        f.truncate(16777217)
    for file in ("empty", "large", "missing"):
        jxz("asset", "pin", file, "-o", "bad.aeth", code=1)
        jxz("asset", "seal", file, "--recipient", "public.crt", "-o", "bad.cms", code=1)
    jxz("asset", "seal", "sample.aqi", "--recipient", "wrong.crt", "-o", "bad.cms", code=1)
    jxz("asset", "pin", "sample.aqi", "--proof", "missing", "-o", "bad.aeth", code=2)
    assert not (w / "bad.cms").exists() and not (w / "bad.aeth").exists()
    if os.name != "nt":
        (w / "alias").symlink_to("not-present")
        jxz("asset", "seal", "sample.aqi", "--recipient", "public.crt", "-o", "alias", code=1)
        assert (w / "alias").is_symlink() and not (w / "not-present").exists()
        (w / "alias").unlink()
    jxz("asset", "seal", "sample.aqi", "--recipient", "public.crt", "-o", "protected asset.cms")
    encrypted = (w / "protected asset.cms").read_bytes()
    jxz("asset", "seal", "other.aqi", "--recipient", "public.crt", "-o", "protected asset.cms", code=1)
    assert encrypted == (w / "protected asset.cms").read_bytes()
    report.update(plaintext=len(raw), envelope=len(encrypted))

    def pack(file, cipher="-aes-256-gcm"):
        return ssl("cms", "-encrypt", "-binary", "-outform", "DER", cipher, "-aes256-wrap",
                   "-in", file, "-recip", "public.crt")

    independent = pack("sample.aqi")
    assert independent != encrypted and raw not in encrypted
    if os.name != "nt":
        assert raw == ssl("cms", "-decrypt", "-inform", "DER", "-binary", "-in", "protected asset.cms",
                          "-inkey", "/dev/stdin", "-keyform", "DER", data=key)
    cases = [
        ("authorized", encrypted, key, 0), ("independent", independent, key, 0),
        ("wrong-recipient", encrypted, wrong, 23), ("absent-key", encrypted, b"", 21),
        ("wrong-algorithm", encrypted, other_key, 21), ("trailing-key", encrypted, key+b"\0", 21),
        ("oversized-key", encrypted, key+bytes(8193), 21),
        ("tag", encrypted[:-1]+bytes([encrypted[-1] ^ 1]), key, 23),
        ("ciphertext", encrypted[:-25]+bytes([encrypted[-25] ^ 1])+encrypted[-24:], key, 23),
        ("truncated", encrypted[:-1], key, 20), ("extra", encrypted+b"\0", key, 20),
        ("short-length", b"\x30\x84\xff\xff\xff\xff", key, 20),
        ("wrong-profile", pack("sample.aqi", "-aes-128-gcm"), key, 20),
        ("other-phase", pack("other.aqi"), key, 25),
    ]
    modules = ["local.aeth"]
    if args.fileveil:
        def fv(*cmd):
            return json.loads(run(args.fileveil, "--json", *cmd))
        secret = w / "temporary-owner.key"
        try:
            public = fv("heritage-keygen", "-o", secret)["advanced"]["heritage"]["public_key"]
            (w / "anchors.json").write_text(json.dumps([public]))
            fv("software", "mark", "sample.aqi", "--mode", "aether", "--encrypt", "--key", secret,
               "--work-id", "test-circuit", "--copy-id", "local", "-o", "issued.fva")
            fv("software", "proof", "issued.fva", "--key", secret, "-o", "issued.fvap")
        finally:
            secret.unlink(missing_ok=True)
        (w / "none.json").write_text("[]")
        for src, trust in [("other.aqi", "anchors.json"), ("sample.aqi", "none.json")]:
            jxz("asset", "pin", src, "--proof", "issued.fvap", "--trusted-keys", trust, "-o", "bad.aeth", code=1)
            assert not (w / "bad.aeth").exists()
        jxz("asset", "pin", "sample.aqi", "--proof", "issued.fvap", "--trusted-keys", "anchors.json",
            "-o", "receipt.aeth")
        modules.append("receipt.aeth")
    for f in w.iterdir():
        if f.is_file() and f.name not in modules and f.name != "public.crt":
            f.unlink()
    (w / "Jxz.toml").write_text("[package]\nname='consumer'\n[build]\nlink_objects=['"
                                + args.libcrypto.as_posix() + "']\n", encoding="utf-8")
    program = w / "target" / ("consumer.exe" if os.name == "nt" else "consumer")
    for module in modules:
        shutil.copyfile(w / module, w / "src/asset_pin.aeth")
        for backend in ("llvm", "c"):
            env["AETHER_BACKEND"] = backend
            jxz("build", "--release", "--strip", "--offline")
            exe = program.read_bytes()
            assert raw not in exe and key not in exe
            for label, data, recipient, code in cases:
                (w / "input.cms").write_bytes(data)
                out = run(program, "input.cms", data=recipient, code=code)
                if code:
                    assert out == b"", label
                else:
                    values = json.loads(out)
                    ref = pins["sample.aqi"]
                    assert all(abs(values[field]-ref[field]) < 1e-12 for field in ("xx", "yx"))
                    assert len(values["p"]) == 4 and all(abs(x-y) < 1e-12 for x,y in zip(values["p"], ref["p"]))
            report["cases"].append(dict(pin=module, backend=backend, executions=len(cases)))
    # A rejected envelope producing no stdout alone would not establish that
    # the application never saw plaintext. Trace verifier/consumer invocations
    # separately and check the original DER buffer even on every error path.
    shutil.copyfile(ROOT / "tests/security_asset_contract.aeth", w / "src/main.aeth")
    shutil.copyfile(w / "local.aeth", w / "src/asset_pin.aeth")
    for backend in ("llvm", "c"):
        env["AETHER_BACKEND"] = backend
        jxz("build", "--release", "--offline")
        for _, data, recipient, code in cases:
            (w / "input.cms").write_bytes(data)
            run(program, "input.cms", data=recipient, code=code)
        report["cases"].append(dict(pin="callback-order-and-key-wipe", backend=backend, executions=len(cases)))
    # Both endpoints of the format are valid. Each invocation must deliver
    # exactly two verified callbacks with a single application-owned key.
    for size in (1, 16*1024*1024):
        contents = b"U" * size
        (w / "input.bin").write_bytes(contents)
        pin = w / "src/asset_pin.aeth"
        pin.unlink()
        (w / "input.cms").unlink()
        jxz("asset", "pin", "input.bin", "-o", "src/asset_pin.aeth")
        assert hashlib.sha256(contents).hexdigest().encode() in pin.read_bytes()
        jxz("asset", "seal", "input.bin", "--recipient", "public.crt", "-o", "input.cms")
        for backend in ("llvm", "c"):
            env["AETHER_BACKEND"] = backend
            jxz("build", "--release", "--strip", "--offline")
            run(program, "input.cms", "--borrowed", data=key)
            report["cases"].append(dict(pin="borrowed-key", backend=backend, executions=1, size=size))
    report["checks"] = {label: code for label, _, _, code in cases}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("jxz", "compiler", "openssl", "libcrypto", "fileveil"):
        parser.add_argument("--"+name, type=lambda value: Path(value).resolve(strict=True), required=name!="fileveil")
    parser.add_argument("--work-dir", type=Path, required=True)
    options = parser.parse_args()
    options.work_dir.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(prefix="asset test ", dir=options.work_dir) as work:
        print(json.dumps(check(options, Path(work).resolve()), indent=2))
