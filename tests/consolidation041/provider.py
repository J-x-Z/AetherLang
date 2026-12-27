"""OpenSSL EVP known answers and disposable-key interoperability. No key store I/O."""
import ctypes
import json
import os
from pathlib import Path
import platform
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engineering04"))
from measure import ROOT, build, checksum
from provider import Rig, options, vectors


def key_api():
    # Resolve symbols only. Never call an item, vault or service API.
    system = platform.system()
    libraries = {
        "Darwin": ("/System/Library/Frameworks/Security.framework/Security", "SecItemCopyMatching"),
        "Windows": ("crypt32.dll", "CryptProtectData"),
        "Linux": ("libsecret-1.so.0", "secret_service_get_sync"),
    }
    result = dict(host=system, reached=None, scope="symbol lookup only")
    if system in libraries:
        library, symbol = libraries[system]
        try:
            lib = ctypes.WinDLL(library, winmode=0x800) if system == "Windows" else ctypes.CDLL(library)
            result["reached"] = hasattr(lib, symbol)
        except OSError:
            result["reached"] = False
        result.update(library=library, symbol=symbol)
    return result


def run(a):
    out = a.work_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    compiler, ssl, crypto = (p.resolve(strict=True) for p in (a.compiler, a.openssl, a.libcrypto))
    report = dict(compiler=checksum(compiler), library=checksum(crypto), cli=checksum(ssl),
                  kdf_source=checksum(ROOT / "stdlib/crypto_kdf.aeth"),
                  backend=a.backend, key_api=key_api(), builds={}, cms="not run")
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        w = Path(tmp)

        def compile_test(source, name):
            exe = w / name
            info = build(compiler, ROOT / source, exe, a.backend, extra=("--link-object", crypto))
            report["builds"][source] = dict(source=info["source"], executable=info["sha256"])
            return exe

        provider = compile_test("examples/security/provider.aeth", "evp")
        kat = compile_test("tests/consolidation041/provider.aeth", "kat")
        ed = compile_test("tests/fileveil/openssl_kat.aeth", "ed")
        r = Rig(w, ssl, provider)
        report["version"] = r.op("version").decode().strip()
        report["cli_version"] = r.tool("version").decode().strip()
        assert report["version"] in report["cli_version"], "EVP and CLI versions differ"
        caps = report["discovery"] = json.loads(r.op("probe"))
        r.call(kat)
        # Explicitly activate only the null provider for one child process.
        config = w / "null.cnf"
        config.write_text("openssl_conf = init\n[init]\nproviders = p\n[p]\nnull = n\n[n]\nactivate = 1\n")
        r.call(kat, "--expect-unavailable", env=dict(os.environ, OPENSSL_CONF=str(config)))
        ed_results = report["ed25519"] = json.loads(r.call(ed))
        assert ed_results["library"] == report["version"] and ed_results["external_Ed25519_RFC8032"]
        assert ed_results["invalid_rejected"] == 3 and ed_results["external_SHA256_abc"]
        report["known_answers"] = ["RFC 5869 A.1, A.2, A.3", "NIST GCM-AES256 #5",
                                   "RFC 8032 7.1 #1", "SHA-256 abc"]
        report["guards"] = ["invalid HKDF ranges", "overlap", "output bounds",
                            "null provider and output wipe", "GCM tag rejection"]
        report["interop"] = r.checks
        if caps["ml_dsa65"] and caps["ml_kem768"]:
            vectors(r, cms_disabled=a.expect_cms_disabled)
            report["cms"] = ("unavailable, no output" if a.expect_cms_disabled
                             else "ML-KEM-768 Aether seal to CLI open")
        else:
            report["cms"] = "not tested, incomplete post-quantum provider"
    (out / "provider.json").write_text(json.dumps(report, indent=2) + "\n")
    print(report["version"], report["cms"], len(r.checks), "interop checks")
    if not r.checks:
        raise SystemExit(77)


if __name__ == "__main__":
    if sys.argv[1:] == ["--probe-key-api"]:
        print(json.dumps(key_api()))
    else:
        parser = options()
        parser.add_argument("--expect-cms-disabled", action="store_true",
                            help="require actual CMS API and CLI rejection despite a positive KEM probe")
        run(parser.parse_args())
