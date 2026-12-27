"""Check the package-only Rust flag flow including existing Cargo configuration."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from package_seed import check_seed, seed_environment, seed_roots


def check(work):
    root = work / "checkout あ"
    vendor = work / "external deps cache"
    dep = vendor / "path-test"
    main = root / "src"
    target = work / "other target"
    dep.mkdir(parents=True)
    main.mkdir(parents=True)
    (dep / "Cargo.toml").write_text('[package]\nname="localtest"\nversion="1.0.0"\n'
                                   'edition="2021"\n[lib]\npath="leaf.rs"\n')
    (dep / "leaf.rs").write_text("pub fn path() -> &'static str { file!() }\n")
    (root / "Cargo.toml").write_text('[package]\nname="seedtest"\nversion="1.0.0"\n'
                                     'edition="2021"\n[dependencies]\n'
                                     'localtest={path="../external deps cache/path-test"}\n')
    (root / ".cargo").mkdir()
    (root / ".cargo/config.toml").write_text('[build]\nrustflags=["--cfg", "retain_me"]\n')
    (main / "main.rs").write_text('''#![allow(unexpected_cfgs)]
fn main(){
        assert!(cfg!(retain_me));
        println!("{} {}", file!(), localtest::path());
    }''')
    base = dict(os.environ, CARGO_TARGET_DIR=str(target))
    for key in ("RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS", "AETHER_PACKAGED_SEED", "AETHER_SEED_CARGO_CONFIG"):
        base.pop(key, None)
    roots = seed_roots(base, root, target, vendor)
    # A bare env! string need not have a trailing slash.
    mark = work / "should-fail"
    mark.write_bytes(b"\x00" + os.fsencode(root) + b"\x00")
    try:
        check_seed(mark, roots)
    except ValueError:
        pass
    else:
        raise AssertionError("literal source prefix admitted")

    def build(dest, extra):
        roots = seed_roots(base, root, dest, vendor)
        env = seed_environment(dict(base, CARGO_TARGET_DIR=str(dest), **extra), roots)
        assert env["AETHER_PACKAGED_SEED"] == "1"
        cargo = ["sh", "-ec", '. ./scripts/toolchain.sh; cd "$1"; shift; aether_cargo "$@"',
                 "seed-test", root, "build", "--offline", "--release", "--quiet"]
        if "AETHER_SEED_CARGO_CONFIG" in env:
            cargo.extend(["--config", env["AETHER_SEED_CARGO_CONFIG"]])
        assert "AETHER_PACKAGED_SEED" not in base
        subprocess.run(cargo, check=True, cwd=ROOT, env=env)
        exe = dest / "release/seedtest"
        check_seed(exe, roots)
        observed = subprocess.check_output([exe], text=True).strip()
        assert observed.endswith("/rust-deps/path-test/leaf.rs"), observed
        return exe

    for extra in ({}, {"RUSTFLAGS": "--cfg retain_me"},
                  {"CARGO_ENCODED_RUSTFLAGS": "--cfg\x1fretain_me", "RUSTFLAGS": "--bad"}):
        build(target, extra)
    # Debug-map paths can enter LC_UUID even when later processing strips
    # every debug section. Compare complete signed images, including LC_UUID.
    if sys.platform == "darwin":
        expected = None
        for dest in (work / "out", work / "other-path"):
            image = build(dest, {"CARGO_PROFILE_RELEASE_LTO": "true",
                                 "CARGO_PROFILE_RELEASE_CODEGEN_UNITS": "1"})
            subprocess.run(["codesign", "--verify", "--strict", image], check=True)
            assert "UUID:" in subprocess.check_output(["dwarfdump", "--uuid", image], text=True)
            if expected is None:
                expected = image.read_bytes()
            assert image.read_bytes() == expected, "distribution seed changed across output roots"
        print("Darwin: full bytes and signatures agree across clean target roots")
    linux = seed_environment(base, roots, linux_llvm=True)
    flags = json.loads(linux["AETHER_SEED_CARGO_CONFIG"].split("=", 1)[1])
    assert flags[-1] == "-Clink-arg=-Wl,-rpath,$ORIGIN/lib"
    print("seed paths: config, raw, encoded, nested vendor, literal guard, Linux rpath")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("run without Python -O")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--work-dir", required=True, type=Path)
    w = ap.parse_args().work_dir
    w.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=w.resolve()) as tmp:
        check(Path(tmp))
